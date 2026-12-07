"""Recordings at the step: whether a step converts a recording, or measures it, and the recording it then reads or delivers.

A transcription model's spec says the audio formats it reads; a speech model's, the formats it writes. When the runtime
has an audio converter (`[runtime.audio_conversion]`), a recording whose format the transcription model does not read is
converted into the model's conversion target (`InferenceModelSpec.audio_conversion_target`, Ogg Opus by default) and the
model reads the conversion, and a speech step asking for a format its model does not write has the model speak in a
format it writes, then delivers the speech converted into the one asked. One function decides each, for the step and for
the checks that refuse before it runs, so a recording a check accepts is one the step converts.

**The length.** A recording that passes through the converter carries its length, measured by decoding it, so the
transcription model's length limit applies to it; and a recording the model reads as it is, whose length it does not
state, is measured when the model limits the length, so the limit applies to every recording the seam sees. A recording
the measurement cannot take, past the conversion's size or one the converter cannot decode, goes to the model as it is,
of unknown length, as it would with no converter. Speech a step delivers as its model wrote it, whether or not the step
asks for a format, is measured the same way when it states no length, so the step's output carries its length whatever
the provider says; speech the converter wrote is not measured again. The length of speech is information about the
output, not part of it, and its model has already been paid: speech the measurement cannot take is delivered of unknown
length, and so is speech measured while the converter is unavailable, which never fails the step, unlike a recording a
transcription model reads, whose length guards the model's limit.

**Speech the converter refuses.** The speech a model wrote is no caller's input: speech the converter cannot read is the
provider's answer the runtime cannot use, `provider.response_invalid`, naming the speech model's provider, and speech
too large or too slow to convert is `runtime.unexpected`. Speech whose format the runtime cannot tell is delivered as it
is, with a warning, since a converter cannot read a recording of unknown format.

**Where it runs.** Finding, making or measuring reads and writes storage and calls the converter, so it is a leaf of the
content generator (`ContentGeneratorProtocol.make_readable_audio`): inline in a direct run, dispatched as a leaf
operation by a host runtime. Only the recording's URI comes back, in its `Audio`.

**What it records.** An `audio_converted` trace event per recording a step reads or delivers converted, on the step's
node, written as soon as the step has it, so a step that then fails still records the conversion it paid for. A
measurement, of a recording or of speech, converts nothing, so it writes no event and is only logged; the length
measured on a step's speech lands on the step's output, which the graph already records.

**What it leaves alone.** A run with no converter behaves exactly as if conversion did not exist: the recording goes to
the model as it is, and the format refusals stand. A dry run converts and measures nothing, and the working memory is
never touched: the run's inputs and every later step still see the recording they were given.
"""

from mthds.protocol.problem.registry import CoreCode

from pipelex import log
from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation.assignment_models import AudioConversionAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat, is_speech_delivered_as_written
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.runtime_hub import get_content_generator, get_optional_audio_converter
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.trace_context import TraceContext
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget, is_convertible_audio_format_key
from pipelex.tools.audio_conversion.exceptions import AUDIO_CONVERTER_DEPENDENCY, AudioConverterUnavailableError, SpeechUnconvertibleError
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, ReadableAudio
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.audio_file_types import audio_format_key

# The order a speech model's own formats are tried in when it does not write the one a step asks for: compressed first,
# WAV last. The speech is read whole under `max_source_bytes` before it is converted, after its model has been paid,
# and uncompressed speech reaches that limit many times sooner; a step asking for no WAV loses quality to its own
# lossy format anyway, so a second lossy encoding at speech bitrates costs it little.
_SPEECH_SOURCE_PREFERENCE: tuple[SpeechOutputFormat, ...] = (SpeechOutputFormat.OGG_OPUS, SpeechOutputFormat.MP3, SpeechOutputFormat.WAV)


def can_convert_audio() -> bool:
    """Whether this process has an audio converter."""
    return get_optional_audio_converter() is not None


def recording_conversion_target(*, audio_format: str | None, inference_model: InferenceModelSpec) -> AudioTarget | None:
    """What a recording is converted into for this transcription model, given a converter; None when it reads it as it is.

    None as well when nothing helps: the recording's format is unknown, the model's spec lists no format it reads, or
    the model reads nothing a converter writes.
    """
    readable_formats = inference_model.readable_audio_formats
    if not readable_formats or audio_format is None or audio_format in readable_formats:
        return None
    if not is_convertible_audio_format_key(format_key=audio_format):
        return None
    return inference_model.audio_conversion_target


