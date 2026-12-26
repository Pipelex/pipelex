"""Tests for Bedrock LLM worker provider_metadata + semantic UserActionKind."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCompletionError, LLMModelNotFoundError
from pipelex.cogt.inference.error_classification import UserActionKind
from tests.unit.pipelex.providers.bedrock.conftest import make_bedrock_llm_worker, make_llm_job, patch_simple_message


def _make_bedrock_client_error(error_code: str, error_message: str, status_code: int | None = None, request_id: str | None = None) -> ClientError:
    response: dict[str, Any] = {"Error": {"Code": error_code, "Message": error_message}}
    metadata: dict[str, Any] = {}
    if status_code is not None:
        metadata["HTTPStatusCode"] = status_code
    if request_id is not None:
        metadata["RequestId"] = request_id
    if metadata:
        response["ResponseMetadata"] = metadata
    return ClientError(error_response=cast("Any", response), operation_name="Converse")


@pytest.mark.asyncio(loop_scope="class")
class TestBedrockWorkerSemantic:
    """Each Bedrock ClientError branch carries semantic UserActionKind + provider_metadata."""

    @pytest.mark.parametrize(
        ("error_code", "error_message", "status_code", "expected_category", "expected_kind"),
        [
            # Bedrock has no balance to spend: none of its answers is a spent quota, whatever its words
            ("ServiceQuotaExceededException", "Quota exceeded", 400, InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            ("ThrottlingException", "Quota limit exceeded for this account", 429, InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            ("ThrottlingException", "Rate exceeded", 429, InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            ("AccessDeniedException", "Not authorized", 403, InferenceErrorCategory.CONFIGURATION, UserActionKind.CHECK_CREDENTIALS),
            ("ValidationException", "Invalid request", 400, InferenceErrorCategory.UNKNOWN, UserActionKind.CONTACT_SUPPORT),
            ("ModelNotReadyException", "Model not ready", 503, InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            ("ServiceUnavailableException", "Service unavailable", 503, InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            # Unhandled error code on a 4xx status: non-retryable client error, not TRANSIENT.
            ("UnknownAWSException", "Mystery client failure", 409, InferenceErrorCategory.CONFIGURATION, UserActionKind.CHANGE_INPUT),
            ("UnknownAWSException", "Mystery failure", 500, InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
        ],
    )
    async def test_client_error_carries_semantic_user_action(
        self,
        mocker: MockerFixture,
        error_code: str,
        error_message: str,
        status_code: int,
        expected_category: InferenceErrorCategory,
        expected_kind: UserActionKind,
    ) -> None:
        worker = make_bedrock_llm_worker(mocker)
        sdk_exc = _make_bedrock_client_error(error_code, error_message, status_code=status_code, request_id="aws-req-1")
        worker.bedrock_client_for_text.chat.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        patch_simple_message(mocker)

        with pytest.raises(LLMCompletionError) as exc_info:
            await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_kind
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "bedrock"
        assert exc_info.value.provider_metadata.sdk_exception_type == "ClientError"
        assert exc_info.value.provider_metadata.status_code == status_code
        assert exc_info.value.provider_metadata.request_id == "aws-req-1"
        assert exc_info.value.provider_metadata.provider_error_code == error_code
        assert exc_info.value.__cause__ is sdk_exc

    async def test_resource_not_found_raises_llm_model_not_found_error(self, mocker: MockerFixture) -> None:
        """A ResourceNotFoundException specializes to LLMModelNotFoundError (CONFIGURATION, CHANGE_MODEL)."""
        worker = make_bedrock_llm_worker(mocker)
        sdk_exc = _make_bedrock_client_error("ResourceNotFoundException", "Model not found", status_code=404, request_id="aws-req-1")
        worker.bedrock_client_for_text.chat.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        patch_simple_message(mocker)

        with pytest.raises(LLMModelNotFoundError) as exc_info:
            await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is InferenceErrorCategory.CONFIGURATION
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.CHANGE_MODEL
        assert exc_info.value.model_handle == "anthropic.claude-3"
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.status_code == 404
        assert exc_info.value.__cause__ is sdk_exc
