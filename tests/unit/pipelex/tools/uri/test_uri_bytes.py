import base64
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from pytest_mock import MockerFixture

from pipelex.tools.misc.exceptions import RemoteFileTooLargeError
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from pipelex.tools.storage.exceptions import StorageNotConfiguredError
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, CappedStoredData, StorageProviderAbstract, StoredData
from pipelex.tools.uri import uri_bytes
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.uri_bytes import UriBytes, load_bytes_and_mime_type_from_any_uri, load_bytes_from_any_uri
from tests.unit.pipelex.tools.misc.served_response import served_response

CSS_BYTES = b"body { color: navy; }"
STYLESHEET_URL = "https://fonts.example.com/css2?family=Inter"


def _data_url(*, declared_type: str, body: bytes) -> str:
    return f"data:{declared_type};base64,{base64.b64encode(body).decode('ascii')}"


def _serve_from(*, mocker: MockerFixture, response: httpx.Response) -> None:
    """Route the loader's fetch through a transport answering `response`, so the real header handling runs."""
    transport = httpx.MockTransport(lambda _request: response)

    async def _fetch_through_transport(url: str, *, max_bytes: int | None = None) -> tuple[bytes, str | None]:
        return await fetch_file_and_content_type_from_url_httpx(url, max_bytes=max_bytes, transport=transport)

    mocker.patch.object(uri_bytes, "fetch_file_and_content_type_from_url_httpx", _fetch_through_transport)


