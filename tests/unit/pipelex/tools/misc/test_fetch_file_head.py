import gzip
from pathlib import Path

import httpx
import pytest
from pytest_mock import MockerFixture

from pipelex.tools.misc.file_fetch_utils import fetch_file_head_from_url_httpx
from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES
from tests.unit.pipelex.tools.misc.served_response import served_response

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
URL = "https://example.com/letter"


def _served(*, content: bytes, headers: dict[str, str]) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: served_response(content=content, headers=headers))


@pytest.mark.asyncio(loop_scope="class")
class TestFetchFileHead:
    async def test_the_head_comes_back_with_the_bare_type_the_response_declares(self):
        head, media_type = await fetch_file_head_from_url_httpx(
            url=URL, transport=_served(content=PDF_BYTES, headers={"Content-Type": "application/pdf; charset=binary"})
        )
        assert head == PDF_BYTES[:FILE_HEAD_NB_BYTES]
        assert media_type == "application/pdf"

    async def test_a_file_past_the_fetch_cap_is_read_for_its_head(self, mocker: MockerFixture):
        """Only the head is read, so a body the cap would refuse whole, declared or streamed, still answers its head."""
        mocker.patch("pipelex.tools.misc.file_fetch_utils.fetch_max_bytes", return_value=FILE_HEAD_NB_BYTES + 1)
        body = PDF_BYTES[:FILE_HEAD_NB_BYTES] + b"x" * (10 * FILE_HEAD_NB_BYTES)
        head, _media_type = await fetch_file_head_from_url_httpx(
            url=URL, transport=_served(content=body, headers={"Content-Type": "application/pdf"})
        )
        assert head == PDF_BYTES[:FILE_HEAD_NB_BYTES]

    async def test_a_compressed_body_is_decoded_before_its_head_is_taken(self):
        head, _media_type = await fetch_file_head_from_url_httpx(
            url=URL, transport=_served(content=gzip.compress(PDF_BYTES), headers={"Content-Encoding": "gzip"})
        )
        assert head == PDF_BYTES[:FILE_HEAD_NB_BYTES]

    async def test_a_file_shorter_than_a_head_comes_back_whole(self):
        head, media_type = await fetch_file_head_from_url_httpx(url=URL, transport=_served(content=b"%PDF-1.7", headers={}))
        assert head == b"%PDF-1.7"
        assert media_type is None
