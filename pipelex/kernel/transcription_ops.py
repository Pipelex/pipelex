"""Transcription operator semantics: deck resolution, what the model can do, the recording's checks, the transcript, write-back.

These are the functions the interpreter's `PipeTranscribe` calls, and the ones a programmatic caller invokes on a
`RuntimeBoot`-only process. They read the runtime hub for the services a runtime boot stands up (the model deck, the
content generator) and take everything else as an explicit argument.

What a transcription model can do is its spec's to say, and every check here reads it only when this boot serves the
model: a model the boot does not serve, as on a bare runtime whose transcription backends are the hosted plane's, is
accepted, as the MTHDS standard asks of a model whose capabilities are unknown. What the model reads is stated in its
spec's `inputs` (the audio formats it takes), whether it tells speakers apart in its `outputs` (`speakers`), and how
long a recording and how many vocabulary entries it takes in its valued constraints. The step's own asks, speakers and
a vocabulary, are checked when the method loads and again before the call; the recording, which changes from run to
run, only before the call.
"""

from functools import partial

from pipelex.cogt.content_generation.assignment_models import TranscriptionAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.dry_run_factory import MOCK_AUDIO_DATA_URL
from pipelex.cogt.exceptions import ModelNotFoundError, TranscriptionModelMissingError
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_deck import resolve_deck_choice
from pipelex.cogt.models.model_reference import write_model_handle
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.transcription.transcription_setting import TranscriptionModelChoice, TranscriptionSetting
from pipelex.core.concepts.concept import Concept
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.audio_conversion_ops import can_convert_audio, readable_recording_for_model, recording_conversion_target
from pipelex.kernel.exceptions import AudioModelCapabilityError, RecordingFormatUnsupportedError, RecordingTooLongError
from pipelex.kernel.memory_ops import store_result
from pipelex.kernel.transcription_results import TranscriptionStepResult
from pipelex.runtime_hub import get_content_generator, get_model_deck
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.misc.audio_file_types import audio_format_key
from pipelex.tools.misc.filetype_utils import mime_type_of_file_name


def transcription_setting_of_choice(
    *, transcription_choice: TranscriptionModelChoice | None = None, pipe_code: str | None = None
) -> TranscriptionSetting:
    """The deck chain for a transcription: the step's own model, else the deck's default, as a setting.

    The deck names no transcription default out of the box, so a step naming no model where the deck names none either
    has nothing to resolve: that is `TranscriptionModelMissingError`, `model.unspecified`, the refusal the operator also
    raises when its method loads.
    """
    model_deck = get_model_deck()
    if transcription_choice:
        return model_deck.get_transcription_setting(transcription_choice)
    if (transcription_choice_default := model_deck.transcription_choice_default) is None:
        raise TranscriptionModelMissingError(pipe_code=pipe_code)
    # The deck's own default, so a miss is the deployment's, not the method's.
    return resolve_deck_choice(
        deck_setting="transcription.choice_default", resolve=partial(model_deck.get_transcription_setting, transcription_choice_default)
    )


def served_transcription_model(*, model_handle: str) -> InferenceModelSpec | None:
    """The spec of the transcription model a handle resolves to on this boot, `None` when no backend serves one.

    The deck answers `None` for a handle it does not serve, but raises for a waterfall none of whose models it serves:
    here the two mean the same thing, a model whose capabilities this boot does not know.
    """
    try:
        return get_model_deck().get_optional_inference_model(model_handle=model_handle, model_type=ModelType.TRANSCRIPTION)
    except ModelNotFoundError:
        return None