def speech_generation_format(
    *, asked_format: SpeechOutputFormat | None, inference_model: InferenceModelSpec | None, is_convertible: bool
) -> SpeechOutputFormat | None:
    """The format a speech model is asked to write: the step's own, or, when its model does not write it and the runtime
    converts, the format of the model's that the speech is converted from.

    Its own formats are tried compressed first, WAV last, so long speech stays within what the converter reads. A step
    asking for no format, a model this boot does not serve or whose spec lists no format, and a runtime with no
    converter all keep the step's format, which the capability check then judges.
    """
    if asked_format is None or inference_model is None or not is_convertible:
        return asked_format
    written_formats = inference_model.speech_output_formats
    if not written_formats or asked_format in written_formats:
        return asked_format
    for candidate in _SPEECH_SOURCE_PREFERENCE:
        if candidate in written_formats:
            return candidate
    return asked_format


async def readable_recording_for_model(
    *,
    audio: AudioContent,
    audio_format: str | None,
    input_name: str,
    inference_model: InferenceModelSpec,
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
) -> AudioContent:
    """The recording the transcription model reads: converted when it cannot read the original, measured when its length counts.

    The original when the runtime has no converter, in a dry run, and when the model reads it and either limits no
    length or the recording states its own.

    Raises:
        AudioConversionError: The conversion or the measurement refused the recording, naming its input.
        AudioConverterUnavailableError: The converter is busy or unreachable.
    """
    with job_metadata.log_context():
        if not can_convert_audio() or cogt_run_params.run_mode.is_dry:
            return audio
        target = recording_conversion_target(audio_format=audio_format, inference_model=inference_model)
        if target is not None:
            readable_audio = await read_audio(
                audio=audio,
                source_format=audio_format,
                target=target,
                purpose=AudioConversionPurpose.MODEL_INPUT,
                input_name=input_name,
                job_metadata=job_metadata,
                cogt_run_params=cogt_run_params,
            )
            return readable_audio.audio
        is_measurable = audio_format is not None and is_convertible_audio_format_key(format_key=audio_format)
        if inference_model.max_audio_duration_seconds is None or audio.duration_seconds is not None or not is_measurable:
            return audio
        readable_audio = await read_audio(
            audio=audio,
            source_format=audio_format,
            target=None,
            purpose=AudioConversionPurpose.MODEL_INPUT,
            input_name=input_name,
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
        )
        return readable_audio.audio


async def delivered_speech(
    *,
    speech: AudioContent,
    asked_format: SpeechOutputFormat | None,
    speech_provider: str,
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
) -> AudioContent:
    """The speech a step delivers: its model's, converted into the format the step asks for when the model wrote another,
    and otherwise its model's own, measured when it states no length.

    Two separate decisions. The speech is converted when the step asks for a format its model did not write and the
    runtime can tell the format the model wrote; the conversion carries its own length, so it is not measured again.
    Speech delivered as its model wrote it, whether or not the step asks for a format, is measured when it states no
    length and the converter reads its format, so the step's output carries its length. Nothing is converted or
    measured when the runtime has no converter or the run is dry, whose mock speech carries its own length.

    A measurement never fails the step: speech it cannot take comes back of unknown length from the leaf, with its
    warning, and speech measured while the converter is unavailable is delivered of unknown length here, with a
    warning naming the step.

    Args:
        speech: The speech the model wrote.
        asked_format: The format the step asks for, None when it asks for none.
        speech_provider: The provider of the model that wrote the speech, which a refusal of its speech names.
        job_metadata: The step's job metadata.
        cogt_run_params: The step's run parameters.

    Raises:
        SpeechUnconvertibleError: The converter could not read the speech, `provider.response_invalid`, or it is past the
            converter's size or ran out of time, `runtime.unexpected`.
        AudioConverterUnavailableError: The converter is busy or unreachable while converting the speech; never while
            only measuring it.
    """
    with job_metadata.log_context():
        if not can_convert_audio() or cogt_run_params.run_mode.is_dry:
            return speech
        written_format = audio_format_key(mime_type=speech.mime_type)
        if asked_format is not None and not is_speech_delivered_as_written(mime_type=speech.mime_type, delivered_format=asked_format):
            return await _converted_speech(
                speech=speech,
                written_format=written_format,
                asked_format=asked_format,
                speech_provider=speech_provider,
                job_metadata=job_metadata,
                cogt_run_params=cogt_run_params,
            )
        if asked_format is not None and written_format is None:
            log.warning(
                "Speech of an unknown format is delivered as its model wrote it",
                fields={"pipe_code": job_metadata.pipe_code, "mime_type": speech.mime_type, "asked_format": asked_format},
            )
        return await _measured_speech(speech=speech, written_format=written_format, job_metadata=job_metadata, cogt_run_params=cogt_run_params)


