"""Tests for FAL ImgGen worker SDK exception handling and error categorization."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest
from fal_client.auth import MissingCredentialsError
from fal_client.client import FalClientError, FalClientHTTPError, FalClientTimeoutError

from pipelex.cogt.exceptions import ImgGenGenerationError, ImgGenModelNotFoundError, InferenceErrorCategory, find_inference_error_category_in_chain
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.errors.problem import PipelexProblem, ProblemDiagnostics, ProblemView
from pipelex.providers.fal.fal_img_gen_worker import FalImgGenWorker
from tests.unit.pipelex.providers.fal.cases import FalErrorHandlingCases

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def _make_fal_http_error(status_code: int, message: str) -> FalClientHTTPError:
    """Create a FalClientHTTPError for testing."""
    request = httpx.Request("POST", "https://fal.ai/test")
    response = httpx.Response(status_code=status_code, request=request, text=message)
    return FalClientHTTPError(message=message, status_code=status_code, response_headers={}, response=response)


def _make_fal_timeout_error() -> FalClientTimeoutError:
    """Create a FalClientTimeoutError for testing."""
    return FalClientTimeoutError(timeout=30.0)


def _make_fal_client_error(message: str = "FAL client error") -> FalClientError:
    """Create a FalClientError for testing."""
    return FalClientError(message)


def _make_missing_credentials_error() -> MissingCredentialsError:
    """Create a minimal MissingCredentialsError for testing."""
    return MissingCredentialsError()


def _make_fal_img_gen_worker(mocker: MockerFixture) -> FalImgGenWorker:
    """Create a minimal FalImgGenWorker with mocked internals."""
    worker = object.__new__(FalImgGenWorker)
    mock_model = mocker.MagicMock()
    mock_model.desc = "test-fal-model"
    mock_model.model_id = "fal-ai/flux/dev"
    mock_model.name = "flux-dev"
    mock_model.rules = mocker.MagicMock()
    worker.inference_model = mock_model

    mock_client = mocker.MagicMock()
    mock_client.submit = mocker.AsyncMock()
    worker.fal_async_client = mock_client

    return worker


def _make_img_gen_job(mocker: MockerFixture) -> Any:
    """Create a mock ImgGen job."""
    job = mocker.MagicMock()
    job.img_gen_prompt.positive_text = "a sunset over mountains"
    job.job_report.img_gen_tokens_usage = None
    return job


def _diagnostics_of(problem: PipelexProblem) -> ProblemDiagnostics:
    """The operator's diagnostics of a problem built in the operator view."""
    assert problem.diagnostics is not None
    return problem.diagnostics


