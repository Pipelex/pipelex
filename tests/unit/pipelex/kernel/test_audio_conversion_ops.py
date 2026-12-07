from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat, is_speech_delivered_as_written
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenSetting
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.transcription.transcription_setting import TranscriptionSetting
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.errors.problem import ProblemView, make_problem
from pipelex.kernel.audio_conversion_ops import delivered_speech, recording_conversion_target, speech_generation_format
from pipelex.kernel.exceptions import AudioModelCapabilityError, RecordingFormatUnsupportedError, RecordingTooLongError
from pipelex.kernel.speech_gen_ops import run_speech_gen
from pipelex.kernel.transcription_ops import run_transcription
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.audio_conversion.exceptions import AudioConverterUnavailableError, SpeechUnconvertibleError
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, AudioOrigin, ReadableAudio
from pipelex.tools.document_conversion.exceptions import DocumentConverterUnavailableError
from tests.helpers.recovered_problem import RecoveredProblemError

if TYPE_CHECKING:
    from pipelex.cogt.content_generation.assignment_models import AudioConversionAssignment, SpeechGenAssignment, TranscriptionAssignment

_OPS_MODULE = "pipelex.kernel.audio_conversion_ops"
M4A_MEMO = AudioContent(url="pipelex-storage://run/assets/memo.m4a", mime_type="audio/mp4", filename="memo.m4a")
WAV_MEMO = AudioContent(url="pipelex-storage://run/assets/memo.wav", mime_type="audio/wav")
CONVERTED_MEMO = AudioContent(url="pipelex-storage://run/assets/memo--m4a--ogg-1ch-16000hz-16k.ogg", mime_type="audio/ogg", duration_seconds=7.5)
SPOKEN_MP3 = AudioContent(url="pipelex-storage://run/generated/speech.mp3", mime_type="audio/mpeg", source_text="Boarding now.")
MEASURED_MP3 = SPOKEN_MP3.model_copy(update={"duration_seconds": 3.25})


def _model(*, model_type: ModelType, inputs: list[str], outputs: list[str], valued_constraints: dict[ValuedConstraint, Any]) -> InferenceModelSpec:
    return InferenceModelSpec(
        backend_name="stub_backend",
        name="stub-audio-model",
        sdk="stub",
        model_type=model_type,
        model_id="stub-audio-model-1",
        inputs=inputs,
        outputs=outputs,
        costs={CostCategory.INPUT: 0.0001},
        thinking_mode=ThinkingMode.NONE,
        max_tokens=None,
        max_prompt_images=None,
        valued_constraints=valued_constraints,
    )


def _transcription_model(*, inputs: list[str], conversion_target: str | None = None) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {ValuedConstraint.MAX_AUDIO_DURATION_SECONDS: 3600}
    if conversion_target is not None:
        valued_constraints[ValuedConstraint.CONVERSION_TARGET] = conversion_target
    return _model(model_type=ModelType.TRANSCRIPTION, inputs=["audio", *inputs], outputs=["transcript"], valued_constraints=valued_constraints)


def _speech_model(*, outputs: list[str]) -> InferenceModelSpec:
    return _model(model_type=ModelType.SPEECH_GEN, inputs=["text"], outputs=["audio", *outputs], valued_constraints={})


def _job_metadata() -> JobMetadata:
    return JobMetadata(run_metadata=RunMetadata(storage_scope="run", read_scope=None, user_id="u", pipeline_run_id="run"))


def _wire(*, mocker: MockerFixture, has_converter: bool, readable_audio: ReadableAudio | None = None, speech: AudioContent | None = None) -> Any:
    """A converter configured or not, and a content generator answering a transcript, a speech and a conversion."""
    mocker.patch(f"{_OPS_MODULE}.get_optional_audio_converter", return_value=mocker.MagicMock() if has_converter else None)
    content_generator = mocker.MagicMock()
    content_generator.make_transcript = mocker.AsyncMock(
        return_value=TranscriptContent(text="Hello.", segments=[TranscriptSegmentContent(text="Hello.")])
    )
    content_generator.make_speech_audio = mocker.AsyncMock(return_value=speech)
    content_generator.make_readable_audio = mocker.AsyncMock(return_value=readable_audio)
    for module in (_OPS_MODULE, "pipelex.kernel.transcription_ops", "pipelex.kernel.speech_gen_ops"):
        mocker.patch(f"{module}.get_content_generator", return_value=content_generator)
    return content_generator


