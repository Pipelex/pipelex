"""Tests for OpenAI Completions ImgGen worker SDK exception handling and error categorization."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import openai
import pytest

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import ImgGenGenerationError, ImgGenModelNotFoundError, InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.providers.openai.openai_completions_img_gen_worker import OpenAICompletionsImgGenWorker

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _make_response(status_code: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status_code=status_code, request=_REQUEST, headers=headers or {})


def _make_worker(mocker: MockerFixture) -> OpenAICompletionsImgGenWorker:
    """Create a minimal worker with mocked internals."""
    worker = object.__new__(OpenAICompletionsImgGenWorker)
    worker.fixed_output_format = None
    mock_model = mocker.MagicMock()
    mock_model.desc = "test-openai-completions-img"
    mock_model.model_id = "gemini-2.5-flash-image-preview"
    mock_model.name = "gemini-2.5-flash-image-preview"
    mock_model.backend_name = "openrouter"
    mock_model.tag = "test-tag"
    worker.inference_model = mock_model

    mock_client = mocker.MagicMock()
    mock_client.chat.completions.create = mocker.AsyncMock()
    worker.openai_client = mock_client

    mock_factory = mocker.MagicMock()
    mock_factory.make_extras.return_value = ({}, {})
    worker.openai_completions_factory = mock_factory

    return worker


def _make_img_gen_job(mocker: MockerFixture) -> Any:
    job = mocker.MagicMock()
    job.img_gen_prompt.positive_text = "a sunset over mountains"
    job.img_gen_prompt.input_images = None
    job.job_params.output_format = None
    job.job_report.img_gen_tokens_usage = None
    return job


@pytest.mark.asyncio(loop_scope="class")
class TestOpenAICompletionsImgGenWorkerErrorHandling:
    """Verifies categorization, metadata, and semantic UserActionKind values."""

    @pytest.mark.parametrize(
        ("sdk_exc", "expected_class", "expected_category", "expected_action_kind", "expected_status_code"),
        [
            pytest.param(
                openai.RateLimitError(
                    "rate limited",
                    response=_make_response(429, headers={"x-request-id": "req_1"}),
                    body={"type": "rate_limit_error", "code": "rate_limit_exceeded"},
                ),
                ImgGenGenerationError,
                InferenceErrorCategory.TRANSIENT,
                UserActionKind.WAIT_AND_RETRY,
                429,
                id="rate_limit",
            ),
            pytest.param(
                openai.RateLimitError(
                    "You exceeded your current quota - insufficient_quota",
                    response=_make_response(429),
                    body={"type": "insufficient_quota", "code": "insufficient_quota"},
                ),
                ImgGenGenerationError,
                InferenceErrorCategory.CAPACITY,
                UserActionKind.CHECK_BILLING,
                429,
                id="quota",
            ),
            # An image generation is billed and not idempotent: once sent, a failure to answer is an unknown outcome
            pytest.param(
                openai.APITimeoutError(request=_REQUEST),
                ImgGenGenerationError,
                InferenceErrorCategory.AMBIGUOUS,
                UserActionKind.WAIT_AND_RETRY,
                None,
                id="timeout",
            ),
            pytest.param(
                openai.APIConnectionError(message="boom", request=_REQUEST),
                ImgGenGenerationError,
                InferenceErrorCategory.AMBIGUOUS,
                UserActionKind.WAIT_AND_RETRY,
                None,
                id="connection",
            ),
            pytest.param(
                openai.InternalServerError("server error", response=_make_response(500), body={"type": "server_error"}),
                ImgGenGenerationError,
                InferenceErrorCategory.AMBIGUOUS,
                UserActionKind.WAIT_AND_RETRY,
                500,
                id="server_error",
            ),
            pytest.param(
                openai.BadRequestError(
                    "blocked by safety filter",
                    response=_make_response(400),
                    body={"type": "image_generation_user_error", "code": "content_policy_violation"},
                ),
                ImgGenGenerationError,
                InferenceErrorCategory.CONTENT,
                UserActionKind.CHANGE_INPUT,
                400,
                id="content_policy",
            ),
            pytest.param(
                openai.BadRequestError(
                    "missing field",
                    response=_make_response(400),
                    body={"type": "invalid_request_error", "code": "missing_field"},
                ),
                ImgGenGenerationError,
                InferenceErrorCategory.UNKNOWN,
                UserActionKind.CONTACT_SUPPORT,
                400,
                id="unexplained_bad_request",
            ),
            pytest.param(
                openai.AuthenticationError(
                    "bad key",
                    response=_make_response(401),
                    body={"type": "invalid_request_error", "code": "invalid_api_key"},
                ),
                ImgGenGenerationError,
                InferenceErrorCategory.CONFIGURATION,
                UserActionKind.CHECK_CREDENTIALS,
                401,
                id="auth",
            ),
            pytest.param(
                openai.PermissionDeniedError(
                    "permission denied",
                    response=_make_response(403),
                    body={"type": "permission_denied", "code": "permission_denied"},
                ),
                ImgGenGenerationError,
                InferenceErrorCategory.CONFIGURATION,
                UserActionKind.CHECK_CREDENTIALS,
                403,
                id="permission_denied",
            ),
            pytest.param(
                openai.NotFoundError(
                    "model not found",
                    response=_make_response(404),
                    body={"type": "invalid_request_error", "code": "model_not_found"},
                ),
                ImgGenModelNotFoundError,
                InferenceErrorCategory.CONFIGURATION,
                UserActionKind.CHANGE_MODEL,
                404,
                id="model_not_found",
            ),
            # The last two reach the generic APIStatusError fallback
            pytest.param(
                openai.ConflictError("conflict", response=_make_response(409), body=None),
                ImgGenGenerationError,
                InferenceErrorCategory.CONFIGURATION,
                UserActionKind.CHANGE_INPUT,
                409,
                id="conflict",
            ),
            pytest.param(
                openai.APIStatusError("service unavailable", response=_make_response(503), body=None),
                ImgGenGenerationError,
                InferenceErrorCategory.AMBIGUOUS,
                UserActionKind.WAIT_AND_RETRY,
                503,
                id="service_unavailable",
            ),
        ],
    )
    async def test_sdk_error_is_classified(
        self,
        mocker: MockerFixture,
        sdk_exc: openai.APIError,
        expected_class: type[ImgGenGenerationError],
        expected_category: InferenceErrorCategory,
        expected_action_kind: UserActionKind,
        expected_status_code: int | None,
    ) -> None:
        worker = _make_worker(mocker)
        worker.openai_client.chat.completions.create.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        with pytest.raises(expected_class) as exc_info:
            await worker._gen_image(img_gen_job=_make_img_gen_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_action_kind
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.status_code == expected_status_code
