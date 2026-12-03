from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_reference import parse_model_reference
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenSetting
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.kernel.exceptions import (
    AudioModelCapabilityError,
    RecordingFormatUnsupportedError,
    RecordingTooLongError,
    SpeechGenDeckVoiceError,
    SpeechTextEmptyError,
    SpeechTextTooLongError,
)
from pipelex.kernel.speech_gen_ops import (
    build_speech_gen_job_params,
    check_deck_speech_voice,
    check_speech_gen_capabilities,
    check_speech_text,
)
from pipelex.kernel.transcription_ops import check_recording_for_model, check_transcription_capabilities, recording_format


def _spec(*, model_type: ModelType, inputs: list[str], outputs: list[str], valued_constraints: dict[ValuedConstraint, Any]) -> InferenceModelSpec:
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


def _transcription_model(*, outputs: list[str] | None = None, max_vocabulary_entries: int | None = 2) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {ValuedConstraint.MAX_AUDIO_DURATION_SECONDS: 3600}
    if max_vocabulary_entries is not None:
        valued_constraints[ValuedConstraint.MAX_VOCABULARY_ENTRIES] = max_vocabulary_entries
    return _spec(
        model_type=ModelType.TRANSCRIPTION,
        inputs=["audio", "wav", "mp3"],
        outputs=outputs or ["transcript", "speakers"],
        valued_constraints=valued_constraints,
    )


def _speech_model(*, outputs: list[str] | None = None, voices: list[str] | None = None) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {ValuedConstraint.MAX_CHARACTERS: 20}
    if voices is not None:
        valued_constraints[ValuedConstraint.VOICES] = voices
    return _spec(model_type=ModelType.SPEECH_GEN, inputs=["text"], outputs=outputs or ["audio", "mp3"], valued_constraints=valued_constraints)


def _caller_params(*, error: PipelexError) -> dict[str, Any]:
    problem = error.to_problem(view=ProblemView.CALLER)
    assert problem.params is not None
    return {"code": problem.code, **problem.params.as_wire()}


