import asyncio

import httpx
import pytest
from pytest_mock import MockerFixture

from pipelex.tools.misc import file_fetch_utils
from pipelex.tools.misc.exceptions import RemoteFileTooLargeError
from pipelex.tools.misc.fetched_byte_bounds import bounding_fetched_bytes
from pipelex.tools.misc.file_fetch_utils import (
    fetch_file_and_content_type_from_url_httpx,
    fetch_file_from_url_httpx,
    fetch_file_head_from_url_httpx,
)
from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES
from pipelex.tools.misc.handed_files import HandedFile, handed_file, handing_files
from pipelex.tools.uri.uri_bytes import load_bytes_and_mime_type_from_any_uri
from tests.unit.pipelex.tools.misc.served_response import served_response

FILE_URL = "https://files.example.com/exports/orders.csv?token=signed-link-4471"
OTHER_URL = "https://files.example.com/exports/customers.csv"
# Longer than the first bytes a head read asks for.
HANDED = HandedFile(raw_bytes=b"id,total\n" + b"1,20\n" * FILE_HEAD_NB_BYTES, media_type="text/csv")


def _transport_answering(content: bytes) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: served_response(content=content))


def _transport_never_asked() -> httpx.MockTransport:
    def _refuse(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"no request was expected, and one was sent to {request.url.host}")

    return httpx.MockTransport(_refuse)


@pytest.mark.asyncio(loop_scope="class")
class TestHandedFiles:
    """A host hands a step a file it has already fetched, which the step reads with no request."""

    async def test_a_loader_reads_the_very_file_handed_over(self, mocker: MockerFixture) -> None:
        mocker.patch.object(file_fetch_utils, "SsrfGuardedTransport", return_value=_transport_never_asked())

        with handing_files(files_by_url={FILE_URL: HANDED}):
            first = await load_bytes_and_mime_type_from_any_uri(FILE_URL)
            second = await load_bytes_and_mime_type_from_any_uri(FILE_URL)

        # The same object each time: the bytes are never copied.
        assert first.data is second.data is HANDED.raw_bytes
        assert first.mime_type == "text/csv"

    async def test_the_limit_of_the_fetch_applies(self) -> None:
        size = len(HANDED.raw_bytes)
        with handing_files(files_by_url={FILE_URL: HANDED}):
            assert await fetch_file_from_url_httpx(FILE_URL, max_bytes=size, transport=_transport_never_asked()) == HANDED.raw_bytes
            with pytest.raises(RemoteFileTooLargeError) as exc_info:
                await fetch_file_from_url_httpx(FILE_URL, max_bytes=size - 1, transport=_transport_never_asked())

        assert (exc_info.value.limit, exc_info.value.size) == (size - 1, size)

    async def test_the_file_is_judged_as_a_fetched_one(self, mocker: MockerFixture) -> None:
        judge = mocker.patch.object(file_fetch_utils, "judge_fetched_file")

        with handing_files(files_by_url={FILE_URL: HANDED}):
            await fetch_file_and_content_type_from_url_httpx(FILE_URL, transport=_transport_never_asked())

        judge.assert_called_once_with(url=FILE_URL, head=HANDED.raw_bytes[:FILE_HEAD_NB_BYTES], media_type="text/csv")

    @pytest.mark.parametrize("is_handed", [True, False], ids=["handed-over", "downloaded"])
    async def test_a_head_past_the_limit_of_every_fetch_is_refused(self, mocker: MockerFixture, is_handed: bool) -> None:
        mocker.patch.object(file_fetch_utils, "fetch_max_bytes", return_value=FILE_HEAD_NB_BYTES - 1)

        with handing_files(files_by_url={FILE_URL: HANDED} if is_handed else {}), pytest.raises(RemoteFileTooLargeError) as exc_info:
            await fetch_file_head_from_url_httpx(url=FILE_URL, transport=_transport_answering(HANDED.raw_bytes))

        assert exc_info.value.limit == FILE_HEAD_NB_BYTES - 1

    async def test_a_head_is_cut_from_the_file(self) -> None:
        with handing_files(files_by_url={FILE_URL: HANDED}):
            head, media_type = await fetch_file_head_from_url_httpx(url=FILE_URL, transport=_transport_never_asked())

        assert (head, media_type) == (HANDED.raw_bytes[:FILE_HEAD_NB_BYTES], "text/csv")

    async def test_a_bound_on_the_download_leaves_the_file_alone(self) -> None:
        with bounding_fetched_bytes(max_bytes_by_url={FILE_URL: 10}), handing_files(files_by_url={FILE_URL: HANDED}):
            assert await fetch_file_from_url_httpx(FILE_URL, transport=_transport_never_asked()) == HANDED.raw_bytes

    async def test_any_other_fetch_is_made_as_usual(self) -> None:
        with handing_files(files_by_url={FILE_URL: HANDED}):
            assert await fetch_file_from_url_httpx(OTHER_URL, transport=_transport_answering(b"other")) == b"other"
            # The step fetches an export address for the URL: the file handed over is not that export.
            export, _ = await fetch_file_and_content_type_from_url_httpx(OTHER_URL, transport=_transport_answering(b"export"), checked_as=FILE_URL)
            assert export == b"export"

        assert await fetch_file_from_url_httpx(FILE_URL, transport=_transport_answering(b"after")) == b"after"

    async def test_the_inner_block_hands_its_own_file(self) -> None:
        inner = HandedFile(raw_bytes=b"inner")
        with handing_files(files_by_url={FILE_URL: HANDED, OTHER_URL: HANDED}):
            with handing_files(files_by_url={FILE_URL: inner}):
                assert (handed_file(url=FILE_URL), handed_file(url=OTHER_URL)) == (inner, HANDED)
            assert handed_file(url=FILE_URL) == HANDED

    async def test_tasks_and_threads_started_in_the_block_are_given_it(self) -> None:
        with handing_files(files_by_url={FILE_URL: HANDED}):
            task = asyncio.create_task(fetch_file_from_url_httpx(FILE_URL, transport=_transport_never_asked()))
            in_thread = await asyncio.to_thread(handed_file, url=FILE_URL)

        assert await task == HANDED.raw_bytes
        assert in_thread is HANDED
