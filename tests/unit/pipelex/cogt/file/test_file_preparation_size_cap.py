from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.file import file_preparation_utils
from pipelex.cogt.file.file_preparation_utils import prepare_file_from_uri
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.prepared_file import PreparedFileBase64, PreparedFileLocalPath

PDF_BYTES = b"%PDF-1.7 a short report"


@pytest.mark.asyncio(loop_scope="class")
class TestFilePreparationSizeCap:
    """A file read whole to be sent inline is held to `max_fetch_bytes`, wherever it is kept."""

    @staticmethod
    def _uri_of_file(*, mocker: MockerFixture, tmp_path: Path, is_stored: bool, max_bytes: int) -> str:
        mocker.patch.object(file_preparation_utils, "fetch_max_bytes", return_value=max_bytes)
        mocker.patch.object(
            file_preparation_utils, "get_storage_provider", return_value=InMemoryStorageProvider({"scope/assets/report.pdf": PDF_BYTES})
        )
        if is_stored:
            return f"{PIPELEX_STORAGE_SCHEME}scope/assets/report.pdf"
        file_path = tmp_path / "report.pdf"
        file_path.write_bytes(PDF_BYTES)
        return str(file_path)

    @pytest.mark.parametrize("is_stored", [True, False], ids=["stored", "local"])
    async def test_a_file_at_the_cap_is_prepared(self, mocker: MockerFixture, tmp_path: Path, is_stored: bool) -> None:
        uri = self._uri_of_file(mocker=mocker, tmp_path=tmp_path, is_stored=is_stored, max_bytes=len(PDF_BYTES))

        prepared = await prepare_file_from_uri(uri, keep_http_url=True, keep_local_path=False)

        assert isinstance(prepared, PreparedFileBase64)
        assert prepared.file_type.mime == "application/pdf"

    @pytest.mark.parametrize("is_stored", [True, False], ids=["stored", "local"])
    async def test_a_file_past_the_cap_is_refused(self, mocker: MockerFixture, tmp_path: Path, is_stored: bool) -> None:
        uri = self._uri_of_file(mocker=mocker, tmp_path=tmp_path, is_stored=is_stored, max_bytes=len(PDF_BYTES) - 1)

        with pytest.raises(UriContentTooLargeError) as exc_info:
            await prepare_file_from_uri(uri, keep_http_url=True, keep_local_path=False)

        assert (exc_info.value.limit, exc_info.value.size) == (len(PDF_BYTES) - 1, len(PDF_BYTES))

    async def test_a_local_path_kept_as_is_is_not_read(self, mocker: MockerFixture, tmp_path: Path) -> None:
        uri = self._uri_of_file(mocker=mocker, tmp_path=tmp_path, is_stored=False, max_bytes=1)

        prepared = await prepare_file_from_uri(uri, keep_http_url=True, keep_local_path=True)

        assert isinstance(prepared, PreparedFileLocalPath)