async def _transcribe(*, mocker: MockerFixture, audio: AudioContent, model: InferenceModelSpec, run_mode: PipeRunMode = PipeRunMode.LIVE):
    mocker.patch("pipelex.kernel.transcription_ops.served_transcription_model", return_value=model)
    return await run_transcription(
        memory=WorkingMemoryFactory.make_empty(),
        audio=audio,
        audio_input_name="memo",
        job_params=TranscriptionJobParams(),
        transcription_setting=TranscriptionSetting(model="stub-audio-model"),
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TRANSCRIPT),
        output_class=TranscriptContent,
        job_metadata=_job_metadata(),
        cogt_run_params=CogtRunParams(run_mode=run_mode),
        result_name="transcript",
    )


async def _speak(
    *, mocker: MockerFixture, model: InferenceModelSpec, output_format: SpeechOutputFormat | None, run_mode: PipeRunMode = PipeRunMode.LIVE
):
    mocker.patch("pipelex.kernel.speech_gen_ops.served_speech_gen_model", return_value=model)
    speech_gen_setting = SpeechGenSetting(model="stub-audio-model", voice="alloy")
    return await run_speech_gen(
        memory=WorkingMemoryFactory.make_empty(),
        text_template="Boarding now.",
        job_params=SpeechGenJobParams(voice="alloy", output_format=output_format),
        speech_gen_setting=speech_gen_setting,
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.AUDIO),
        output_class=AudioContent,
        job_metadata=_job_metadata(),
        cogt_run_params=CogtRunParams(run_mode=run_mode),
        result_name="announcement",
    )


async def _deliver(*, speech: AudioContent, asked_format: SpeechOutputFormat | None, run_mode: PipeRunMode = PipeRunMode.LIVE) -> AudioContent:
    return await delivered_speech(
        speech=speech,
        asked_format=asked_format,
        speech_provider="stub_backend",
        job_metadata=_job_metadata(),
        cogt_run_params=CogtRunParams(run_mode=run_mode),
    )


def _converter_unavailable_carried_across_a_host_boundary() -> RecoveredProblemError:
    """The converter's unavailability as a host runtime raises it in the step: a carrier of the problem its leaf packed."""
    problem = AudioConverterUnavailableError("the converter service is busy").to_problem(view=ProblemView.OPERATOR)
    return RecoveredProblemError("a leaf reported the converter unavailable", problem=problem)


def _other_unavailability_carried_across_a_host_boundary() -> RecoveredProblemError:
    """Another dependency's unavailability, carried the same way, which a measurement does not forgive."""
    problem = DocumentConverterUnavailableError("the document converter is busy").to_problem(view=ProblemView.OPERATOR)
    return RecoveredProblemError("a leaf reported a dependency unavailable", problem=problem)


def _unexpected_failure_carried_across_a_host_boundary() -> RecoveredProblemError:
    """A leaf's unexpected failure, carried the same way."""
    problem = make_problem(code=CoreCode.RUNTIME_UNEXPECTED, view=ProblemView.OPERATOR, params={})
    return RecoveredProblemError("a leaf failed", problem=problem)


def _readable(*, audio: AudioContent, origin: AudioOrigin, target_label: str | None) -> ReadableAudio:
    return ReadableAudio(
        audio=audio,
        origin=origin,
        source_format="m4a",
        target_label=target_label,
        converter_name="stub",
        converter_version="9.1",
        conversion_seconds=0.2,
    )


