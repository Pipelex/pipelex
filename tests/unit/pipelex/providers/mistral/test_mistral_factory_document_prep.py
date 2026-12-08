"""Tests for MistralFactory OCR document preparation: URI-to-chunk conversion and file upload to Mistral."""

from __future__ import annotations

import base64
import io
import zipfile
from typing import TYPE_CHECKING, Any, cast

import pytest

from pipelex.providers.mistral.mistral_factory import MistralFactory
from pipelex.tools.misc.filetype_utils import FileType
from pipelex.tools.uri.prepared_file import PreparedFileBase64, PreparedFileHttpUrl, PreparedFileLocalPath

if TYPE_CHECKING:
    from pathlib import Path

    from mistralai.client import Mistral
    from pytest_mock import MockerFixture

PNG_FILE_TYPE = FileType(extension="png", mime="image/png")
PDF_FILE_TYPE = FileType(extension="pdf", mime="application/pdf")
DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _late_entry_docx_base64() -> str:
    """A Word archive opening with an entry that does not identify it, so sniffing its bytes says only `application/zip`."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("customXml/item1.xml", "<root/>")
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _make_mistral_client(mocker: MockerFixture, *, uploaded_file_id: str = "file-abc", signed_url: str = "https://signed.example.com/doc") -> Any:
    """Create a mock Mistral client with async files endpoints."""
    mock_client = mocker.MagicMock(name="mistral_client")
    uploaded_file = mocker.MagicMock(name="uploaded_file")
    uploaded_file.id = uploaded_file_id
    mock_client.files.upload_async = mocker.AsyncMock(return_value=uploaded_file)
    signed_url_response = mocker.MagicMock(name="signed_url_response")
    signed_url_response.url = signed_url
    mock_client.files.get_signed_url_async = mocker.AsyncMock(return_value=signed_url_response)
    return mock_client


@pytest.mark.asyncio(loop_scope="class")
class TestMistralFactoryDocumentPrep:
    # ---- make_mistral_image_url_chunk_from_uri ----

    @pytest.mark.parametrize(
        ("_topic", "prepared", "expected_url"),
        [
            (
                "http_url_kept_as_is",
                PreparedFileHttpUrl(url="https://example.com/pic.png"),
                "https://example.com/pic.png",
            ),
            (
                "base64_becomes_data_url",
                PreparedFileBase64(base64_data="QUJD", file_type=PNG_FILE_TYPE),
                "data:image/png;base64,QUJD",
            ),
        ],
    )
    async def test_make_mistral_image_url_chunk_from_uri(
        self,
        mocker: MockerFixture,
        _topic: str,
        prepared: Any,
        expected_url: str,
    ) -> None:
        """HTTP URLs are kept as-is and base64 files become data URLs; local paths are not requested from preparation."""
        prepare_mock = mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=prepared,
        )

        chunk = await MistralFactory.make_mistral_image_url_chunk_from_uri(uri="some://uri")

        assert chunk == {"type": "image_url", "image_url": expected_url}
        prepare_mock.assert_awaited_once_with(uri="some://uri", keep_http_url=True, keep_local_path=False)

    async def test_make_mistral_image_url_chunk_local_path_raises(self, mocker: MockerFixture) -> None:
        """An unexpected PreparedFileLocalPath (despite keep_local_path=False) raises a TypeError."""
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path="/fake/dir/pic.png"),
        )

        with pytest.raises(TypeError, match="Unexpected PreparedFileLocalPath"):
            await MistralFactory.make_mistral_image_url_chunk_from_uri(uri="/fake/dir/pic.png")

    # ---- make_mistral_document_url_chunk_from_uri ----

    async def test_make_mistral_document_url_chunk_http_kept(self, mocker: MockerFixture) -> None:
        """An HTTP document URL is kept as-is and the client is never used."""
        prepare_mock = mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileHttpUrl(url="https://example.com/file.pdf"),
        )
        mock_client = _make_mistral_client(mocker)

        chunk = await MistralFactory.make_mistral_document_url_chunk_from_uri(
            mistral_client=cast("Mistral", mock_client),
            uri="https://example.com/file.pdf",
        )

        assert chunk == {"type": "document_url", "document_url": "https://example.com/file.pdf"}
        prepare_mock.assert_awaited_once_with(uri="https://example.com/file.pdf", keep_http_url=True, keep_local_path=True)
        mock_client.files.upload_async.assert_not_awaited()
        mock_client.files.get_signed_url_async.assert_not_awaited()

    async def test_make_mistral_document_url_chunk_local_path_uploads(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A local document is uploaded to Mistral for OCR and the chunk carries the signed URL of the uploaded file."""
        local_file = tmp_path / "scan.pdf"
        file_content = b"%PDF-1.7 fake pdf bytes"
        local_file.write_bytes(file_content)
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        mock_client = _make_mistral_client(mocker, uploaded_file_id="file-xyz", signed_url="https://signed.example.com/scan.pdf")

        chunk = await MistralFactory.make_mistral_document_url_chunk_from_uri(
            mistral_client=cast("Mistral", mock_client),
            uri=str(local_file),
        )

        assert chunk == {"type": "document_url", "document_url": "https://signed.example.com/scan.pdf"}
        mock_client.files.upload_async.assert_awaited_once_with(
            file={"file_name": "scan.pdf", "content": file_content},
            purpose="ocr",
            http_headers=None,
        )
        mock_client.files.get_signed_url_async.assert_awaited_once_with(file_id="file-xyz", http_headers=None)

    async def test_make_mistral_document_url_chunk_base64_prepared_once(self, mocker: MockerFixture) -> None:
        """A document already read as base64 is sent as a data URL of those bytes, prepared once, with no upload."""
        prepare_mock = mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileBase64(base64_data="JVBERi0x", file_type=PDF_FILE_TYPE),
        )
        mock_client = _make_mistral_client(mocker)

        chunk = await MistralFactory.make_mistral_document_url_chunk_from_uri(
            mistral_client=cast("Mistral", mock_client),
            uri="pipelex-storage://bucket/report.pdf",
        )

        assert chunk == {"type": "document_url", "document_url": "data:application/pdf;base64,JVBERi0x"}
        prepare_mock.assert_awaited_once_with(uri="pipelex-storage://bucket/report.pdf", keep_http_url=True, keep_local_path=True)
        mock_client.files.upload_async.assert_not_awaited()

    @pytest.mark.parametrize(
        ("_topic", "uri", "mime_type", "expected_mime_type"),
        [
            ("run_type_labels_a_sniffed_zip", "pipelex-storage://bucket/report.docx", DOCX_MIME_TYPE, DOCX_MIME_TYPE),
            ("unknown_type_keeps_the_sniffed_label", "pipelex-storage://bucket/report.docx", None, "application/zip"),
            ("generic_type_keeps_the_sniffed_label", "pipelex-storage://bucket/report.docx", "application/octet-stream", "application/zip"),
            ("a_data_url_keeps_its_office_label_without_a_run_type", "data:" + DOCX_MIME_TYPE + ";base64,...", None, DOCX_MIME_TYPE),
            ("a_data_url_labelled_zip_stays_a_zip", "data:application/zip;base64,...", None, "application/zip"),
        ],
    )
    async def test_make_mistral_document_url_chunk_base64_labelled_by_run_type(
        self,
        mocker: MockerFixture,
        _topic: str,
        uri: str,
        mime_type: str | None,
        expected_mime_type: str,
    ) -> None:
        """A document sent inline is labelled with the type run setup identified, or by run setup's own rule when none is given.

        The bytes are a Word archive whose identifying entry comes late, which sniffing takes for a bare zip.
        """
        late_entry_docx = _late_entry_docx_base64()
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileBase64(base64_data=late_entry_docx, file_type=FileType(extension="zip", mime="application/zip")),
        )
        mock_client = _make_mistral_client(mocker)

        chunk = await MistralFactory.make_mistral_document_url_chunk_from_uri(
            mistral_client=cast("Mistral", mock_client),
            uri=uri,
            mime_type=mime_type,
        )

        assert chunk == {"type": "document_url", "document_url": f"data:{expected_mime_type};base64,{late_entry_docx}"}

    # ---- upload_file_to_mistral_for_ocr ----

    async def test_upload_file_to_mistral_for_ocr(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The file is read from disk and uploaded with its name, bytes content, and the ocr purpose; the uploaded id is returned."""
        local_file = tmp_path / "report.pdf"
        file_content = b"%PDF-1.7 report bytes"
        local_file.write_bytes(file_content)
        mock_client = _make_mistral_client(mocker, uploaded_file_id="file-123")

        uploaded_file_id = await MistralFactory.upload_file_to_mistral_for_ocr(
            mistral_client=cast("Mistral", mock_client),
            file_path=local_file,
        )

        assert uploaded_file_id == "file-123"
        mock_client.files.upload_async.assert_awaited_once_with(
            file={"file_name": "report.pdf", "content": file_content},
            purpose="ocr",
            http_headers=None,
        )