@pytest.mark.asyncio(loop_scope="class")
class TestFalWorkerErrorHandling:
    """Tests for FAL ImgGen worker SDK exception handling and error categorization."""

    @pytest.mark.parametrize(
        ("_topic", "status_code", "message", "expected_category", "expected_user_action_kind"),
        FalErrorHandlingCases.HTTP_ERROR_CASES,
    )
    async def test_http_error_categorization(
        self,
        mocker: MockerFixture,
        _topic: str,
        status_code: int,
        message: str,
        expected_category: InferenceErrorCategory,
        expected_user_action_kind: UserActionKind,
    ) -> None:
        """FalClientHTTPError is caught and categorized correctly based on status code."""
        worker = _make_fal_img_gen_worker(mocker)
        sdk_exc = _make_fal_http_error(status_code, message)
        worker.fal_async_client.submit.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        mocker.patch(
            "pipelex.providers.fal.fal_img_gen_worker.ImgGenArgsFactory.make_args_for_model",
            new_callable=mocker.AsyncMock,
            return_value={"prompt": "test", "model": "test-model-id"},
        )

        with pytest.raises(ImgGenGenerationError) as exc_info:
            await worker._submit_and_get_result(img_gen_job=_make_img_gen_job(mocker), nb_images=1)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_user_action_kind
        assert exc_info.value.__cause__ is sdk_exc
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "fal"
        assert exc_info.value.provider_metadata.status_code == status_code

    async def test_not_found_404_raises_img_gen_model_not_found_error(self, mocker: MockerFixture) -> None:
        """A 404 specializes to ImgGenModelNotFoundError (CONFIGURATION, CHANGE_MODEL)."""
        worker = _make_fal_img_gen_worker(mocker)
        sdk_exc = _make_fal_http_error(404, "model not found")
        worker.fal_async_client.submit.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        mocker.patch(
            "pipelex.providers.fal.fal_img_gen_worker.ImgGenArgsFactory.make_args_for_model",
            new_callable=mocker.AsyncMock,
            return_value={"prompt": "test", "model": "test-model-id"},
        )

        with pytest.raises(ImgGenModelNotFoundError) as exc_info:
            await worker._submit_and_get_result(img_gen_job=_make_img_gen_job(mocker), nb_images=1)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is InferenceErrorCategory.CONFIGURATION
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.CHANGE_MODEL
        assert exc_info.value.model_handle == "flux-dev"
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.status_code == 404

    @pytest.mark.parametrize(
        ("_topic", "expected_category", "expected_user_action_kind"),
        FalErrorHandlingCases.MISSING_CREDENTIALS_CASES,
    )
    async def test_missing_credentials_is_configuration(
        self,
        mocker: MockerFixture,
        _topic: str,
        expected_category: InferenceErrorCategory,
        expected_user_action_kind: UserActionKind,
    ) -> None:
        """MissingCredentialsError is caught and categorized as CONFIGURATION."""
        worker = _make_fal_img_gen_worker(mocker)
        sdk_exc = _make_missing_credentials_error()
        worker.fal_async_client.submit.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        mocker.patch(
            "pipelex.providers.fal.fal_img_gen_worker.ImgGenArgsFactory.make_args_for_model",
            new_callable=mocker.AsyncMock,
            return_value={"prompt": "test", "model": "test-model-id"},
        )

        with pytest.raises(ImgGenGenerationError) as exc_info:
            await worker._submit_and_get_result(img_gen_job=_make_img_gen_job(mocker), nb_images=1)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_user_action_kind
        assert exc_info.value.__cause__ is sdk_exc

    @pytest.mark.parametrize(
        ("_topic", "expected_category", "expected_user_action_kind"),
        FalErrorHandlingCases.TIMEOUT_CASES,
    )
    async def test_timeout_error_is_an_unknown_outcome(
        self,
        mocker: MockerFixture,
        _topic: str,
        expected_category: InferenceErrorCategory,
        expected_user_action_kind: UserActionKind,
    ) -> None:
        """FalClientTimeoutError is caught and categorized as TRANSIENT."""
        worker = _make_fal_img_gen_worker(mocker)
        sdk_exc = _make_fal_timeout_error()
        worker.fal_async_client.submit.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        mocker.patch(
            "pipelex.providers.fal.fal_img_gen_worker.ImgGenArgsFactory.make_args_for_model",
            new_callable=mocker.AsyncMock,
            return_value={"prompt": "test", "model": "test-model-id"},
        )

        with pytest.raises(ImgGenGenerationError) as exc_info:
            await worker._submit_and_get_result(img_gen_job=_make_img_gen_job(mocker), nb_images=1)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_user_action_kind
        assert exc_info.value.__cause__ is sdk_exc
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.sdk_exception_type == "FalClientTimeoutError"

    @pytest.mark.parametrize(
        ("_topic", "expected_category", "expected_user_action_kind"),
        FalErrorHandlingCases.GENERIC_CLIENT_ERROR_CASES,
    )
    async def test_generic_client_error_is_an_unknown_outcome(
        self,
        mocker: MockerFixture,
        _topic: str,
        expected_category: InferenceErrorCategory,
        expected_user_action_kind: UserActionKind,
    ) -> None:
        """FalClientError is caught and categorized as TRANSIENT."""
        worker = _make_fal_img_gen_worker(mocker)
        sdk_exc = _make_fal_client_error()
        worker.fal_async_client.submit.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        mocker.patch(
            "pipelex.providers.fal.fal_img_gen_worker.ImgGenArgsFactory.make_args_for_model",
            new_callable=mocker.AsyncMock,
            return_value={"prompt": "test", "model": "test-model-id"},
        )

        with pytest.raises(ImgGenGenerationError) as exc_info:
            await worker._submit_and_get_result(img_gen_job=_make_img_gen_job(mocker), nb_images=1)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_user_action_kind
        assert exc_info.value.__cause__ is sdk_exc
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.sdk_exception_type == "FalClientError"

    @pytest.mark.builds_problems_without_required_params(
        reason="calls the worker below its public method, whose enrichment names the model and the provider"
    )
    async def test_problem_includes_category(self, mocker: MockerFixture) -> None:
        """The category stays on the chain, and the problem takes the retry verdict of the code it gives."""
        worker = _make_fal_img_gen_worker(mocker)
        sdk_exc = _make_fal_http_error(402, "Payment required")
        worker.fal_async_client.submit.side_effect = sdk_exc  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        mocker.patch(
            "pipelex.providers.fal.fal_img_gen_worker.ImgGenArgsFactory.make_args_for_model",
            new_callable=mocker.AsyncMock,
            return_value={"prompt": "test", "model": "test-model-id"},
        )

        with pytest.raises(ImgGenGenerationError) as exc_info:
            await worker._submit_and_get_result(img_gen_job=_make_img_gen_job(mocker), nb_images=1)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        error = exc_info.value
        problem = error.to_problem(view=ProblemView.OPERATOR)
        assert find_inference_error_category_in_chain(error) == "capacity"
        assert problem.is_retryable is False
        assert _diagnostics_of(problem).error_class == "ImgGenGenerationError"
        assert exc_info.value.error_category is InferenceErrorCategory.CAPACITY
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.CHECK_BILLING
