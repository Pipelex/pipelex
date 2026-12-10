"""The read of a file's first bytes, every URL authorized against the run's read scope before any is read."""

import base64
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract, StoredData
from pipelex.tools.uri.exceptions import UriReadRefusedError
from pipelex.tools.uri.file_heads import FileHead, data_url_head, read_file_heads
from pipelex.tools.uri.uri_read_scope import UriReference

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()


@pytest.mark.asyncio(loop_scope="class")
class TestFileHeads:
    @pytest.mark.parametrize(
        "foreign_uri",
        [
            pytest.param("pipelex-storage://org_b/run_9/contract.pdf", id="storage-key-outside-the-scope"),
            pytest.param("/etc/hosts", id="local-path"),
            pytest.param("file:///etc/hosts", id="file-uri"),
        ],
    )
    async def test_a_url_the_scope_refuses_stops_every_read_before_any_io(self, mocker: MockerFixture, foreign_uri: str):
        """The refused URL comes second: the first, which the scope allows, is not read either."""
        storage = mocker.Mock(spec=StorageProviderAbstract)
        storage.load_head_with_metadata = mocker.AsyncMock(return_value=StoredData(data=PDF_BYTES[:64]))
        opened = mocker.patch("pipelex.tools.uri.file_heads.aiofiles.open")
        uri_references = [
            UriReference(uri="pipelex-storage://org_a/run_1/letter.pdf", position="the produced file 'mime_type'"),
            UriReference(uri=foreign_uri, position="the produced file 'contract.mime_type'"),
        ]
        with pytest.raises(UriReadRefusedError) as raised:
            await read_file_heads(uri_references=uri_references, read_scope="org_a", storage_provider=storage)
        assert "contract.mime_type" in str(raised.value)
        storage.load_head_with_metadata.assert_not_called()
        opened.assert_not_called()

    async def test_a_stored_head_comes_back_with_its_recorded_type(self, mocker: MockerFixture):
        storage = mocker.Mock(spec=StorageProviderAbstract)
        storage.load_head_with_metadata = mocker.AsyncMock(return_value=StoredData(data=PDF_BYTES[:64], mime_type="application/pdf; charset=binary"))
        uri_references = [
            UriReference(uri="pipelex-storage://org_a/run_1/letter.pdf", position="the produced file 'mime_type'"),
            UriReference(uri="https://example.com/letter.pdf", position="the produced file 'mime_type'"),
        ]
        heads = await read_file_heads(uri_references=uri_references, read_scope="org_a", storage_provider=storage)
        assert heads == [FileHead.make(head=PDF_BYTES[:64], reported_media_type="application/pdf"), None]
        storage.load_head_with_metadata.assert_awaited_once_with(uri="pipelex-storage://org_a/run_1/letter.pdf", nb_bytes=FILE_HEAD_NB_BYTES)

    async def test_an_unscoped_run_reads_a_local_file_with_no_reported_type(self, tmp_path: Path):
        local_file = tmp_path / "letter.pdf"
        local_file.write_bytes(PDF_BYTES)
        heads = await read_file_heads(
            uri_references=[UriReference(uri=str(local_file), position="the produced file 'mime_type'")], read_scope=None, storage_provider=None
        )
        assert heads == [FileHead.make(head=PDF_BYTES[:FILE_HEAD_NB_BYTES], reported_media_type=None)]

    async def test_a_data_url_head_decodes_only_its_leading_characters(self):
        """The characters past the head are never decoded, so a tail that is not base64 does not matter."""
        encoded = base64.b64encode(PDF_BYTES).decode("ascii")
        assert data_url_head(base64_data=encoded + "!!!!") == PDF_BYTES[:FILE_HEAD_NB_BYTES]
