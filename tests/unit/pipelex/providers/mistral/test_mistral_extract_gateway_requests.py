from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.plugins.backend_extras_factory import BackendExtrasFactory
from pipelex.providers.mistral.mistral_extract_worker import MistralExtractWorker
from pipelex.tools.uri.prepared_file import PreparedFileLocalPath

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec

_METADATA_HEADER = "x-test-metadata"


class _RecordingExtrasFactory(BackendExtrasFactory):
    """Answers each request with a header naming its output, and remembers what it was asked."""

    def __init__(self):
        super().__init__()
        self.asked: list[tuple[InferenceJobAbstract, str]] = []

    @override
    def make_extras(
        self, inference_model: InferenceModelSpec, *, inference_job: InferenceJobAbstract, output_desc: str
    ) -> tuple[dict[str, str], dict[str, Any]]:
        del inference_model
        self.asked.append((inference_job, output_desc))
        return {_METADATA_HEADER: f"job-{output_desc}"}, {}


def _extract_worker(mocker: MockerFixture, *, extras_factory: BackendExtrasFactory | None) -> tuple[MistralExtractWorker, Any]:
    worker = object.__new__(MistralExtractWorker)
    worker.extras_factory = extras_factory
    model = mocker.MagicMock()
    model.desc = "mistral-ocr-test"
    model.model_id = "mistral-ocr-test"
    model.name = "mistral-ocr-test"
    worker.inference_model = model
    client = mocker.MagicMock(name="mistral_client")
    client.ocr.process_async = mocker.AsyncMock(return_value=mocker.sentinel.ocr_response)
    uploaded_file = mocker.MagicMock()
    uploaded_file.id = "file-1"
    client.files.upload_async = mocker.AsyncMock(return_value=uploaded_file)
    signed_url = mocker.MagicMock()
    signed_url.url = "https://signed.example.com/doc.pdf"
    client.files.get_signed_url_async = mocker.AsyncMock(return_value=signed_url)
    worker.mistral_client = client
    mocker.patch(
        "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_extract_output_from_mistral_response",
        return_value=mocker.sentinel.extract_output,
    )
    return worker, client


def _extract_job(mocker: MockerFixture, *, document_uri: str) -> Any:
    job = mocker.MagicMock()
    job.job_params.should_caption_images = False
    job.job_params.max_nb_images = None
    job.job_params.image_min_size = None
    job.extract_input.image_uri = None
    job.extract_input.document_uri = document_uri
    return job


@pytest.mark.asyncio(loop_scope="class")
class TestMistralExtractGatewayRequests:
    async def test_every_call_of_a_local_document_extract_carries_the_factory_headers(self, mocker: MockerFixture, tmp_path: Path) -> None:
        local_file = tmp_path / "scan.pdf"
        local_file.write_bytes(b"%PDF-1.7 bytes")
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        extras_factory = _RecordingExtrasFactory()
        worker, client = _extract_worker(mocker, extras_factory=extras_factory)
        extract_job = _extract_job(mocker, document_uri=str(local_file))

        extract_output = await worker._extract_pages(extract_job=extract_job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert extract_output is mocker.sentinel.extract_output
        expected_headers = {_METADATA_HEADER: f"job-{InferenceOutputType.PAGES}"}
        assert client.files.upload_async.await_args.kwargs["http_headers"] == expected_headers
        assert client.files.get_signed_url_async.await_args.kwargs["http_headers"] == expected_headers
        assert client.ocr.process_async.await_args.kwargs["http_headers"] == expected_headers
        assert extras_factory.asked == [(extract_job, InferenceOutputType.PAGES)]

    async def test_without_a_factory_the_ocr_call_sends_no_headers(self, mocker: MockerFixture) -> None:
        worker, client = _extract_worker(mocker, extras_factory=None)

        await worker._extract_pages(extract_job=_extract_job(mocker, document_uri="https://example.com/doc.pdf"))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert client.ocr.process_async.await_args.kwargs["http_headers"] is None
        client.files.upload_async.assert_not_awaited()