class TestAudioConversionOps:
    @pytest.mark.asyncio(loop_scope="class")
    async def test_with_a_converter_an_m4a_the_model_cannot_read_passes_and_is_converted_before_the_model_reads_it(self, mocker: MockerFixture):
        content_generator = _wire(
            mocker=mocker, has_converter=True, readable_audio=_readable(audio=CONVERTED_MEMO, origin=AudioOrigin.MADE, target_label="ogg")
        )

        result = await _transcribe(mocker=mocker, audio=M4A_MEMO, model=_transcription_model(inputs=["ogg", "wav"]))

        conversion: AudioConversionAssignment = content_generator.make_readable_audio.call_args.args[0]
        assert (conversion.audio, conversion.source_format, conversion.input_name) == (M4A_MEMO, "m4a", "memo")
        assert conversion.target is not None
        assert (conversion.target.label, conversion.purpose) == ("ogg-1ch-16000hz-16k", AudioConversionPurpose.MODEL_INPUT)
        transcription: TranscriptionAssignment = content_generator.make_transcript.call_args.args[0]
        assert transcription.audio == CONVERTED_MEMO
        assert result.transcript.text == "Hello."

    @pytest.mark.asyncio(loop_scope="class")
    async def test_with_no_converter_the_refusal_stands_and_says_a_converter_would_help(self, mocker: MockerFixture):
        content_generator = _wire(mocker=mocker, has_converter=False)

        with pytest.raises(RecordingFormatUnsupportedError) as raised:
            await _transcribe(mocker=mocker, audio=M4A_MEMO, model=_transcription_model(inputs=["ogg", "wav"]))

        content_generator.make_readable_audio.assert_not_called()
        content_generator.make_transcript.assert_not_called()
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_FILE_TYPE_UNSUPPORTED
        assert "[runtime.audio_conversion]" in str(raised.value)

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_dry_run_converts_nothing_and_refuses_nothing_a_live_run_would_convert(self, mocker: MockerFixture):
        content_generator = _wire(mocker=mocker, has_converter=True)

        await _transcribe(mocker=mocker, audio=M4A_MEMO, model=_transcription_model(inputs=["ogg"]), run_mode=PipeRunMode.DRY)

        content_generator.make_readable_audio.assert_not_called()

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_recording_the_model_reads_is_measured_and_refused_when_longer_than_the_model_takes(self, mocker: MockerFixture):
        measured = WAV_MEMO.model_copy(update={"duration_seconds": 4000.0})
        content_generator = _wire(
            mocker=mocker, has_converter=True, readable_audio=_readable(audio=measured, origin=AudioOrigin.MEASURED, target_label=None)
        )

        with pytest.raises(RecordingTooLongError) as raised:
            await _transcribe(mocker=mocker, audio=WAV_MEMO, model=_transcription_model(inputs=["wav"]))

        conversion: AudioConversionAssignment = content_generator.make_readable_audio.call_args.args[0]
        assert conversion.target is None
        content_generator.make_transcript.assert_not_called()
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": "memo", "limit": 3600, "size": 4000, "unit": "seconds"}

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_recording_the_measurement_could_not_take_reaches_the_model_of_unknown_length(self, mocker: MockerFixture):
        content_generator = _wire(
            mocker=mocker, has_converter=True, readable_audio=_readable(audio=WAV_MEMO, origin=AudioOrigin.MEASURED, target_label=None)
        )

        result = await _transcribe(mocker=mocker, audio=WAV_MEMO, model=_transcription_model(inputs=["wav"]))

        transcription: TranscriptionAssignment = content_generator.make_transcript.call_args.args[0]
        assert (transcription.audio, transcription.audio.duration_seconds) == (WAV_MEMO, None)
        assert result.transcript.text == "Hello."

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_recording_stating_its_length_is_not_measured(self, mocker: MockerFixture):
        content_generator = _wire(mocker=mocker, has_converter=True)

        await _transcribe(mocker=mocker, audio=WAV_MEMO.model_copy(update={"duration_seconds": 12.0}), model=_transcription_model(inputs=["wav"]))

        content_generator.make_readable_audio.assert_not_called()

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_in_a_format_its_model_does_not_write_is_spoken_in_one_it_writes_then_converted(self, mocker: MockerFixture):
        spoken = AudioContent(url="pipelex-storage://run/generated/speech.wav", mime_type="audio/wav", source_text="Boarding now.")
        delivered = AudioContent(url="pipelex-storage://run/generated/speech.mp3", mime_type="audio/mpeg", source_text="Boarding now.")
        content_generator = _wire(
            mocker=mocker,
            has_converter=True,
            speech=spoken,
            readable_audio=_readable(audio=delivered, origin=AudioOrigin.MADE, target_label="mp3-1ch-24000hz-64k"),
        )

        result = await _speak(mocker=mocker, model=_speech_model(outputs=["wav"]), output_format=SpeechOutputFormat.MP3)

        speech_gen: SpeechGenAssignment = content_generator.make_speech_audio.call_args.args[0]
        assert speech_gen.job_params.output_format == SpeechOutputFormat.WAV
        assert speech_gen.delivered_format == SpeechOutputFormat.MP3
        conversion: AudioConversionAssignment = content_generator.make_readable_audio.call_args.args[0]
        assert conversion.target is not None
        assert (conversion.source_format, conversion.target.label) == ("wav", "mp3-1ch-24000hz-64k")
        assert conversion.purpose == AudioConversionPurpose.SPEECH_OUTPUT
        assert result.content == delivered
        assert result.job_params.output_format == SpeechOutputFormat.MP3

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_in_a_format_its_model_does_not_write_is_refused_with_no_converter(self, mocker: MockerFixture):
        content_generator = _wire(mocker=mocker, has_converter=False)

        with pytest.raises(AudioModelCapabilityError) as raised:
            await _speak(mocker=mocker, model=_speech_model(outputs=["wav"]), output_format=SpeechOutputFormat.MP3)

        content_generator.make_speech_audio.assert_not_called()
        assert raised.value.to_problem(view=ProblemView.CALLER).code == CoreCode.MODEL_CAPABILITY_UNSUPPORTED

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_of_an_unknown_format_is_delivered_as_its_model_wrote_it(self, mocker: MockerFixture):
        spoken = AudioContent(url="pipelex-storage://run/generated/speech.bin", mime_type="application/octet-stream", source_text="Boarding now.")
        content_generator = _wire(mocker=mocker, has_converter=True, speech=spoken)

        result = await _speak(mocker=mocker, model=_speech_model(outputs=["wav"]), output_format=SpeechOutputFormat.MP3)

        content_generator.make_readable_audio.assert_not_called()
        assert result.content == spoken

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_the_converter_cannot_read_names_its_model_s_provider(self, mocker: MockerFixture):
        spoken = AudioContent(url="pipelex-storage://run/generated/speech.wav", mime_type="audio/wav", source_text="Boarding now.")
        content_generator = _wire(mocker=mocker, has_converter=True, speech=spoken)
        content_generator.make_readable_audio = mocker.AsyncMock(side_effect=SpeechUnconvertibleError("unreadable speech", format_key="wav"))

        with pytest.raises(SpeechUnconvertibleError) as raised:
            await _speak(mocker=mocker, model=_speech_model(outputs=["wav"]), output_format=SpeechOutputFormat.MP3)

        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PROVIDER_RESPONSE_INVALID
        assert problem.params is not None
        assert problem.params.as_wire() == {"provider": "stub_backend", "defect": "malformed"}

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize(
        "output_format",
        [SpeechOutputFormat.MP3, None],
        ids=["format-asked-and-written", "no-format-asked"],
    )
    async def test_speech_delivered_as_its_model_wrote_it_is_measured(self, mocker: MockerFixture, output_format: SpeechOutputFormat | None):
        content_generator = _wire(
            mocker=mocker,
            has_converter=True,
            speech=SPOKEN_MP3,
            readable_audio=_readable(audio=MEASURED_MP3, origin=AudioOrigin.MEASURED, target_label=None),
        )

        result = await _speak(mocker=mocker, model=_speech_model(outputs=["mp3"]), output_format=output_format)

        assert content_generator.make_readable_audio.call_count == 1
        measurement: AudioConversionAssignment = content_generator.make_readable_audio.call_args.args[0]
        assert (measurement.audio, measurement.source_format, measurement.target) == (SPOKEN_MP3, "mp3", None)
        assert (measurement.purpose, measurement.input_name) == (AudioConversionPurpose.SPEECH_OUTPUT, None)
        assert result.content == MEASURED_MP3
        speech_gen: SpeechGenAssignment = content_generator.make_speech_audio.call_args.args[0]
        assert speech_gen.delivered_format == output_format
        assert is_speech_delivered_as_written(mime_type=SPOKEN_MP3.mime_type, delivered_format=speech_gen.delivered_format) is True

    @pytest.mark.asyncio(loop_scope="class")
    async def test_converted_speech_is_not_measured_again(self, mocker: MockerFixture):
        spoken = AudioContent(url="pipelex-storage://run/generated/speech.wav", mime_type="audio/wav", source_text="Boarding now.")
        delivered = SPOKEN_MP3.model_copy(update={"duration_seconds": 3.0})
        content_generator = _wire(
            mocker=mocker,
            has_converter=True,
            readable_audio=_readable(audio=delivered, origin=AudioOrigin.MADE, target_label="mp3-1ch-24000hz-64k"),
        )

        result = await _deliver(speech=spoken, asked_format=SpeechOutputFormat.MP3)

        assert content_generator.make_readable_audio.call_count == 1
        conversion: AudioConversionAssignment = content_generator.make_readable_audio.call_args.args[0]
        assert conversion.target is not None
        assert conversion.target.label == "mp3-1ch-24000hz-64k"
        assert result == delivered

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize(
        ("speech", "asked_format", "has_converter", "run_mode"),
        [
            (SPOKEN_MP3.model_copy(update={"duration_seconds": 12.0}), None, True, PipeRunMode.LIVE),
            (SPOKEN_MP3.model_copy(update={"duration_seconds": 12.0}), SpeechOutputFormat.MP3, True, PipeRunMode.LIVE),
            (SPOKEN_MP3, None, False, PipeRunMode.LIVE),
            (SPOKEN_MP3, SpeechOutputFormat.MP3, False, PipeRunMode.LIVE),
            (SPOKEN_MP3, None, True, PipeRunMode.DRY),
            (SPOKEN_MP3, SpeechOutputFormat.WAV, True, PipeRunMode.DRY),
            (AudioContent(url="pipelex-storage://run/generated/speech.bin", mime_type="application/octet-stream"), None, True, PipeRunMode.LIVE),
            (AudioContent(url="pipelex-storage://run/generated/speech.bin", mime_type=None), SpeechOutputFormat.MP3, True, PipeRunMode.LIVE),
        ],
        ids=[
            "states-its-length",
            "states-its-length-format-asked",
            "no-converter",
            "no-converter-format-asked",
            "dry-run",
            "dry-run-format-to-convert",
            "unknown-format",
            "unknown-format-format-asked",
        ],
    )
    async def test_speech_is_delivered_as_it_is_with_no_leaf_call(
        self,
        mocker: MockerFixture,
        speech: AudioContent,
        asked_format: SpeechOutputFormat | None,
        has_converter: bool,
        run_mode: PipeRunMode,
    ):
        content_generator = _wire(mocker=mocker, has_converter=has_converter)

        result = await _deliver(speech=speech, asked_format=asked_format, run_mode=run_mode)

        content_generator.make_readable_audio.assert_not_called()
        assert result == speech

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_of_a_format_no_converter_reads_is_not_measured(self, mocker: MockerFixture):
        content_generator = _wire(mocker=mocker, has_converter=True)
        mocker.patch(f"{_OPS_MODULE}.is_convertible_audio_format_key", return_value=False)

        result = await _deliver(speech=SPOKEN_MP3, asked_format=None)

        content_generator.make_readable_audio.assert_not_called()
        assert result == SPOKEN_MP3

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize(
        "unavailable",
        [AudioConverterUnavailableError("the converter is busy"), _converter_unavailable_carried_across_a_host_boundary()],
        ids=["in-process", "carried-across-a-host-boundary"],
    )
    async def test_speech_measured_while_the_converter_is_unavailable_is_delivered_without_a_length(
        self, mocker: MockerFixture, unavailable: Exception
    ):
        """The length guards nothing and the model is paid, so the step delivers its speech rather than failing."""
        content_generator = _wire(mocker=mocker, has_converter=True)
        content_generator.make_readable_audio = mocker.AsyncMock(side_effect=unavailable)
        log_warning = mocker.patch(f"{_OPS_MODULE}.log.warning")

        result = await _deliver(speech=SPOKEN_MP3, asked_format=SpeechOutputFormat.MP3)

        assert content_generator.make_readable_audio.call_count == 1
        assert (result, result.duration_seconds) == (SPOKEN_MP3, None)
        log_warning.assert_called_once()
        assert log_warning.call_args.args[0] == "Speech is delivered of unknown length since the audio converter is unavailable"
        assert log_warning.call_args.kwargs["fields"]["mime_type"] == "audio/mpeg"

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize(
        "failure",
        [_other_unavailability_carried_across_a_host_boundary(), _unexpected_failure_carried_across_a_host_boundary()],
        ids=["another-dependency-unavailable", "another-failure"],
    )
    async def test_a_measurement_failing_for_another_reason_still_fails_the_step(self, mocker: MockerFixture, failure: Exception):
        content_generator = _wire(mocker=mocker, has_converter=True)
        content_generator.make_readable_audio = mocker.AsyncMock(side_effect=failure)

        with pytest.raises(RecoveredProblemError):
            await _deliver(speech=SPOKEN_MP3, asked_format=None)

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_the_converter_is_unavailable_to_convert_still_fails_the_step(self, mocker: MockerFixture):
        spoken = AudioContent(url="pipelex-storage://run/generated/speech.wav", mime_type="audio/wav", source_text="Boarding now.")
        content_generator = _wire(mocker=mocker, has_converter=True)
        content_generator.make_readable_audio = mocker.AsyncMock(side_effect=AudioConverterUnavailableError("the converter is busy"))

        with pytest.raises(AudioConverterUnavailableError):
            await _deliver(speech=spoken, asked_format=SpeechOutputFormat.MP3)

    @pytest.mark.asyncio(loop_scope="class")
    async def test_speech_the_measurement_cannot_take_is_delivered_without_a_length(self, mocker: MockerFixture):
        """An undecodable speech comes back from the leaf as it was, of unknown length, and the step delivers it."""
        content_generator = _wire(
            mocker=mocker, has_converter=True, readable_audio=_readable(audio=SPOKEN_MP3, origin=AudioOrigin.MEASURED, target_label=None)
        )

        result = await _deliver(speech=SPOKEN_MP3, asked_format=None)

        assert content_generator.make_readable_audio.call_count == 1
        assert (result, result.duration_seconds) == (SPOKEN_MP3, None)

    @pytest.mark.parametrize(
        ("audio_format", "model", "expected_label"),
        [
            ("m4a", _transcription_model(inputs=["ogg", "mp3"]), "ogg-1ch-16000hz-16k"),
            ("m4a", _transcription_model(inputs=["mp3", "wav"]), "mp3-1ch-16000hz-32k"),
            ("m4a", _transcription_model(inputs=["wav", "ogg"], conversion_target="wav"), "wav-1ch-16000hz"),
            ("ogg", _transcription_model(inputs=["ogg"]), None),
            (None, _transcription_model(inputs=["ogg"]), None),
            ("m4a", _transcription_model(inputs=[]), None),
            ("m4a", _transcription_model(inputs=["m4a"]), None),
            ("midi", _transcription_model(inputs=["ogg"]), None),
        ],
        ids=["ogg-first", "mp3-when-no-ogg", "declared-target", "read-as-is", "unknown-format", "no-formats-listed", "m4a-read", "not-audio"],
    )
    def test_the_conversion_target_of_a_recording(self, audio_format: str | None, model: InferenceModelSpec, expected_label: str | None):
        target = recording_conversion_target(audio_format=audio_format, inference_model=model)
        assert (target.label if target is not None else None) == expected_label

    @pytest.mark.parametrize(
        ("asked_format", "outputs", "is_convertible", "expected"),
        [
            (SpeechOutputFormat.MP3, ["wav", "ogg_opus"], True, SpeechOutputFormat.OGG_OPUS),
            (SpeechOutputFormat.OGG_OPUS, ["wav", "mp3"], True, SpeechOutputFormat.MP3),
            (SpeechOutputFormat.MP3, ["wav"], True, SpeechOutputFormat.WAV),
            (SpeechOutputFormat.MP3, ["mp3", "wav"], True, SpeechOutputFormat.MP3),
            (SpeechOutputFormat.MP3, ["wav"], False, SpeechOutputFormat.MP3),
            (SpeechOutputFormat.MP3, [], True, SpeechOutputFormat.MP3),
            (None, ["wav"], True, None),
        ],
        ids=["compressed-first", "mp3-before-wav", "wav-when-nothing-else", "written", "no-converter", "no-formats-listed", "no-format-asked"],
    )
    def test_the_format_a_speech_model_is_asked_for(
        self, asked_format: SpeechOutputFormat | None, outputs: list[str], is_convertible: bool, expected: SpeechOutputFormat | None
    ):
        chosen = speech_generation_format(asked_format=asked_format, inference_model=_speech_model(outputs=outputs), is_convertible=is_convertible)
        assert chosen == expected