def resolve_transcription_setting(
    *, transcription_choice: TranscriptionModelChoice | None = None, pipe_code: str | None = None, is_dry: bool = False
) -> TranscriptionSetting:
    """The deck chain for a transcription, then handle resolution.

    The returned setting is pinned to the *resolved* handle, so it doubles as a distributed run's routing key. A dry run
    calls no transcription worker, so a model the deck names that no backend serves on this boot keeps the deck's handle.
    """
    model_deck = get_model_deck()
    transcription_setting = transcription_setting_of_choice(transcription_choice=transcription_choice, pipe_code=pipe_code)
    if is_dry and served_transcription_model(model_handle=transcription_setting.model) is None:
        return transcription_setting

    inference_model = model_deck.get_required_inference_model(model_handle=transcription_setting.model, model_type=ModelType.TRANSCRIPTION)
    # Pinned as a reference that parses back to the resolved handle, whatever its spelling, since every lookup reads it again.
    resolved_handle = write_model_handle(name=inference_model.name)
    if resolved_handle != transcription_setting.model:
        transcription_setting = transcription_setting.model_copy(update={"model": resolved_handle})
    return transcription_setting


def check_transcription_capabilities(*, inference_model: InferenceModelSpec, job_params: TranscriptionJobParams, pipe_code: str | None) -> None:
    """Refuse what the step asks that the model's spec says it cannot do: speakers, or a vocabulary it does not take.

    A model whose spec states no vocabulary limit takes any vocabulary. One whose limit is 0 takes none, and a vocabulary
    longer than its limit is refused, both as `model.capability_unsupported`.

    Raises:
        AudioModelCapabilityError: The model cannot do what the step asks.
    """
    model_handle = inference_model.name
    if job_params.speakers and not inference_model.tells_speakers_apart:
        raise AudioModelCapabilityError(
            pipe_code=pipe_code,
            model_handle=model_handle,
            capability="speaker labels",
            detail="it does not tell speakers apart, so set `speakers = false`, or name a transcription model that does.",
        )
    vocabulary = job_params.vocabulary
    max_entries = inference_model.max_vocabulary_entries
    if vocabulary is None or max_entries is None:
        return
    if max_entries == 0:
        raise AudioModelCapabilityError(
            pipe_code=pipe_code,
            model_handle=model_handle,
            capability="a vocabulary",
            detail="it takes no vocabulary, so remove `vocabulary`, or name a transcription model that takes one.",
        )
    if len(vocabulary) > max_entries:
        raise AudioModelCapabilityError(
            pipe_code=pipe_code,
            model_handle=model_handle,
            capability=f"a vocabulary of {len(vocabulary)} entries",
            detail=f"it takes up to {max_entries} vocabulary entries, and the step lists {len(vocabulary)}.",
        )


def recording_format(*, audio: AudioContent) -> str | None:
    """The format key of a recording, read from its declared media type, else from its file name's extension; `None` when neither tells."""
    if format_key := audio_format_key(mime_type=audio.mime_type):
        return format_key
    if audio.filename is None:
        return None
    # The whole file-type table, not the audio one alone, which leaves `.mp3`, `.aac`, `.webm`, `.3gp` and `.3g2` to it.
    return audio_format_key(mime_type=mime_type_of_file_name(file_name=audio.filename))


def check_recording_for_model(*, audio: AudioContent, input_name: str, inference_model: InferenceModelSpec, can_convert: bool = False) -> None:
    """Refuse a recording the model cannot take, before it is called: a format it does not read, or one longer than it takes.

    The format is checked only when the model's spec lists the audio formats it reads and the recording's format is
    known, and a recording the runtime's audio converter turns into a format the model reads passes, since the step
    converts it before the call (`recording_conversion_target`); the length only when the spec states a limit and the
    recording carries its length, which a converted or measured recording always does. A recording these leave
    unknown reaches the worker, whose provider answers for it.

    Args:
        audio: The recording.
        input_name: The input it is, which a refusal names.
        inference_model: The transcription model's spec.
        can_convert: Whether the runtime has an audio converter.

    Raises:
        RecordingFormatUnsupportedError: The model does not read the recording's format, and it cannot be converted into
            one it reads, `input.file_type_unsupported`.
        RecordingTooLongError: The recording is longer than the model takes, `input.too_large` in seconds.
    """
    readable_formats = inference_model.readable_audio_formats
    audio_format = recording_format(audio=audio)
    if readable_formats and audio_format is not None and audio_format not in readable_formats:
        is_convertible = recording_conversion_target(audio_format=audio_format, inference_model=inference_model) is not None
        if not (is_convertible and can_convert):
            raise RecordingFormatUnsupportedError(
                input_name=input_name,
                audio_format=audio_format,
                model_handle=inference_model.name,
                readable_formats=sorted(readable_formats),
                converter_would_help=is_convertible,
            )
    max_duration = inference_model.max_audio_duration_seconds
    if max_duration is not None and audio.duration_seconds is not None and audio.duration_seconds > max_duration:
        raise RecordingTooLongError(
            input_name=input_name, duration_seconds=audio.duration_seconds, limit_seconds=max_duration, model_handle=inference_model.name
        )


