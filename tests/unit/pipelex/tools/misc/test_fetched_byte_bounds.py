import asyncio
import gzip
from collections.abc import AsyncIterator

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import ProblemView
from pipelex.tools.misc.exceptions import RemoteFilePastHostBoundError, RemoteFileTooLargeError
from pipelex.tools.misc.fetched_byte_bounds import bounding_fetched_bytes, fetched_bytes_bound
from pipelex.tools.misc.file_fetch_utils import (
    fetch_file_and_content_type_from_url_httpx,
    fetch_file_from_url_httpx,
    fetch_file_head_from_url_httpx,
    fetching_for_input,
)
from tests.unit.pipelex.tools.misc.served_response import served_response

FILE_URL = "https://files.example.com/reports/annual-report.pdf?token=signed-link-4471"
OTHER_URL = "https://files.example.com/reports/appendix.pdf"
CHUNK_SIZE = 1000


class _ChunkedBody(httpx.AsyncByteStream):
    """A body served in chunks, which counts the chunks a reader took."""

    def __init__(self, *, chunk_count: int):
        self.chunk_count = chunk_count
        self.chunks_served = 0

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self.chunks_served < self.chunk_count:
            self.chunks_served += 1
            yield b"x" * CHUNK_SIZE


def _transport_streaming(body: httpx.AsyncByteStream, *, headers: dict[str, str] | None = None) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: httpx.Response(200, headers=headers, stream=body))


def _transport_answering(content: bytes, *, headers: dict[str, str] | None = None) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: served_response(content=content, headers=headers))


