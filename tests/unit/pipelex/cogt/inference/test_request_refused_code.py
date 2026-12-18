"""``pipelex.provider.request_refused`` as a code: what it declares, and which failures of which family report it."""

from __future__ import annotations

import json

import pytest
from linkup import LinkupInvalidRequestError
from mthds.protocol.problem.registry import CoreCode, ProblemDomain, RetryVerdict, StepKind

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.inference.error_classification import ProviderErrorMetadata, UserActionKind, extract_linkup_metadata
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.inference.provider_name import ProviderName
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.error_tracking.error_tracking import reaches_error_trackers


class TestRequestRefusedCode:
    def test_the_code_reaches_the_error_trackers_and_invites_no_retry(self) -> None:
        """It is reported exactly as ``runtime.unexpected``, the code it replaces, is."""
        spec = error_code_spec(PipelexErrorCode.PROVIDER_REQUEST_REFUSED)
        replaced = error_code_spec(CoreCode.RUNTIME_UNEXPECTED)

        assert (spec.status, spec.domain, spec.retry) == (502, ProblemDomain.RUNTIME, RetryVerdict.NO)
        assert spec.actor_step is StepKind.REPORT
        assert spec.other_step is StepKind.REPORT
        assert spec.status is not None
        assert replaced.status is not None
        assert reaches_error_trackers(status=spec.status, domain=spec.domain)
        assert reaches_error_trackers(status=replaced.status, domain=replaced.domain)

    @pytest.mark.parametrize("family", list(InferenceErrorFamily))
    def test_every_family_reports_it_and_names_the_model(self, family: InferenceErrorFamily) -> None:
        metadata = ProviderErrorMetadata(
            provider=ProviderName.OPENAI, sdk_exception_type="BadRequestError", message="an unheard-of refusal", status_code=400
        )
        rendered = render_inference_error(
            metadata=metadata,
            classification=classify_inference_error(metadata, family=family),
            family=family,
            model_desc="test-model-desc",
            model_handle="test-model",
        )

        caller = rendered.to_problem(view=ProblemView.CALLER)
        assert caller.code == PipelexErrorCode.PROVIDER_REQUEST_REFUSED
        assert caller.params is not None
        assert caller.params.as_wire() == {"model": "test-model"}
        assert "unheard-of" not in json.dumps(caller.to_wire())

    @pytest.mark.parametrize("status_code", [405, 409, 411, 422])
    def test_another_unrecognized_4xx_keeps_its_reading(self, status_code: int) -> None:
        metadata = ProviderErrorMetadata(
            provider=ProviderName.OPENAI, sdk_exception_type="APIStatusError", message="an unheard-of refusal", status_code=status_code
        )

        classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)

        assert classification.category is InferenceErrorCategory.CONFIGURATION
        assert classification.user_action_kind is UserActionKind.CHANGE_INPUT
        assert classification.error_code == CoreCode.RUNTIME_UNEXPECTED

    @pytest.mark.parametrize("family", [InferenceErrorFamily.SEARCH, InferenceErrorFamily.EXTRACT])
    def test_linkups_unrecognized_400_reports_it_without_a_status(self, family: InferenceErrorFamily) -> None:
        """Linkup's SDK raises this class for a 400 whose code it does not know, and gives the error no status."""
        metadata = extract_linkup_metadata(LinkupInvalidRequestError("The Linkup API returned an invalid request error (400)."))

        assert metadata.status_code is None
        assert classify_inference_error(metadata, family=family).error_code == PipelexErrorCode.PROVIDER_REQUEST_REFUSED