async def run_transcription(
    *,
    memory: WorkingMemory,
    audio: AudioContent,
    audio_input_name: str,
    job_params: TranscriptionJobParams,
    transcription_setting: TranscriptionSetting,
    concept: Concept,
    output_class: type[StuffContent],
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
    result_name: str | None = None,
    result_code: str | None = None,
) -> TranscriptionStepResult:
    """A whole transcription step: check the model and the recording, transcribe, shape the output, store.

    When this boot serves the model, what the step asks and the recording are checked against its spec before the call,
    in a dry run as in a live one, so a dry run refuses what a live one would. A live run with an audio converter then
    hands the model the recording converted into a format it reads when it cannot read the original, and measures the
    length of one whose length the model limits and the recording does not state (`pipelex.kernel.audio_conversion_ops`),
    checking that length too; the working memory keeps the recording it was given. The one recording left unchecked is the
    dry run's own mock, a WAV whatever the model reads, which stands for a recording no caller has given yet. The
    transcription goes through the same
    content-generation seam as every other leaf: direct inline, an activity when in-workflow, or a dry mock.

    The transcript's language is the model's, else the one the step asked for. The content stored is the transcript
    re-validated onto `output_class`, a `TranscriptContent` or a class refining it, or, when the output is a `Text`,
    the transcript's text in `output_class`, a `TextContent` or a class refining it. The kernel does not read the
    concept library, so the caller resolves the class.
    """
    with job_metadata.log_context():
        if inference_model := served_transcription_model(model_handle=transcription_setting.model):
            check_transcription_capabilities(inference_model=inference_model, job_params=job_params, pipe_code=job_metadata.pipe_code)
            is_mock_recording = cogt_run_params.run_mode.is_dry and audio.url == MOCK_AUDIO_DATA_URL
            if not is_mock_recording:
                check_recording_for_model(audio=audio, input_name=audio_input_name, inference_model=inference_model, can_convert=can_convert_audio())
                # Converted when the model cannot read it, measured when its length counts and it does not state it; then
                # its length is checked again, now that it is known.
                readable_audio = await readable_recording_for_model(
                    audio=audio,
                    audio_format=recording_format(audio=audio),
                    input_name=audio_input_name,
                    inference_model=inference_model,
                    job_metadata=job_metadata,
                    cogt_run_params=cogt_run_params,
                )
                if readable_audio is not audio:
                    check_recording_for_model(audio=readable_audio, input_name=audio_input_name, inference_model=inference_model)
                    audio = readable_audio
        transcription_assignment = TranscriptionAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            audio=audio,
            job_params=job_params,
            transcription_setting=transcription_setting,
            audio_input_name=audio_input_name,
        )
        transcript = await get_content_generator().make_transcript(transcription_assignment)
        if transcript.language is None and job_params.language is not None:
            transcript = transcript.model_copy(update={"language": job_params.language})
        content: StuffContent
        if issubclass(output_class, TextContent):
            content = output_class(text=transcript.text)
        else:
            content = output_class.model_validate(transcript.smart_dump())
        return TranscriptionStepResult(
            memory=store_result(memory=memory, concept=concept, content=content, result_name=result_name, result_code=result_code),
            content=content,
            transcript=transcript,
            transcription_setting=transcription_setting,
        )