@pytest.mark.asyncio(loop_scope="class")
class TestLoadBytesAndMimeTypeFromAnyUri:
    """The loader returns a file's bytes with the media type its source gives it, and never guesses one."""

    async def test_an_https_url_returns_the_type_the_response_declares(self, mocker: MockerFixture) -> None:
        """A URL with no extension still says what it serves: the response's `Content-Type`, bare and lowercased."""
        _serve_from(mocker=mocker, response=served_response(content=CSS_BYTES, headers={"Content-Type": "Text/CSS; charset=utf-8"}))

        loaded = await load_bytes_and_mime_type_from_any_uri(STYLESHEET_URL)

        assert loaded == UriBytes(data=CSS_BYTES, mime_type="text/css")

    async def test_an_https_url_whose_response_declares_no_type_returns_none(self, mocker: MockerFixture) -> None:
        _serve_from(mocker=mocker, response=served_response(content=CSS_BYTES))

        loaded = await load_bytes_and_mime_type_from_any_uri(STYLESHEET_URL)

        assert loaded == UriBytes(data=CSS_BYTES, mime_type=None)

    async def test_a_declared_octet_stream_is_returned_as_declared(self, mocker: MockerFixture) -> None:
        """A generic type says nothing, but deciding so is the engine's call: the loader reports it unchanged."""
        _serve_from(mocker=mocker, response=served_response(content=CSS_BYTES, headers={"Content-Type": "application/octet-stream"}))

        loaded = await load_bytes_and_mime_type_from_any_uri(STYLESHEET_URL)

        assert loaded.mime_type == "application/octet-stream"

    @pytest.mark.parametrize(
        ("declared_type", "expected_mime_type"),
        [
            ("text/css", "text/css"),
            ("text/css;charset=utf-8", "text/css"),
            ("Image/SVG+XML", "image/svg+xml"),
            ("", None),
        ],
    )
    async def test_a_data_url_returns_the_type_it_declares(self, declared_type: str, expected_mime_type: str | None) -> None:
        loaded = await load_bytes_and_mime_type_from_any_uri(_data_url(declared_type=declared_type, body=CSS_BYTES))

        assert loaded == UriBytes(data=CSS_BYTES, mime_type=expected_mime_type)

    @pytest.mark.parametrize(
        ("recorded_type", "expected_mime_type"),
        [
            ("text/css", "text/css"),
            ("text/css; charset=UTF-8", "text/css"),
            (None, None),
        ],
    )
    async def test_a_storage_key_returns_the_type_the_provider_recorded(
        self, mocker: MockerFixture, recorded_type: str | None, expected_mime_type: str | None
    ) -> None:
        storage_uri = f"{PIPELEX_STORAGE_SCHEME}scope/assets/theme"
        load_with_metadata = mocker.AsyncMock(return_value=StoredData(data=CSS_BYTES, mime_type=recorded_type))
        storage_provider = mocker.MagicMock(spec=StorageProviderAbstract)
        storage_provider.load_with_metadata = load_with_metadata

        loaded = await load_bytes_and_mime_type_from_any_uri(storage_uri, storage_provider=storage_provider)

        assert loaded == UriBytes(data=CSS_BYTES, mime_type=expected_mime_type)
        load_with_metadata.assert_awaited_once_with(uri=storage_uri)

    async def test_a_storage_key_without_a_provider_is_refused(self) -> None:
        with pytest.raises(StorageNotConfiguredError, match="without a storage provider"):
            await load_bytes_and_mime_type_from_any_uri(f"{PIPELEX_STORAGE_SCHEME}scope/assets/theme.css")

    async def test_a_local_path_returns_no_type(self, tmp_path: Path) -> None:
        """A file system records no type, and the loader does not read one off the file's name."""
        stylesheet_path = tmp_path / "theme.css"
        stylesheet_path.write_bytes(CSS_BYTES)

        loaded = await load_bytes_and_mime_type_from_any_uri(str(stylesheet_path))

        assert loaded == UriBytes(data=CSS_BYTES, mime_type=None)

    async def test_the_bytes_only_loader_returns_the_same_bytes(self, mocker: MockerFixture) -> None:
        _serve_from(mocker=mocker, response=served_response(content=CSS_BYTES, headers={"Content-Type": "text/css"}))

        assert await load_bytes_from_any_uri(STYLESHEET_URL) == CSS_BYTES

    @pytest.mark.parametrize(
        "loader",
        [
            pytest.param(load_bytes_and_mime_type_from_any_uri, id="with-mime-type"),
            pytest.param(load_bytes_from_any_uri, id="bytes-only"),
        ],
    )
    async def test_a_caller_s_cap_reaches_the_url_fetch(self, mocker: MockerFixture, loader: Callable[..., Awaitable[object]]) -> None:
        """A caller with a tighter limit of its own passes it, and the fetch refuses a body past it."""
        _serve_from(mocker=mocker, response=served_response(content=CSS_BYTES, headers={"Content-Type": "text/css"}))

        with pytest.raises(RemoteFileTooLargeError) as exc_info:
            await loader(STYLESHEET_URL, max_bytes=len(CSS_BYTES) - 1)

        assert exc_info.value.limit == len(CSS_BYTES) - 1
        assert exc_info.value.size == len(CSS_BYTES)

    @pytest.mark.parametrize(
        "uri_kind",
        [
            pytest.param("local", id="local"),
            pytest.param("data_url", id="data_url"),
        ],
    )
    async def test_a_caller_s_cap_refuses_a_local_file_or_a_data_url_by_its_size_unread(
        self, mocker: MockerFixture, tmp_path: Path, uri_kind: str
    ) -> None:
        """A local file and a data URL past the cap are sized and refused, their bytes never read."""
        reader = mocker.spy(uri_bytes, "load_binary_async")
        decoder = mocker.spy(uri_bytes.base64, "b64decode")
        uri: str
        match uri_kind:
            case "local":
                stylesheet_path = tmp_path / "theme.css"
                stylesheet_path.write_bytes(CSS_BYTES)
                uri = str(stylesheet_path)
            case _:
                uri = _data_url(declared_type="text/css", body=CSS_BYTES)

        with pytest.raises(UriContentTooLargeError) as exc_info:
            await load_bytes_and_mime_type_from_any_uri(uri, max_bytes=len(CSS_BYTES) - 1, input_name="theme")

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_TOO_LARGE
        assert exc_info.value.problem_params() == {
            "input": "theme",
            "limit": len(CSS_BYTES) - 1,
            "size": len(CSS_BYTES),
            "unit": InputTooLargeUnit.BYTES,
        }
        reader.assert_not_called()
        decoder.assert_not_called()

    async def test_a_local_file_longer_than_the_system_reports_is_read_to_the_cap_only(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A file can grow once it is sized: the read stops one byte past the cap, and the refusal says the file is past it."""
        stylesheet_path = tmp_path / "theme.css"
        stylesheet_path.write_bytes(CSS_BYTES)
        mocker.patch.object(uri_bytes, "_size_without_reading", new_callable=mocker.AsyncMock, return_value=0)
        reader = mocker.spy(uri_bytes, "load_binary_async")

        with pytest.raises(UriContentTooLargeError, match="is more than 5 bytes"):
            await load_bytes_and_mime_type_from_any_uri(str(stylesheet_path), max_bytes=5)

        reader.assert_awaited_once_with(path=stylesheet_path, nb_bytes=6)

    async def test_a_caller_s_cap_reaches_the_storage_provider(self, mocker: MockerFixture) -> None:
        """A stored object is read under the cap by its provider, which refuses one past it as far as it can unread."""
        storage_provider = InMemoryStorageProvider({"scope/assets/theme.css": CSS_BYTES})
        whole_read = mocker.spy(InMemoryStorageProvider, "_load_with_metadata")

        with pytest.raises(UriContentTooLargeError) as exc_info:
            await load_bytes_and_mime_type_from_any_uri(
                f"{PIPELEX_STORAGE_SCHEME}scope/assets/theme.css", storage_provider=storage_provider, max_bytes=len(CSS_BYTES) - 1, input_name="theme"
            )

        assert exc_info.value.problem_params() == {
            "input": "theme",
            "limit": len(CSS_BYTES) - 1,
            "size": len(CSS_BYTES),
            "unit": InputTooLargeUnit.BYTES,
        }
        whole_read.assert_not_called()

    async def test_a_stored_object_whose_read_stopped_at_the_cap_is_refused_as_past_it(self, mocker: MockerFixture) -> None:
        """When the provider only read to one byte past the cap, the refusal says the object is past it, not its size."""
        storage_provider = mocker.MagicMock(spec=StorageProviderAbstract)
        storage_provider.load_with_metadata_capped = mocker.AsyncMock(
            return_value=CappedStoredData(stored=None, size=len(CSS_BYTES), is_size_exact=False)
        )

        with pytest.raises(UriContentTooLargeError, match=f"is more than {len(CSS_BYTES) - 1:,} bytes"):
            await load_bytes_and_mime_type_from_any_uri(
                f"{PIPELEX_STORAGE_SCHEME}scope/assets/theme.css", storage_provider=storage_provider, max_bytes=len(CSS_BYTES) - 1, input_name="theme"
            )

    @pytest.mark.parametrize(
        ("body_length", "padding"),
        [
            pytest.param(18, 0, id="no_padding"),
            pytest.param(20, 1, id="one_pad"),
            pytest.param(19, 2, id="two_pads"),
        ],
    )
    async def test_a_data_url_at_its_exact_size_is_read(self, body_length: int, padding: int) -> None:
        """The cap reads a data URL's decoded length exactly, padding included, so a file at the cap is never refused."""
        body = CSS_BYTES[:body_length]
        data_url = _data_url(declared_type="text/css", body=body)
        assert data_url.count("=") == padding

        loaded = await load_bytes_and_mime_type_from_any_uri(data_url, max_bytes=len(body))

        assert loaded.data == body

    async def test_a_wrapped_data_url_is_sized_by_what_it_decodes_to(self) -> None:
        """Line breaks in wrapped base64 are not data: a file at the cap is read, not refused for its wrapping."""
        body = b"\x00" * 600
        encoded = base64.b64encode(body).decode("ascii")
        wrapped = "\n".join(encoded[index : index + 76] for index in range(0, len(encoded), 76))

        loaded = await load_bytes_and_mime_type_from_any_uri(f"data:application/octet-stream;base64,{wrapped}", max_bytes=len(body))

        assert loaded.data == body

    async def test_a_refused_url_fetch_names_the_input(self, mocker: MockerFixture) -> None:
        _serve_from(mocker=mocker, response=served_response(content=CSS_BYTES, headers={"Content-Type": "text/css"}))

        with pytest.raises(RemoteFileTooLargeError) as exc_info:
            await load_bytes_from_any_uri(STYLESHEET_URL, max_bytes=len(CSS_BYTES) - 1, input_name="theme")

        assert exc_info.value.input_name == "theme"
