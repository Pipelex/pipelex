import asyncio
import contextlib
import socket
import threading
from collections.abc import AsyncIterator

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.tools.misc import file_fetch_utils as file_fetch_utils_module
from pipelex.tools.misc.exceptions import RemoteFileFetchError
from pipelex.tools.misc.file_fetch_utils import fetch_file_from_url_httpx, fetch_file_head_from_url_httpx

FILE_URL = "https://files.example.com/report.pdf"
SHORT_DEADLINE_SECONDS = 0.1
# Ends a test whose fetch would never end; no passing test comes near it.
HANG_GUARD_SECONDS = 10.0


class _SteadyStream(httpx.AsyncByteStream):
    """A body arriving one chunk at a time, never waiting long, endless when ``chunk_count`` is ``None``."""

    def __init__(self, *, chunk: bytes, chunk_count: int | None):
        self.chunk = chunk
        self.chunk_count = chunk_count
        self.is_closed = False

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        chunks_served = 0
        while self.chunk_count is None or chunks_served < self.chunk_count:
            await asyncio.sleep(0.001)
            chunks_served += 1
            yield self.chunk

    @override
    async def aclose(self) -> None:
        self.is_closed = True


@pytest.mark.asyncio(loop_scope="class")
@pytest.mark.builds_problems_without_required_params(reason="the URL fetch knows not the input the URL came from")
class TestFileFetchDeadline:
    async def test_a_body_that_never_ends_is_cut_off_at_the_deadline(self, mocker: MockerFixture) -> None:
        """A server that keeps sending, each wait within the request's own timeout, is stopped once the whole fetch took too long."""
        mocker.patch.object(file_fetch_utils_module, "fetch_timeout_seconds", return_value=SHORT_DEADLINE_SECONDS)
        body = _SteadyStream(chunk=b"x", chunk_count=None)
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=body))

        async with asyncio.timeout(HANG_GUARD_SECONDS):
            with pytest.raises(RemoteFileFetchError) as exc_info:
                await fetch_file_from_url_httpx(FILE_URL, transport=transport)

        assert body.is_closed
        # The server was answering, so the file is unreadable rather than its URL unreachable, which would invite a retry.
        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_FILE_UNREADABLE
        assert exc_info.value.reason == "the download did not finish within 0.1 seconds"
        assert "files.example.com" not in str(exc_info.value)

    async def test_the_deadline_closes_the_connection(self, mocker: MockerFixture) -> None:
        """Over a real socket, the server sees its connection closed once the deadline passed."""
        mocker.patch.object(file_fetch_utils_module, "fetch_timeout_seconds", return_value=SHORT_DEADLINE_SECONDS)
        connection_ended = asyncio.Event()

        async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:  # kw-only: ignore
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/pdf\r\n\r\nx")
            # Nothing more is asked of the server, so this returns only when the client closes the connection.
            with contextlib.suppress(ConnectionError):
                await reader.read()
            connection_ended.set()
            writer.close()

        server = await asyncio.start_server(_serve, "127.0.0.1", 0)
        async with server, asyncio.timeout(HANG_GUARD_SECONDS):
            port = server.sockets[0].getsockname()[1]
            with pytest.raises(RemoteFileFetchError):
                await fetch_file_from_url_httpx(f"http://127.0.0.1:{port}/report.pdf", transport=httpx.AsyncHTTPTransport())
            await connection_ended.wait()

    async def test_the_deadline_covers_the_redirects_together(self, mocker: MockerFixture) -> None:
        """Redirects each answered in time are held to one deadline between them, not to one each."""
        mocker.patch.object(file_fetch_utils_module, "fetch_timeout_seconds", return_value=SHORT_DEADLINE_SECONDS)

        async def _redirect_again(_request: httpx.Request) -> httpx.Response:
            # Each hop is far within the deadline, and all the redirects the client follows are past it together.
            await asyncio.sleep(SHORT_DEADLINE_SECONDS / 10)
            return httpx.Response(302, headers={"location": FILE_URL})

        with pytest.raises(RemoteFileFetchError) as exc_info:
            await fetch_file_from_url_httpx(FILE_URL, transport=httpx.MockTransport(_redirect_again))

        assert exc_info.value.reason == "the download did not finish within 0.1 seconds"

    async def test_the_deadline_covers_the_name_resolution(self, mocker: MockerFixture) -> None:
        """A name slow to resolve spends the fetch's one deadline, though the connect timeout would allow it longer."""
        mocker.patch.object(file_fetch_utils_module, "fetch_timeout_seconds", return_value=SHORT_DEADLINE_SECONDS)
        release = threading.Event()

        def _slow(*_args: object, **_kwargs: object) -> list[object]:
            release.wait(timeout=HANG_GUARD_SECONDS)
            msg = "released"
            raise socket.gaierror(msg)

        mocker.patch("socket.getaddrinfo", side_effect=_slow)
        try:
            with pytest.raises(RemoteFileFetchError) as exc_info:
                await fetch_file_from_url_httpx(FILE_URL)
        finally:
            release.set()

        assert exc_info.value.reason == "the download did not finish within 0.1 seconds"

    async def test_reading_a_head_is_held_to_the_deadline_too(self, mocker: MockerFixture) -> None:
        mocker.patch.object(file_fetch_utils_module, "fetch_timeout_seconds", return_value=SHORT_DEADLINE_SECONDS)
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=_SteadyStream(chunk=b"", chunk_count=None)))

        async with asyncio.timeout(HANG_GUARD_SECONDS):
            with pytest.raises(RemoteFileFetchError):
                await fetch_file_head_from_url_httpx(url=FILE_URL, transport=transport)

    async def test_a_large_file_arriving_in_pieces_is_returned_whole(self) -> None:
        """Under the shipped deadline, a file of tens of megabytes sent piece by piece is read to its end."""
        chunk = b"x" * 500_000
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=_SteadyStream(chunk=chunk, chunk_count=120)))

        raw_bytes = await fetch_file_from_url_httpx(FILE_URL, transport=transport)

        assert len(raw_bytes) == 60_000_000
