from pathlib import Path

import httpx
import pytest

from pipelex.core.concepts.file_format_sites import deciding_media_type
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.tools.misc.fetched_file_checks import checking_fetched_files
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from pipelex.tools.misc.filetype_utils import is_unknown_media_type
from tests.unit.pipelex.tools.misc.served_response import served_response

URL = "https://example.com/signed/report"
PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()


@pytest.mark.asyncio(loop_scope="class")
class TestFetchedFileMediaTypes:
    @pytest.mark.parametrize(
        ("media_type", "is_unknown"),
        [
            pytest.param(None, True, id="none"),
            pytest.param("", True, id="empty"),
            pytest.param("application/octet-stream; charset=binary", True, id="standard-octet-stream"),
            pytest.param("binary/octet-stream", True, id="s3-no-type"),
            pytest.param("Binary/Octet-Stream", True, id="s3-no-type-case-ignored"),
            pytest.param("application/pdf", False, id="pdf"),
        ],
    )
    async def test_a_type_saying_only_bytes_is_unknown(self, media_type: str | None, is_unknown: bool) -> None:
        assert is_unknown_media_type(media_type=media_type) is is_unknown

    async def test_a_pdf_served_as_s3s_no_type_is_judged_on_its_bytes(self) -> None:
        """A presigned address of an object stored with no type answers `binary/octet-stream`, which says nothing."""
        deciding = deciding_media_type(
            content=DocumentContent(url=URL),
            head=PDF_BYTES[:8192],
            read_media_type="binary/octet-stream",
            declared_mime_type=None,
            file_name=None,
        )
        assert deciding == "application/pdf"

    @pytest.mark.parametrize(
        ("content_type", "expected_media_type"),
        [
            pytest.param("image/png, image/png", None, id="repeated-header"),
            pytest.param("image/", None, id="bare-type"),
            pytest.param("Application/PDF; charset=binary", "application/pdf", id="parameters-dropped"),
        ],
    )
    async def test_the_checks_receive_a_malformed_content_type_as_no_type(self, content_type: str, expected_media_type: str | None) -> None:
        """A `Content-Type` that is not one media type reads as none, so the bytes decide rather than the header."""
        received: list[str | None] = []

        def _check(url: str, head: bytes, media_type: str | None) -> None:  # kw-only: ignore (called positionally by the fetch)
            assert url == URL
            assert head == PDF_BYTES[: len(head)]
            received.append(media_type)

        transport = httpx.MockTransport(lambda _request: served_response(content=PDF_BYTES, headers={"Content-Type": content_type}))
        with checking_fetched_files(check=_check):
            _, returned_media_type = await fetch_file_and_content_type_from_url_httpx(URL, transport=transport)

        assert received == [expected_media_type]
        assert returned_media_type == expected_media_type
