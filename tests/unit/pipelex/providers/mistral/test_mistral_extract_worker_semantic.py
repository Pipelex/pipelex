"""Tests for Mistral extract worker provider_metadata + semantic UserActionKind."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx2
import pytest
from mistralai.client.errors import MistralError
from mthds.protocol.problem.registry import CoreCode

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import ExtractCapabilityError, ExtractJobFailureError, ExtractModelNotFoundError, InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.providers.mistral.mistral_extract_worker import MistralExtractWorker
from pipelex.tools.uri.prepared_file import PreparedFileLocalPath


def _make_mistral_error(status_code: int, message: str) -> MistralError:
    request = httpx2.Request("POST", "https://api.mistral.ai/v1/ocr")
    response = httpx2.Response(status_code=status_code, request=request, headers={"x-request-id": "mst-1"})
    return MistralError(message, raw_response=response)


def _make_worker(mocker: MockerFixture) -> MistralExtractWorker:
    worker = object.__new__(MistralExtractWorker)
    worker.extras_factory = None
    mock_model = mocker.MagicMock()
    mock_model.desc = "test-mistral-ocr"
    mock_model.model_id = "mistral-ocr"
    mock_model.name = "mistral-ocr"
    worker.inference_model = mock_model

    mock_client = mocker.MagicMock()
    mock_client.ocr.process_async = mocker.AsyncMock()
    worker.mistral_client = mock_client
    return worker


def _make_job_params(mocker: MockerFixture, *, max_nb_images: int | None = None, image_min_size: int | None = None) -> Any:
    extract_job_params = mocker.MagicMock()
    extract_job_params.should_caption_images = False
    extract_job_params.max_nb_images = max_nb_images
    extract_job_params.image_min_size = image_min_size
    return extract_job_params


@pytest.mark.asyncio(loop_scope="class")
class TestMistralExtractWorkerSemantic:
    """Each MistralError branch carries semantic UserActionKind + provider_metadata."""

    @pytest.mark.parametrize(
        ("status_code", "error_message", "expected_category", "expected_kind"),
        [
            (402, "Payment required: insufficient credits", InferenceErrorCategory.CAPACITY, UserActionKind.CHECK_BILLING),
            # Every 429 is a rate limit, whatever its words say
            (429, "Too many requests, quota exceeded", InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            (429, "Rate limit exceeded", InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            (401, "Invalid API key", InferenceErrorCategory.CONFIGURATION, UserActionKind.CHECK_CREDENTIALS),
            (403, "Forbidden", InferenceErrorCategory.CONFIGURATION, UserActionKind.CHECK_CREDENTIALS),
            # NOTE: a 404 is not in this parametrized set — the Extract worker specializes
            # it to ExtractModelNotFoundError, covered by its own dedicated test.
            (400, "Request blocked by content_policy", InferenceErrorCategory.CONTENT, UserActionKind.CHANGE_INPUT),
            (400, "Invalid request", InferenceErrorCategory.UNKNOWN, UserActionKind.CONTACT_SUPPORT),
            (500, "Server error", InferenceErrorCategory.TRANSIENT, UserActionKind.WAIT_AND_RETRY),
            # Unrecognized 4xx (e.g. 418) classifies as non-retryable CONFIGURATION via the unified ladder.
            (418, "I'm a teapot", InferenceErrorCategory.CONFIGURATION, UserActionKind.CHANGE_INPUT),
        ],
    )
    async def test_mistral_error_carries_semantic_user_action(
        self,
        mocker: MockerFixture,
        status_code: int,
        error_message: str,
        expected_category: InferenceErrorCategory,
        expected_kind: UserActionKind,
    ) -> None:
        worker = _make_worker(mocker)
        sdk_exc = _make_mistral_error(status_code, error_message)
        cast_client: Any = worker.mistral_client
        cast_client.ocr.process_async.side_effect = sdk_exc

        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_image_url_chunk_from_uri",
            return_value={"type": "image_url", "image_url": "https://example.com/test.png"},
        )

        with pytest.raises(ExtractJobFailureError) as exc_info:
            await worker._extract_page_from_image(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                image_uri="https://example.com/test.png",
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_kind
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "mistral"
        assert exc_info.value.provider_metadata.sdk_exception_type == "MistralError"
        assert exc_info.value.provider_metadata.status_code == status_code
        assert exc_info.value.__cause__ is sdk_exc

    @pytest.mark.parametrize(
        ("exc_class", "expected_sdk_type"),
        [
            (httpx2.ConnectError, "ConnectError"),
            (httpx2.ConnectTimeout, "ConnectTimeout"),
            (httpx2.ReadError, "TransportError"),
            (httpx2.RemoteProtocolError, "TransportError"),
        ],
    )
    async def test_httpx_transport_error_image_path_is_wrapped_as_transient(
        self,
        mocker: MockerFixture,
        exc_class: type[httpx2.TransportError],
        expected_sdk_type: str,
    ) -> None:
        """A direct httpx2.TransportError on the image OCR path must surface as TRANSIENT
        ExtractJobFailureError, matching the Mistral LLM worker's transport-error handling.
        """
        worker = _make_worker(mocker)
        request = httpx2.Request("POST", "https://api.mistral.ai/v1/ocr")
        sdk_exc = exc_class("transport failure", request=request)
        cast_client: Any = worker.mistral_client
        cast_client.ocr.process_async.side_effect = sdk_exc

        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_image_url_chunk_from_uri",
            return_value={"type": "image_url", "image_url": "https://example.com/test.png"},
        )

        with pytest.raises(ExtractJobFailureError) as exc_info:
            await worker._extract_page_from_image(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                image_uri="https://example.com/test.png",
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        assert exc_info.value.error_category is InferenceErrorCategory.TRANSIENT
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.WAIT_AND_RETRY
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "mistral"
        assert exc_info.value.provider_metadata.status_code is None
        assert exc_info.value.provider_metadata.sdk_exception_type == expected_sdk_type
        assert exc_info.value.__cause__ is sdk_exc

    async def test_httpx_transport_error_document_path_is_wrapped_as_transient(
        self,
        mocker: MockerFixture,
    ) -> None:
        """The document OCR path must also catch httpx2.TransportError. Without this, a
        statusless transport failure escapes raw and bypasses the Extract/Classify/Render
        pipeline.
        """
        worker = _make_worker(mocker)
        request = httpx2.Request("POST", "https://api.mistral.ai/v1/ocr")
        sdk_exc = httpx2.ReadError("connection reset", request=request)
        cast_client: Any = worker.mistral_client
        cast_client.ocr.process_async.side_effect = sdk_exc

        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_document_url_chunk_from_uri",
            return_value={"type": "document_url", "document_url": "https://example.com/doc.pdf"},
        )

        extract_job_params = mocker.MagicMock()
        extract_job_params.should_caption_images = False
        extract_job_params.max_nb_images = None
        extract_job_params.image_min_size = None

        with pytest.raises(ExtractJobFailureError) as exc_info:
            await worker._extract_pages_from_document(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                document_uri="https://example.com/doc.pdf",
                extract_job_params=extract_job_params,
                http_headers=None,
            )

        assert exc_info.value.error_category is InferenceErrorCategory.TRANSIENT
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.WAIT_AND_RETRY
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "mistral"
        assert exc_info.value.provider_metadata.status_code is None
        assert exc_info.value.provider_metadata.sdk_exception_type == "TransportError"
        assert exc_info.value.__cause__ is sdk_exc

    @pytest.mark.parametrize(
        ("sdk_exc", "expected_category", "expected_kind"),
        [
            pytest.param(
                _make_mistral_error(401, "Invalid API key"),
                InferenceErrorCategory.CONFIGURATION,
                UserActionKind.CHECK_CREDENTIALS,
                id="unauthorized",
            ),
            pytest.param(
                _make_mistral_error(429, "Rate limit exceeded"),
                InferenceErrorCategory.TRANSIENT,
                UserActionKind.WAIT_AND_RETRY,
                id="rate_limited",
            ),
            pytest.param(
                httpx2.ConnectTimeout("connect timed out", request=httpx2.Request("POST", "https://api.mistral.ai/v1/files")),
                InferenceErrorCategory.TRANSIENT,
                UserActionKind.WAIT_AND_RETRY,
                id="transport_error",
            ),
        ],
    )
    async def test_a_failed_upload_of_a_local_document_is_classified(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        sdk_exc: MistralError | httpx2.TransportError,
        expected_category: InferenceErrorCategory,
        expected_kind: UserActionKind,
    ) -> None:
        """A local document is uploaded before OCR: a failed upload is classified as a failed OCR request is, and OCR is never asked."""
        local_file = tmp_path / "scan.pdf"
        local_file.write_bytes(b"%PDF-1.7 bytes")
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        worker = _make_worker(mocker)
        cast_client: Any = worker.mistral_client
        cast_client.files.upload_async = mocker.AsyncMock(side_effect=sdk_exc)

        with pytest.raises(ExtractJobFailureError) as exc_info:
            await worker._extract_pages_from_document(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                document_uri=str(local_file),
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        assert exc_info.value.error_category is expected_category
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is expected_kind
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "mistral"
        assert exc_info.value.__cause__ is sdk_exc
        cast_client.ocr.process_async.assert_not_called()

    async def test_a_failed_signed_url_after_a_successful_upload_is_classified(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The signed URL follows the upload: its failure is classified as the upload's is, and OCR is never asked."""
        local_file = tmp_path / "scan.pdf"
        local_file.write_bytes(b"%PDF-1.7 bytes")
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        worker = _make_worker(mocker)
        cast_client: Any = worker.mistral_client
        cast_client.files.upload_async = mocker.AsyncMock(return_value=mocker.MagicMock(id="file-1"))
        sdk_exc = _make_mistral_error(401, "Invalid API key")
        cast_client.files.get_signed_url_async = mocker.AsyncMock(side_effect=sdk_exc)

        with pytest.raises(ExtractJobFailureError) as exc_info:
            await worker._extract_pages_from_document(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                document_uri=str(local_file),
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        assert exc_info.value.error_category is InferenceErrorCategory.CONFIGURATION
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.CHECK_CREDENTIALS
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.status_code == 401
        assert exc_info.value.__cause__ is sdk_exc
        cast_client.files.upload_async.assert_awaited_once()
        cast_client.ocr.process_async.assert_not_called()

    @pytest.mark.parametrize("failing_call", ["upload_async", "get_signed_url_async"])
    async def test_a_404_on_the_file_route_is_a_configuration_failure_not_a_missing_model(
        self, mocker: MockerFixture, tmp_path: Path, failing_call: str
    ) -> None:
        """The upload and the signed URL name no model: a 404 there is a server without the file route, never ExtractModelNotFoundError."""
        local_file = tmp_path / "scan.pdf"
        local_file.write_bytes(b"%PDF-1.7 bytes")
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        worker = _make_worker(mocker)
        cast_client: Any = worker.mistral_client
        cast_client.files.upload_async = mocker.AsyncMock(return_value=mocker.MagicMock(id="file-1"))
        cast_client.files.get_signed_url_async = mocker.AsyncMock(return_value=mocker.MagicMock(url="https://signed.example.com/doc.pdf"))
        sdk_exc = _make_mistral_error(404, "Not Found")
        setattr(cast_client.files, failing_call, mocker.AsyncMock(side_effect=sdk_exc))

        with pytest.raises(ExtractJobFailureError) as exc_info:
            await worker._extract_pages_from_document(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                document_uri=str(local_file),
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        failure = exc_info.value
        assert not isinstance(failure, ExtractModelNotFoundError)
        assert failure.error_category is InferenceErrorCategory.CONFIGURATION
        assert failure.resolve_error_code() is CoreCode.RUNTIME_MISCONFIGURED
        assert failure.user_action is not None
        assert failure.user_action.kind is not UserActionKind.CHANGE_MODEL
        assert "/v1/files" in failure.user_action.detail
        assert failure.provider_metadata is not None
        assert failure.provider_metadata.status_code == 404
        assert failure.__cause__ is sdk_exc
        cast_client.ocr.process_async.assert_not_called()

    async def test_mistral_404_raises_extract_model_not_found_error(self, mocker: MockerFixture) -> None:
        """A 404 MistralError specializes to ExtractModelNotFoundError on the Extract path."""
        worker = _make_worker(mocker)
        sdk_exc = _make_mistral_error(404, "Model not found")
        cast_client: Any = worker.mistral_client
        cast_client.ocr.process_async.side_effect = sdk_exc

        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_image_url_chunk_from_uri",
            return_value={"type": "image_url", "image_url": "https://example.com/test.png"},
        )

        with pytest.raises(ExtractModelNotFoundError) as exc_info:
            await worker._extract_page_from_image(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                image_uri="https://example.com/test.png",
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        assert exc_info.value.error_category is InferenceErrorCategory.CONFIGURATION
        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.CHANGE_MODEL
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.provider == "mistral"
        assert exc_info.value.provider_metadata.status_code == 404
        assert exc_info.value.__cause__ is sdk_exc

    async def test_a_404_on_the_ocr_call_of_a_document_stays_a_missing_model(self, mocker: MockerFixture) -> None:
        """Only the file routes read a 404 as a missing route: the OCR request names the model, so its 404 is that model's."""
        worker = _make_worker(mocker)
        sdk_exc = _make_mistral_error(404, "Model not found")
        cast_client: Any = worker.mistral_client
        cast_client.ocr.process_async.side_effect = sdk_exc
        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_document_url_chunk_from_uri",
            return_value={"type": "document_url", "document_url": "https://example.com/doc.pdf"},
        )

        with pytest.raises(ExtractModelNotFoundError) as exc_info:
            await worker._extract_pages_from_document(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                document_uri="https://example.com/doc.pdf",
                extract_job_params=_make_job_params(mocker),
                http_headers=None,
            )

        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.kind is UserActionKind.CHANGE_MODEL
        assert exc_info.value.__cause__ is sdk_exc

    async def test_image_path_asks_for_the_figures_it_finds(self, mocker: MockerFixture) -> None:
        """OCR finds figures inside an image too, and returns them without pixels unless asked, which the response conversion refuses."""
        worker = _make_worker(mocker)
        cast_client: Any = worker.mistral_client
        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_extract_output_from_mistral_response",
            return_value=mocker.sentinel.extract_output,
        )

        extract_output = await worker._extract_page_from_image(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            image_uri="https://example.com/test.png",
            extract_job_params=_make_job_params(mocker, max_nb_images=3, image_min_size=64),
            http_headers=None,
        )

        assert extract_output is mocker.sentinel.extract_output
        request_kwargs = cast_client.ocr.process_async.call_args.kwargs
        assert request_kwargs["include_image_base64"] is True
        assert request_kwargs["image_limit"] == 3
        assert request_kwargs["image_min_size"] == 64

    @pytest.mark.parametrize(
        ("image_uri", "document_uri"),
        [
            ("https://example.com/test.png", None),
            (None, "https://example.com/doc.pdf"),
        ],
    )
    async def test_a_caption_request_is_refused_before_either_path_starts(
        self, mocker: MockerFixture, image_uri: str | None, document_uri: str | None
    ) -> None:
        """Mistral OCR writes no captions, so asking for them fails on an image as on a document, before anything is uploaded."""
        worker = _make_worker(mocker)
        make_image_chunk = mocker.patch("pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_image_url_chunk_from_uri")
        make_document_chunk = mocker.patch("pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_document_url_chunk_from_uri")
        extract_job = mocker.MagicMock()
        extract_job.extract_input.image_uri = image_uri
        extract_job.extract_input.document_uri = document_uri
        extract_job.job_params = _make_job_params(mocker)
        extract_job.job_params.should_caption_images = True

        with pytest.raises(ExtractCapabilityError, match="Captioning is not implemented for Mistral OCR"):
            await worker._extract_pages(extract_job=extract_job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        make_image_chunk.assert_not_called()
        make_document_chunk.assert_not_called()
        cast_client: Any = worker.mistral_client
        cast_client.ocr.process_async.assert_not_called()

    async def test_a_document_reaches_mistral_labelled_with_the_type_run_setup_identified(self, mocker: MockerFixture) -> None:
        """The document path hands the factory the input's identified type, which labels a document sent inline."""
        worker = _make_worker(mocker)
        mocker.patch("pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_request_headers", return_value=None)
        make_document_chunk = mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_mistral_document_url_chunk_from_uri",
            return_value={"type": "document_url", "document_url": "data:application/vnd.ms-excel;base64,UEsD"},
        )
        mocker.patch(
            "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_extract_output_from_mistral_response",
            return_value=mocker.sentinel.extract_output,
        )
        docx_mime_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        extract_job = mocker.MagicMock()
        extract_job.extract_input.image_uri = None
        extract_job.extract_input.document_uri = "pipelex-storage://bucket/report.docx"
        extract_job.extract_input.mime_type = docx_mime_type
        extract_job.job_params = _make_job_params(mocker)
        extract_job.job_params.should_caption_images = False

        extract_output = await worker._extract_pages(extract_job=extract_job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert extract_output is mocker.sentinel.extract_output
        assert make_document_chunk.call_args.kwargs["mime_type"] == docx_mime_type