class TestAudioCapabilityChecks:
    @pytest.mark.parametrize(
        ("model", "job_params", "capability"),
        [
            (_transcription_model(outputs=["transcript"]), TranscriptionJobParams(speakers=True), "speaker labels"),
            (_transcription_model(max_vocabulary_entries=0), TranscriptionJobParams(vocabulary=["Lefèvre"]), "a vocabulary"),
            (_transcription_model(), TranscriptionJobParams(vocabulary=["Lefèvre", "Saint-Malo", "Cancale"]), "a vocabulary of 3 entries"),
        ],
        ids=["speakers", "no-vocabulary", "vocabulary-too-long"],
    )
    def test_a_transcription_asking_what_its_model_cannot_do_is_refused(
        self, model: InferenceModelSpec, job_params: TranscriptionJobParams, capability: str
    ) -> None:
        with pytest.raises(AudioModelCapabilityError) as raised:
            check_transcription_capabilities(inference_model=model, job_params=job_params, pipe_code="transcribe_call")
        assert _caller_params(error=raised.value) == {
            "code": CoreCode.MODEL_CAPABILITY_UNSUPPORTED,
            "model": "stub-audio-model",
            "capability": capability,
        }

    @pytest.mark.parametrize(
        "job_params",
        [
            TranscriptionJobParams(speakers=True, vocabulary=["Lefèvre", "Saint-Malo"]),
            TranscriptionJobParams(language="fr"),
        ],
    )
    def test_a_transcription_its_model_can_do_passes(self, job_params: TranscriptionJobParams) -> None:
        check_transcription_capabilities(inference_model=_transcription_model(), job_params=job_params, pipe_code="transcribe_call")
        # A model whose spec states no vocabulary bound takes any vocabulary.
        check_transcription_capabilities(
            inference_model=_transcription_model(max_vocabulary_entries=None),
            job_params=TranscriptionJobParams(vocabulary=["a", "b", "c", "d"]),
            pipe_code="transcribe_call",
        )

    def test_a_recording_in_a_format_the_model_does_not_read_is_refused(self) -> None:
        recording = AudioContent(url="pipelex-storage://scope/call.flac", mime_type="audio/x-flac")
        with pytest.raises(RecordingFormatUnsupportedError) as raised:
            check_recording_for_model(audio=recording, input_name="call", inference_model=_transcription_model())
        assert _caller_params(error=raised.value) == {
            "code": CoreCode.INPUT_FILE_TYPE_UNSUPPORTED,
            "input": "call",
            "format": "flac",
            "model": "stub-audio-model",
        }

    def test_a_recording_longer_than_the_model_takes_is_refused_in_whole_seconds(self) -> None:
        recording = AudioContent(url="pipelex-storage://scope/call.wav", mime_type="audio/wav", duration_seconds=3600.2)
        with pytest.raises(RecordingTooLongError) as raised:
            check_recording_for_model(audio=recording, input_name="call", inference_model=_transcription_model())
        assert _caller_params(error=raised.value) == {
            "code": CoreCode.INPUT_TOO_LARGE,
            "input": "call",
            "size": 3601,
            "limit": 3600,
            "unit": "seconds",
        }

    @pytest.mark.parametrize(
        ("recording", "expected_format"),
        [
            (AudioContent(url="pipelex-storage://scope/a.bin", mime_type="audio/x-wav"), "wav"),
            (AudioContent(url="pipelex-storage://scope/a.bin", mime_type="audio/mpeg; charset=binary"), "mp3"),
            (AudioContent(url="pipelex-storage://scope/a", filename="interview.M4A"), "m4a"),
            (AudioContent(url="pipelex-storage://scope/a", filename="call.mp3"), "mp3"),
            (AudioContent(url="pipelex-storage://scope/a", filename="memo.webm"), "webm"),
            (AudioContent(url="pipelex-storage://scope/a"), None),
        ],
        ids=["alias", "parameters", "extension", "extension-mp3", "extension-webm", "unknown"],
    )
    def test_a_recording_s_format_is_read_from_its_type_else_its_name(self, recording: AudioContent, expected_format: str | None) -> None:
        assert recording_format(audio=recording) == expected_format

    @pytest.mark.parametrize(
        "max_duration", [float("nan"), float("inf"), 0, -1, True, "3600"], ids=["nan", "inf", "zero", "negative", "bool", "text"]
    )
    def test_a_duration_limit_that_is_not_a_finite_positive_number_is_refused(self, max_duration: Any) -> None:
        with pytest.raises(ValueError, match="finite positive number of seconds"):
            _spec(
                model_type=ModelType.TRANSCRIPTION,
                inputs=["audio", "wav"],
                outputs=["transcript"],
                valued_constraints={ValuedConstraint.MAX_AUDIO_DURATION_SECONDS: max_duration},
            )

    @pytest.mark.parametrize(
        ("model_type", "inputs", "outputs", "unknown"),
        [
            (ModelType.TRANSCRIPTION, ["audio", "mp3", "mp4"], ["transcript"], "mp4"),
            (ModelType.TRANSCRIPTION, ["audio", "opus"], ["transcript"], "opus"),
            (ModelType.SPEECH_GEN, ["text"], ["audio", "opus"], "opus"),
        ],
        ids=["transcription-mp4", "transcription-opus", "speech-opus"],
    )
    def test_a_format_spelled_otherwise_than_the_runtime_is_refused(
        self, model_type: ModelType, inputs: list[str], outputs: list[str], unknown: str
    ) -> None:
        with pytest.raises(ValueError, match=f"'{unknown}'"):
            _spec(model_type=model_type, inputs=inputs, outputs=outputs, valued_constraints={})

    def test_a_recording_whose_format_and_length_are_unknown_reaches_the_model(self) -> None:
        recording = AudioContent(url="pipelex-storage://scope/a")
        check_recording_for_model(audio=recording, input_name="call", inference_model=_transcription_model())

    def test_the_step_s_voice_and_speed_override_its_setting_s(self) -> None:
        setting = SpeechGenSetting(model="speech-neural", voice="en-US-AvaNeural", speed=0.9)
        assert build_speech_gen_job_params(speech_gen_setting=setting) == SpeechGenJobParams(voice="en-US-AvaNeural", speed=0.9)
        assert build_speech_gen_job_params(
            speech_gen_setting=setting, voice="fr-FR-DeniseNeural", speed=1.5, output_format=SpeechOutputFormat.WAV
        ) == SpeechGenJobParams(voice="fr-FR-DeniseNeural", speed=1.5, output_format=SpeechOutputFormat.WAV)
        assert build_speech_gen_job_params(speech_gen_setting=SpeechGenSetting(model="speech-neural")) == SpeechGenJobParams()

    @pytest.mark.parametrize(
        ("model", "job_params", "capability"),
        [
            (_speech_model(voices=["en-US-AvaNeural"]), SpeechGenJobParams(voice="fr-FR-DeniseNeural"), "the voice 'fr-FR-DeniseNeural'"),
            (_speech_model(), SpeechGenJobParams(output_format=SpeechOutputFormat.OGG_OPUS), "the ogg_opus output format"),
        ],
        ids=["voice", "output-format"],
    )
    def test_a_speech_generation_asking_what_its_model_cannot_do_is_refused(
        self, model: InferenceModelSpec, job_params: SpeechGenJobParams, capability: str
    ) -> None:
        with pytest.raises(AudioModelCapabilityError) as raised:
            check_speech_gen_capabilities(inference_model=model, job_params=job_params, pipe_code="read_aloud")
        assert _caller_params(error=raised.value) == {
            "code": CoreCode.MODEL_CAPABILITY_UNSUPPORTED,
            "model": "stub-audio-model",
            "capability": capability,
        }

    @pytest.mark.parametrize(
        ("speech_gen_choice", "deck_choice_default", "setting"),
        [
            (parse_model_reference("$speech-narration-fr"), None, "speech_gen.presets.speech-narration-fr.voice"),
            (None, parse_model_reference("$speech-narration-fr"), "speech_gen.presets.speech-narration-fr.voice"),
            (None, SpeechGenSetting(model="speech-neural", voice="fr-FR-DeniseNeural"), "speech_gen.choice_default.voice"),
        ],
        ids=["preset", "deck-default-preset", "deck-default-inline"],
    )
    def test_a_deck_voice_its_model_does_not_speak_is_the_deck_s_fault(
        self, mocker: MockerFixture, speech_gen_choice: Any, deck_choice_default: Any, setting: str
    ) -> None:
        mocker.patch("pipelex.kernel.speech_gen_ops.served_speech_gen_model", return_value=_speech_model(voices=["en-US-AvaNeural"]))
        mocker.patch("pipelex.kernel.speech_gen_ops.get_model_deck", return_value=mocker.Mock(speech_gen_choice_default=deck_choice_default))
        with pytest.raises(SpeechGenDeckVoiceError) as raised:
            check_deck_speech_voice(
                speech_gen_choice=speech_gen_choice,
                speech_gen_setting=SpeechGenSetting(model="speech-neural", voice="fr-FR-DeniseNeural"),
                step_voice=None,
            )
        assert raised.value.to_problem(view=ProblemView.CALLER).code == PipelexErrorCode.CONFIG_INVALID
        assert raised.value.setting == setting

    @pytest.mark.parametrize(
        ("speech_gen_choice", "step_voice"),
        [
            (parse_model_reference("$speech-narration-fr"), "en-US-AvaNeural"),
            (SpeechGenSetting(model="speech-neural", voice="fr-FR-DeniseNeural"), None),
        ],
        ids=["the-step-s-own-voice", "an-inline-setting"],
    )
    def test_a_voice_the_method_chose_is_left_to_the_capability_check(
        self, mocker: MockerFixture, speech_gen_choice: Any, step_voice: str | None
    ) -> None:
        mocker.patch("pipelex.kernel.speech_gen_ops.served_speech_gen_model", return_value=_speech_model(voices=["en-US-AvaNeural"]))
        check_deck_speech_voice(
            speech_gen_choice=speech_gen_choice,
            speech_gen_setting=SpeechGenSetting(model="speech-neural", voice="fr-FR-DeniseNeural"),
            step_voice=step_voice,
        )

    def test_a_voice_is_unchecked_when_the_model_lists_none(self) -> None:
        check_speech_gen_capabilities(
            inference_model=_speech_model(),
            job_params=SpeechGenJobParams(voice="any-voice", output_format=SpeechOutputFormat.MP3),
            pipe_code="read_aloud",
        )

    def test_a_speech_text_longer_than_the_model_takes_is_refused_in_code_points(self) -> None:
        # Twenty-one code points, some of them more than one byte: the limit counts characters, not bytes.
        text = "Été à Saint-Malo, ok!"
        assert len(text) == 21
        with pytest.raises(SpeechTextTooLongError) as raised:
            check_speech_text(text=text, inference_model=_speech_model(), pipe_code="read_aloud")
        assert _caller_params(error=raised.value) == {
            "code": CoreCode.PIPE_PROMPT_TOO_LONG,
            "pipe": "read_aloud",
            "part": "speech_text",
            "size": 21,
            "limit": 20,
        }
        check_speech_text(text=text[:20], inference_model=_speech_model(), pipe_code="read_aloud")
        check_speech_text(text=text * 10, inference_model=None, pipe_code="read_aloud")

    def test_an_empty_speech_text_is_refused(self) -> None:
        with pytest.raises(SpeechTextEmptyError) as raised:
            check_speech_text(text=" \n ", inference_model=None, pipe_code="read_aloud")
        assert _caller_params(error=raised.value) == {"code": CoreCode.PIPE_PROMPT_EMPTY, "pipe": "read_aloud", "part": "speech_text"}
