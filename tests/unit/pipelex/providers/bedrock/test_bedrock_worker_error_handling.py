"""Tests for Bedrock worker ClientError exception handling and error categorization."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from botocore.exceptions import ClientError
from mthds.protocol.problem.registry import CoreCode

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCompletionError, find_inference_error_category_in_chain
from pipelex.errors.problem import PipelexProblem, ProblemDiagnostics, ProblemView
from tests.unit.pipelex.providers.bedrock.cases import BedrockLLMErrorHandlingCases
from tests.unit.pipelex.providers.bedrock.conftest import make_bedrock_llm_worker, make_llm_job, patch_simple_message


def _make_bedrock_client_error(error_code: str, error_message: str) -> ClientError:
    """Create a botocore ClientError with the given error code and message."""
    return ClientError(
        error_response={"Error": {"Code": error_code, "Message": error_message}},
        operation_name="Converse",
    )


def _diagnostics_of(problem: PipelexProblem) -> ProblemDiagnostics:
    """The operator's diagnostics of a problem built in the operator view."""
    assert problem.diagnostics is not None
    return problem.diagnostics


@pytest.mark.asyncio(loop_scope="class")
class TestBedrockWorkerErrorHandling:
    """Tests for Bedrock worker ClientError exception handling and error categorization."""

    # ---- ClientError tests ----

    @pytest.mark.parametrize(
        ("_topic", "error_code", "error_message", "expected_category", "expected_action_substring"),
        BedrockLLMErrorHandlingCases.CLIENT_ERROR_CASES,
    )
    async def test_client_error_classification(
        self,
        mocker: MockerFixture,
        _topic: str,
        error_code: str,
        error_message: str,
        expected_category: InferenceErrorCategory,
        expected_action_substring: str | None,
    ) -> None:
        """ClientError is caught and categorized correctly by the Bedrock LLM worker."""
        worker = make_bedrock_llm_worker(mocker)
        sdk_exc = _make_bedrock_client_error(error_code, error_message)
        worker.bedrock_client_for_text.chat.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        patch_simple_message(mocker)

        with pytest.raises(LLMCompletionError) as exc_info:
            await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.__cause__ is sdk_exc
        if expected_action_substring:
            assert exc_info.value.user_action is not None
            assert expected_action_substring in exc_info.value.user_action.detail.lower()

    # ---- Problem integration ----

    @pytest.mark.parametrize(
        ("error_code", "error_message", "expected_category", "expected_is_retryable", "expected_code"),
        [
            pytest.param("ThrottlingException", "Rate exceeded for model", "transient", True, CoreCode.PROVIDER_RATE_LIMITED, id="throttling"),
            # AWS says a service-quota refusal can be resubmitted later, so it is a rate limit
            pytest.param(
                "ServiceQuotaExceededException",
                "Service quota exceeded",
                "transient",
                True,
                CoreCode.PROVIDER_RATE_LIMITED,
                id="service_quota_exceeded",
            ),
            pytest.param("AccessDeniedException", "Access denied", "configuration", False, CoreCode.PROVIDER_CREDENTIAL_REFUSED, id="access_denied"),
        ],
    )
    @pytest.mark.builds_problems_without_required_params(
        reason="calls the worker below its public method, whose enrichment names the model and the provider"
    )
    async def test_problem_retry_verdict(
        self,
        mocker: MockerFixture,
        error_code: str,
        error_message: str,
        expected_category: str,
        expected_is_retryable: bool,
        expected_code: CoreCode,
    ) -> None:
        """The problem of a TRANSIENT Bedrock error invites a retry, and that of a CONFIGURATION error does not."""
        worker = make_bedrock_llm_worker(mocker)
        sdk_exc = _make_bedrock_client_error(error_code, error_message)
        worker.bedrock_client_for_text.chat.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
        patch_simple_message(mocker)

        with pytest.raises(LLMCompletionError) as exc_info:
            await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        error = exc_info.value
        problem = error.to_problem(view=ProblemView.OPERATOR)
        assert find_inference_error_category_in_chain(error) == expected_category
        assert problem.is_retryable is expected_is_retryable
        assert problem.code == expected_code
        assert _diagnostics_of(problem).error_class == "LLMCompletionError"