@pytest.mark.asyncio(loop_scope="class")
class TestFetchedByteBounds:
    """A host bounds the bytes that the download of one URL takes, under the limit the fetch has anyway."""

    async def test_a_body_past_the_bound_stops_the_read(self) -> None:
        body = _ChunkedBody(chunk_count=50)

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 2500}), pytest.raises(RemoteFilePastHostBoundError) as exc_info:
            await fetch_file_from_url_httpx(FILE_URL, transport=_transport_streaming(body))

        assert body.chunks_served == 3
        assert (exc_info.value.limit, exc_info.value.size) == (2500, 3000)

    async def test_a_declared_length_past_the_bound_is_refused_unread(self) -> None:
        body = _ChunkedBody(chunk_count=5)

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 4999}), pytest.raises(RemoteFilePastHostBoundError) as exc_info:
            await fetch_file_from_url_httpx(FILE_URL, transport=_transport_streaming(body, headers={"Content-Length": "5000"}))

        assert body.chunks_served == 0
        assert (exc_info.value.limit, exc_info.value.size) == (4999, 5000)

    async def test_a_body_of_exactly_the_bound_is_read(self) -> None:
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 5000}):
            raw_bytes = await fetch_file_from_url_httpx(FILE_URL, transport=_transport_streaming(_ChunkedBody(chunk_count=5)))

        assert len(raw_bytes) == 5000

    async def test_a_declared_length_past_the_fetch_limit_keeps_its_refusal(self) -> None:
        """The file is too large for the fetch, whatever the host set aside for it."""
        body = _ChunkedBody(chunk_count=5)

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 1000}), pytest.raises(RemoteFileTooLargeError) as exc_info:
            await fetch_file_from_url_httpx(FILE_URL, max_bytes=3000, transport=_transport_streaming(body, headers={"Content-Length": "5000"}))

        assert (exc_info.value.limit, exc_info.value.size) == (3000, 5000)

    @pytest.mark.parametrize("bound", [2500, 10_000])
    async def test_a_bound_never_raises_the_fetch_limit(self, bound: int) -> None:
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: bound}), pytest.raises(RemoteFileTooLargeError) as exc_info:
            await fetch_file_from_url_httpx(FILE_URL, max_bytes=2500, transport=_transport_streaming(_ChunkedBody(chunk_count=5)))

        assert exc_info.value.limit == 2500

    async def test_only_the_named_url_is_bounded_and_only_inside_the_block(self) -> None:
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 1000}):
            inside = await fetch_file_from_url_httpx(OTHER_URL, transport=_transport_streaming(_ChunkedBody(chunk_count=5)))
        after = await fetch_file_from_url_httpx(FILE_URL, transport=_transport_streaming(_ChunkedBody(chunk_count=5)))

        assert (len(inside), len(after)) == (5000, 5000)

    async def test_an_enclosed_block_only_lowers_a_bound(self) -> None:
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 1000}):
            with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 2000, OTHER_URL: 3000}):
                assert (fetched_bytes_bound(url=FILE_URL), fetched_bytes_bound(url=OTHER_URL)) == (1000, 3000)
            with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 500}):
                assert fetched_bytes_bound(url=FILE_URL) == 500
            assert (fetched_bytes_bound(url=FILE_URL), fetched_bytes_bound(url=OTHER_URL)) == (1000, None)

    async def test_a_negative_bound_is_refused_as_the_block_starts(self) -> None:
        with pytest.raises(ValueError, match="cannot be negative"), bounding_fetched_bytes(max_bytes_by_url={FILE_URL: -1}):
            pytest.fail("The block ran under a negative bound.")

    async def test_the_bound_follows_the_redirects_of_the_named_url(self) -> None:
        def _answer(request: httpx.Request) -> httpx.Response:
            if str(request.url) == FILE_URL:
                return httpx.Response(302, headers={"Location": "https://cdn.example.com/annual-report.pdf"})
            return httpx.Response(200, stream=_ChunkedBody(chunk_count=5))

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 2500}), pytest.raises(RemoteFilePastHostBoundError):
            await fetch_file_from_url_httpx(FILE_URL, transport=httpx.MockTransport(_answer))

    async def test_the_bound_of_a_url_holds_the_address_fetched_in_its_place(self) -> None:
        """As for the export of a shared document: the host knows the file by the URL its value carries."""
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 2500}), pytest.raises(RemoteFilePastHostBoundError):
            await fetch_file_and_content_type_from_url_httpx(
                OTHER_URL, checked_as=FILE_URL, transport=_transport_streaming(_ChunkedBody(chunk_count=5))
            )

    async def test_a_compressed_body_counts_once_decoded(self) -> None:
        """Its declared length is far under the bound, and what it decodes to is what the process holds."""
        text = b"a line of the report\n" * 1000
        transport = _transport_answering(gzip.compress(text), headers={"Content-Encoding": "gzip"})

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: len(text)}):
            assert await fetch_file_from_url_httpx(FILE_URL, transport=transport) == text
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: len(text) - 1}), pytest.raises(RemoteFilePastHostBoundError) as exc_info:
            await fetch_file_from_url_httpx(FILE_URL, transport=transport)

        assert exc_info.value.size == len(text)

    async def test_the_read_of_a_file_head_is_bounded(self) -> None:
        text = b"a line of the report\n" * 1000
        transport = _transport_answering(gzip.compress(text), headers={"Content-Encoding": "gzip"})

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 100}), pytest.raises(RemoteFilePastHostBoundError):
            await fetch_file_head_from_url_httpx(url=FILE_URL, transport=transport)

    async def test_a_task_and_a_thread_started_in_the_block_are_bounded(self) -> None:
        loop = asyncio.get_running_loop()

        async def _fetch() -> bytes:
            return await fetch_file_from_url_httpx(FILE_URL, transport=_transport_streaming(_ChunkedBody(chunk_count=5)))

        def _fetch_from_thread() -> bytes:
            # As a document engine reads a file while it prints: from its thread, through the event loop.
            return asyncio.run_coroutine_threadsafe(_fetch(), loop).result(timeout=10)

        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 2500}):
            task = asyncio.create_task(_fetch())
            with pytest.raises(RemoteFilePastHostBoundError):
                await asyncio.to_thread(_fetch_from_thread)
        with pytest.raises(RemoteFilePastHostBoundError):
            await task

    async def test_the_refusal_invites_a_retry_and_never_names_the_url(self) -> None:
        with (
            bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 1500}),
            pytest.raises(RemoteFilePastHostBoundError) as exc_info,
            fetching_for_input(input_name="report"),
        ):
            await fetch_file_from_url_httpx(FILE_URL, transport=_transport_streaming(_ChunkedBody(chunk_count=5)))

        error = exc_info.value
        assert not isinstance(error, RemoteFileTooLargeError)
        assert "1500" in error.message
        assert "signed-link" not in error.message
        problem = error.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_URL_UNREACHABLE
        assert error_code_spec(error.resolve_error_code()).invites_retry
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": "report", "host": "files.example.com"}
