"""A prepared Office document carries its Office type even when its bytes show only a zip.

The byte sniffer recognises a Word, PowerPoint or Excel file only when its identifying entry comes early in the zip, so a
valid file repacked by a generic zip tool sniffs as a bare zip. The format check reads the type the document is known to
have, which a declared type or the file's name refines, so preparation must send that type too, or a model that reads
the format gets the file as `application/zip`.
"""

import base64
import io
import zipfile
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.document import prompt_document_utils
from pipelex.cogt.document.prompt_document import PromptDocumentBase64, PromptDocumentBinary, PromptDocumentUri
from pipelex.cogt.document.prompt_document_utils import prepare_prompt_document, prepare_prompt_document_as_base64
from pipelex.tools.misc.filetype_utils import detect_file_type_from_bytes
from pipelex.tools.storage.storage_provider_abstract import CappedStoredData, StoredData
from pipelex.tools.uri.prepared_file import PreparedFile, PreparedFileBase64
from tests.cases.documents import DocumentTestCases

_DOCX_MIME_TYPE = DocumentTestCases.DOCX_MIME_TYPE
_ZIP_MIME_TYPE = "application/zip"


def _late_entry_docx_bytes() -> bytes:
    """The committed Word fixture with its entries rezipped in alphabetical order, the order `zip -r` writes."""
    source = io.BytesIO(Path(DocumentTestCases.DOCX_FILE_PATH_1).read_bytes())
    target = io.BytesIO()
    with zipfile.ZipFile(source) as source_zip, zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as target_zip:
        # Entries the sniffer reads as not identifying the format go first, ahead of the `word/` ones.
        for index in range(6):
            target_zip.writestr(f"customXml/item{index}.xml", "<root/>")
        for name in sorted(source_zip.namelist()):
            target_zip.writestr(name, source_zip.read(name))
    return target.getvalue()


def _as_base64(prepared: PreparedFile) -> PreparedFileBase64:
    assert isinstance(prepared, PreparedFileBase64)
    return prepared


class TestPromptDocumentOfficeMimeType:
    def test_the_fixture_sniffs_as_a_bare_zip(self):
        assert detect_file_type_from_bytes(_late_entry_docx_bytes()).mime == _ZIP_MIME_TYPE

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_binary_document_declared_docx_is_prepared_as_docx(self):
        document = PromptDocumentBinary(raw_bytes=_late_entry_docx_bytes(), mime_type=_DOCX_MIME_TYPE)
        for prepared in (
            _as_base64(await prepare_prompt_document(document, is_http_url_enabled=False)),
            _as_base64(await prepare_prompt_document_as_base64(document)),
        ):
            assert prepared.mime_type == _DOCX_MIME_TYPE
            assert prepared.file_type.extension == "docx"

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_base64_document_declared_docx_is_prepared_as_docx(self):
        document = PromptDocumentBase64(base64_data=base64.b64encode(_late_entry_docx_bytes()).decode("ascii"), mime_type=_DOCX_MIME_TYPE)
        for prepared in (
            _as_base64(await prepare_prompt_document(document, is_http_url_enabled=False)),
            _as_base64(await prepare_prompt_document_as_base64(document)),
        ):
            assert prepared.mime_type == _DOCX_MIME_TYPE

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_local_path_named_docx_is_prepared_as_docx(self, tmp_path: Path):
        document_path = tmp_path / "repacked-cv.docx"
        document_path.write_bytes(_late_entry_docx_bytes())
        document = PromptDocumentUri(uri=str(document_path))
        for prepared in (
            _as_base64(await prepare_prompt_document(document, is_http_url_enabled=False)),
            _as_base64(await prepare_prompt_document_as_base64(document)),
        ):
            assert prepared.mime_type == _DOCX_MIME_TYPE

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_local_path_stamped_docx_by_run_setup_is_prepared_as_docx(self, tmp_path: Path):
        document_path = tmp_path / "upload.bin"
        document_path.write_bytes(_late_entry_docx_bytes())
        document = PromptDocumentUri(uri=str(document_path), mime_type=_DOCX_MIME_TYPE)
        prepared = _as_base64(await prepare_prompt_document_as_base64(document))
        assert prepared.mime_type == _DOCX_MIME_TYPE

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_bare_zip_with_nothing_saying_otherwise_stays_a_zip(self, tmp_path: Path):
        document_path = tmp_path / "archive.bin"
        document_path.write_bytes(_late_entry_docx_bytes())
        prepared = _as_base64(await prepare_prompt_document_as_base64(PromptDocumentUri(uri=str(document_path))))
        assert prepared.mime_type == _ZIP_MIME_TYPE

    @pytest.mark.parametrize(
        "storage_uri",
        [
            "pipelex-storage://report.docx",
            "pipelex-storage://scope/inputs/report.docx",
            "pipelex-storage://scope/inputs/report #2.docx",
            "pipelex-storage://scope/inputs/report?v.docx",
        ],
    )
    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_storage_key_named_docx_is_prepared_as_docx(self, mocker: MockerFixture, storage_uri: str):
        docx_bytes = _late_entry_docx_bytes()
        storage = mocker.MagicMock()
        storage.load_with_metadata_capped = mocker.AsyncMock(
            return_value=CappedStoredData(stored=StoredData(data=docx_bytes, mime_type=None), size=len(docx_bytes))
        )
        mocker.patch.object(prompt_document_utils, "get_storage_provider", return_value=storage)
        document = PromptDocumentUri(uri=storage_uri)
        for prepared in (
            _as_base64(await prepare_prompt_document(document, is_http_url_enabled=False)),
            _as_base64(await prepare_prompt_document_as_base64(document)),
        ):
            assert prepared.mime_type == _DOCX_MIME_TYPE
