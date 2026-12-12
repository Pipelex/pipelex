from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from mthds.protocol.problem.registry import CoreCode, ModelUnavailableReason

from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.errors.problem import ProblemView, missing_required_params
from pipelex.plugins.exceptions import InferenceBackendNotFoundError
from pipelex.plugins.inference_backend_registry import InferenceBackendRegistry, InferenceFamily

if TYPE_CHECKING:
    from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract


def _noop_make_worker(**_kwargs: object) -> InferenceWorkerAbstract:
    msg = "This backend is looked up, never called"
    raise AssertionError(msg)


class TestInferenceBackendLookup:
    @pytest.mark.parametrize(
        ("family", "model_type"),
        [
            (InferenceFamily.LLM, ModelType.LLM),
            (InferenceFamily.IMG_GEN, ModelType.IMG_GEN),
            (InferenceFamily.EXTRACT, ModelType.TEXT_EXTRACTOR),
            (InferenceFamily.SEARCH, ModelType.SEARCH),
            (InferenceFamily.DOC_GEN, ModelType.DOC_GEN),
            (InferenceFamily.JUDGMENT, ModelType.JUDGMENT),
            (InferenceFamily.TRANSCRIPTION, ModelType.TRANSCRIPTION),
            (InferenceFamily.SPEECH_GEN, ModelType.SPEECH_GEN),
        ],
    )
    def test_each_family_names_the_kind_of_model_its_worker_calls(self, family: InferenceFamily, model_type: ModelType) -> None:
        """An extraction worker calls a text extractor, the one family whose model type is not spelled as the family is."""
        assert family.model_type == model_type

    def test_a_registered_backend_is_returned(self) -> None:
        registry = InferenceBackendRegistry({(InferenceFamily.LLM, "known_sdk"): _noop_make_worker})

        assert registry.lookup(family=InferenceFamily.LLM, sdk="known_sdk", model="some-model") is _noop_make_worker

    @pytest.mark.parametrize("family", list(InferenceFamily))
    def test_a_miss_states_the_model_it_could_not_serve(self, family: InferenceFamily) -> None:
        """No plugin registered a backend for the model's sdk, so no backend serves the model: `model.unavailable`, `not_served`."""
        registry = InferenceBackendRegistry({(InferenceFamily.LLM, "known_sdk"): _noop_make_worker})

        with pytest.raises(InferenceBackendNotFoundError) as exc_info:
            registry.lookup(family=family, sdk="unregistered_sdk", model="nano-banana-3")

        error = exc_info.value
        assert error.model == "nano-banana-3"
        assert error.model_type == family.model_type
        assert error.sdk == "unregistered_sdk"
        problem = error.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.MODEL_UNAVAILABLE
        assert problem.params is not None
        params = problem.params.as_wire()
        assert params == {"model": "nano-banana-3", "model_type": family.model_type, "reason": ModelUnavailableReason.NOT_SERVED}
        assert missing_required_params(code=CoreCode.MODEL_UNAVAILABLE, params=params) == []
