import re
from typing import Any

import pytest
from pydantic import ValidationError

from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory


def _spec(
    *, model_type: ModelType = ModelType.TRANSCRIPTION, inputs: list[str], outputs: list[str] | None = None, conversion_target: Any = None
) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {}
    if conversion_target is not None:
        valued_constraints[ValuedConstraint.CONVERSION_TARGET] = conversion_target
    return InferenceModelSpec(
        backend_name="stub_backend",
        name="stub-audio-model",
        sdk="stub",
        model_type=model_type,
        model_id="stub-audio-model-1",
        inputs=inputs,
        outputs=outputs or ["transcript"],
        costs={CostCategory.INPUT: 0.0001},
        thinking_mode=ThinkingMode.NONE,
        max_tokens=None,
        max_prompt_images=None,
        valued_constraints=valued_constraints,
    )


class TestAudioConversionTarget:
    @pytest.mark.parametrize(
        ("inputs", "conversion_target", "expected_label"),
        [
            (["audio", "wav", "ogg", "mp3"], None, "ogg-1ch-16000hz-16k"),
            (["audio", "wav", "mp3"], None, "mp3-1ch-16000hz-32k"),
            (["audio", "wav", "flac"], None, "flac-1ch-16000hz"),
            (["audio", "wav"], None, "wav-1ch-16000hz"),
            (["audio", "m4a"], None, None),
            (["audio"], None, None),
            (["audio", "ogg", "flac"], "flac", "flac-1ch-16000hz"),
        ],
        ids=["ogg-first", "mp3", "flac", "wav", "nothing-a-converter-writes", "no-formats", "declared"],
    )
    def test_the_target_a_transcription_model_converts_into(self, inputs: list[str], conversion_target: str | None, expected_label: str | None):
        target = _spec(inputs=inputs, conversion_target=conversion_target).audio_conversion_target
        assert (target.label if target is not None else None) == expected_label

    @pytest.mark.parametrize(
        ("model_type", "inputs", "outputs", "conversion_target", "message"),
        [
            (ModelType.TRANSCRIPTION, ["audio", "ogg"], ["transcript"], "aac", "must be one of ogg, mp3, wav, flac"),
            (ModelType.TRANSCRIPTION, ["audio", "ogg"], ["transcript"], 3, "must be one of"),
            (ModelType.TRANSCRIPTION, ["audio", "ogg"], ["transcript"], "mp3", "a format its inputs ['ogg'] do not list"),
            (ModelType.TRANSCRIPTION, ["audio"], ["transcript"], "ogg", "a format its inputs [] do not list"),
            (ModelType.SPEECH_GEN, ["text"], ["audio", "mp3"], "mp3", "only a transcription model reads"),
        ],
        ids=["unknown-format", "not-a-string", "unread-format", "no-formats-listed", "not-transcription"],
    )
    def test_a_conversion_target_the_model_cannot_use_is_refused(
        self, model_type: ModelType, inputs: list[str], outputs: list[str], conversion_target: Any, message: str
    ):
        with pytest.raises(ValidationError, match=re.escape(message)):
            _spec(model_type=model_type, inputs=inputs, outputs=outputs, conversion_target=conversion_target)
