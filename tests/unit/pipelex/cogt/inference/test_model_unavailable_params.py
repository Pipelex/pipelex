"""Every inference failure the Render step reports as ``model.unavailable`` states its model, model type and reason.

The registry's ``model.unavailable`` requires ``model``, ``model_type`` and ``reason``, and its detail sentence names
each of them. A problem built without one of them falls back on the code's title, so the caller loses the sentence
that says what is wrong. A service entry may not state these parameters, which the runtime reserves for itself, so
the Render step states them for every path that ends in ``model.unavailable``: a model the provider does not know
(``unknown_at_provider``), a model an integration does not allow for this caller (``not_allowed``), and a service
entry that reports the code without the not-found flag, such as a gateway whose integration for the model is
disabled (``not_served``).

Each path is held to the same assertion, that the caller's problem lacks no parameter its code requires, so a path
added later that forgets them is a red test rather than a warning in a log.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.registry import CoreCode, ModelUnavailableReason

from pipelex.cogt.exceptions import CogtError, InferenceErrorCategory, ModelNotFoundError
from pipelex.cogt.inference.error_classification import MODEL_NOT_ALLOWED_ERROR_CODE, ProviderErrorMetadata, UserActionKind
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.inference.provider_name import ProviderName
from pipelex.cogt.inference.service_error_vocabulary import ServiceErrorCode, ServiceErrorVocabulary
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.errors.problem import ProblemView, missing_required_params

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_ACCESSOR = "pipelex.cogt.inference.error_classify.get_optional_service_error_vocabulary"

# The deck's handle for the model, which the parameters name, and the backend's own id for it, which they never name.
_MODEL_HANDLE = "nano-banana-3"
_MODEL_WIRE_ID = "gemini-3-pro-image-preview"

# The kind of model each family's worker calls.
_FAMILY_MODEL_TYPES: dict[InferenceErrorFamily, ModelType] = {
    InferenceErrorFamily.LLM: ModelType.LLM,
    InferenceErrorFamily.IMG_GEN: ModelType.IMG_GEN,
    InferenceErrorFamily.EXTRACT: ModelType.TEXT_EXTRACTOR,
    InferenceErrorFamily.SEARCH: ModelType.SEARCH,
    InferenceErrorFamily.JUDGMENT: ModelType.JUDGMENT,
    InferenceErrorFamily.TRANSCRIPTION: ModelType.TRANSCRIPTION,
    InferenceErrorFamily.SPEECH_GEN: ModelType.SPEECH_GEN,
}

# A gateway entry reporting the code without the not-found flag: the gateway knows the model, but the integration
# that serves it is disabled, as when the integration's credentials are unset.
_DISABLED_INTEGRATION = ServiceErrorCode(
    code="svc-disabled-integration",
    category=InferenceErrorCategory.CONFIGURATION,
    user_action_kind=UserActionKind.CONTACT_SUPPORT,
    error_code=CoreCode.MODEL_UNAVAILABLE,
    detail="The integration that serves this model is disabled — contact support.",
)
# A gateway entry flagged not-found: the gateway does not know the model at all.
_UNKNOWN_MODEL = ServiceErrorCode(
    code="svc-unknown-model",
    category=InferenceErrorCategory.CONFIGURATION,
    user_action_kind=UserActionKind.CHANGE_MODEL,
    error_code=CoreCode.MODEL_UNAVAILABLE,
    detail="The service does not serve that model.",
    is_model_not_found=True,
)


def _vocabulary() -> ServiceErrorVocabulary:
    return ServiceErrorVocabulary({entry.code: entry for entry in (_DISABLED_INTEGRATION, _UNKNOWN_MODEL)})


def _metadata(*, status_code: int, code: str | None) -> ProviderErrorMetadata:
    return ProviderErrorMetadata(
        provider=ProviderName.GATEWAY,
        sdk_exception_type="HTTPStatusError",
        message=f"refused for {_MODEL_WIRE_ID}",
        status_code=status_code,
        provider_error_code=code,
    )


def _render(*, metadata: ProviderErrorMetadata, family: InferenceErrorFamily) -> CogtError:
    return render_inference_error(
        metadata=metadata,
        classification=classify_inference_error(metadata, family=family),
        family=family,
        model_desc=f"{_MODEL_HANDLE} → Model[{_MODEL_WIRE_ID}]",
        model_handle=_MODEL_HANDLE,
    )


def _caller_params(error: CogtError) -> dict[str, Any]:
    problem = error.to_problem(view=ProblemView.CALLER)
    assert problem.code == CoreCode.MODEL_UNAVAILABLE
    assert problem.params is not None
    return problem.params.as_wire()


def _assert_states_the_model(*, error: CogtError, family: InferenceErrorFamily, reason: ModelUnavailableReason) -> None:
    params = _caller_params(error)
    assert params == {"model": _MODEL_HANDLE, "model_type": _FAMILY_MODEL_TYPES[family], "reason": reason}
    assert missing_required_params(code=CoreCode.MODEL_UNAVAILABLE, params=params) == []


@pytest.mark.parametrize("family", list(InferenceErrorFamily))
class TestEveryPathToModelUnavailable:
    def test_a_service_entry_without_the_not_found_flag_states_not_served(self, mocker: MockerFixture, family: InferenceErrorFamily) -> None:
        """The path that stated nothing: the entry may not state the parameters, so the runtime must."""
        mocker.patch(_ACCESSOR, return_value=_vocabulary())

        error = _render(metadata=_metadata(status_code=400, code=_DISABLED_INTEGRATION.code), family=family)

        assert not isinstance(error, ModelNotFoundError)
        _assert_states_the_model(error=error, family=family, reason=ModelUnavailableReason.NOT_SERVED)

    def test_a_service_entry_flagged_not_found_states_unknown_at_provider(self, mocker: MockerFixture, family: InferenceErrorFamily) -> None:
        mocker.patch(_ACCESSOR, return_value=_vocabulary())

        error = _render(metadata=_metadata(status_code=400, code=_UNKNOWN_MODEL.code), family=family)

        assert isinstance(error, ModelNotFoundError)
        _assert_states_the_model(error=error, family=family, reason=ModelUnavailableReason.UNKNOWN_AT_PROVIDER)

    def test_a_404_states_unknown_at_provider(self, mocker: MockerFixture, family: InferenceErrorFamily) -> None:
        mocker.patch(_ACCESSOR, return_value=None)

        error = _render(metadata=_metadata(status_code=404, code=None), family=family)

        assert isinstance(error, ModelNotFoundError)
        _assert_states_the_model(error=error, family=family, reason=ModelUnavailableReason.UNKNOWN_AT_PROVIDER)

    def test_a_model_not_allowed_refusal_states_not_allowed(self, mocker: MockerFixture, family: InferenceErrorFamily) -> None:
        mocker.patch(_ACCESSOR, return_value=None)

        error = _render(metadata=_metadata(status_code=412, code=MODEL_NOT_ALLOWED_ERROR_CODE), family=family)

        assert not isinstance(error, ModelNotFoundError)
        _assert_states_the_model(error=error, family=family, reason=ModelUnavailableReason.NOT_ALLOWED)