async def _converted_speech(
    *,
    speech: AudioContent,
    written_format: str | None,
    asked_format: SpeechOutputFormat,
    speech_provider: str,
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
) -> AudioContent:
    """The speech converted into the format the step asks for, with the length the converter measured.

    Raises:
        SpeechUnconvertibleError: The converter could not read or convert the speech, naming its model's provider.
        AudioConverterUnavailableError: The converter is busy or unreachable.
    """
    with job_metadata.log_context():
        try:
            readable_audio = await read_audio(
                audio=speech,
                source_format=written_format,
                target=AudioTarget.for_speech(target_format=asked_format.audio_target_format),
                purpose=AudioConversionPurpose.SPEECH_OUTPUT,
                input_name=None,
                job_metadata=job_metadata,
                cogt_run_params=cogt_run_params,
            )
        except SpeechUnconvertibleError as exc:
            exc.with_provider(provider=speech_provider)
            raise
        return readable_audio.audio


async def _measured_speech(
    *, speech: AudioContent, written_format: str | None, job_metadata: JobMetadata, cogt_run_params: CogtRunParams
) -> AudioContent:
    """The speech delivered as its model wrote it, with its length measured when it states none and the converter reads it.

    As it is when it states its length, when its format is unknown or one the converter does not read, when the
    measurement cannot take it, and when the converter is unavailable, which is logged and never fails the step.
    """
    with job_metadata.log_context():
        if speech.duration_seconds is not None or written_format is None or not is_convertible_audio_format_key(format_key=written_format):
            return speech
        try:
            readable_audio = await read_audio(
                audio=speech,
                source_format=written_format,
                target=None,
                purpose=AudioConversionPurpose.SPEECH_OUTPUT,
                input_name=None,
                job_metadata=job_metadata,
                cogt_run_params=cogt_run_params,
            )
        except PipelexError as exc:
            if not _is_audio_converter_unavailable(error=exc):
                raise
            log.warning(
                "Speech is delivered of unknown length since the audio converter is unavailable",
                fields={"pipe_code": job_metadata.pipe_code, "mime_type": speech.mime_type, **error_fields(exc=exc)},
            )
            return speech
        return readable_audio.audio


def _is_audio_converter_unavailable(*, error: PipelexError) -> bool:
    """Whether a failure is the audio converter being busy or unreachable, raised in this process or carried across a host runtime's boundary.

    A direct run raises the leaf's own `AudioConverterUnavailableError`. A host runtime dispatches the leaf as an
    operation of its own and raises its failure in the step as a carrier of the problem the leaf packed
    (`PipelexError.recovered_problem`), so there the failure is read off that problem: `runtime.unavailable`, whose
    operator diagnostics name the audio converter as the dependency.
    """
    if isinstance(error, AudioConverterUnavailableError):
        return True
    recovered = error.recovered_problem()
    if recovered is None or recovered.code != CoreCode.RUNTIME_UNAVAILABLE:
        return False
    diagnostics = recovered.diagnostics
    if diagnostics is None or diagnostics.params is None:
        return False
    return diagnostics.params.get("dependency") == AUDIO_CONVERTER_DEPENDENCY


async def read_audio(
    *,
    audio: AudioContent,
    source_format: str | None,
    target: AudioTarget | None,
    purpose: AudioConversionPurpose,
    input_name: str | None,
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
) -> ReadableAudio:
    """A recording converted into `target`, or measured when there is none, through the content generator's leaf.

    A conversion is recorded on the step's node as an `audio_converted` trace event; a measurement is only logged.

    Raises:
        AudioConversionError: The conversion or the measurement refused the recording, naming its input.
        AudioConverterUnavailableError: The converter is busy or unreachable.
    """
    with job_metadata.log_context():
        readable_audio = await get_content_generator().make_readable_audio(
            AudioConversionAssignment(
                job_metadata=job_metadata,
                cogt_run_params=cogt_run_params,
                audio=audio,
                source_format=source_format,
                target=target,
                purpose=purpose,
                input_name=input_name,
            )
        )
        _trace_audio_conversion(trace_context=job_metadata.trace_context, input_name=input_name, purpose=purpose, readable_audio=readable_audio)
        log.info(
            "A step converts or measures a recording",
            fields={
                "pipe_code": job_metadata.pipe_code,
                "input_path": input_name,
                "purpose": purpose,
                "source_format": source_format,
                "target": readable_audio.target_label,
                "origin": readable_audio.origin,
                "converter_version": readable_audio.converter_version,
                "duration_seconds": readable_audio.audio.duration_seconds,
            },
        )
        return readable_audio


def _trace_audio_conversion(
    *, trace_context: TraceContext | None, input_name: str | None, purpose: AudioConversionPurpose, readable_audio: ReadableAudio
) -> None:
    """Record a conversion on the step's own node, when something traces the run.

    The step runs under the trace context its start handed it, whose `parent_node_id` is the step's own node, as every
    record a pipe makes about itself while it runs.
    """
    if trace_context is None or trace_context.parent_node_id is None:
        return
    tracer_manager = GraphTracerManager.get_instance()
    if tracer_manager is None:
        return
    tracer_manager.register_audio_conversion(
        lookup_key=trace_context.lookup_key,
        node_id=trace_context.parent_node_id,
        input_name=input_name,
        purpose=purpose,
        readable_audio=readable_audio,
    )
