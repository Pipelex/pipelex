import base64
from pathlib import Path

import pytest

from pipelex.tools.misc.base64_utils import (
    extract_base64_str_from_base64_url_if_possible,
    is_prefixed_base64_url,
    load_binary_as_base64,
    make_base64_url,
    make_base64_url_from_path,
    strip_base64_str_if_needed,
)
from pipelex.tools.misc.filetype_utils import FileType
from pipelex.urls import URLs
from tests.cases import FileHelperTestCases, ImageTestCases


class TestBase64Utils:
    """Tests for base64 utils."""

    @pytest.mark.asyncio
    async def test_load_binary_as_base64_async(self) -> None:
        """Test asynchronous loading of binary file as base64 string."""
        file_path = FileHelperTestCases.TEST_IMAGE
        with open(file_path, "rb") as file_handle:
            expected = base64.b64encode(file_handle.read()).decode("ascii")

        result = await load_binary_as_base64(path=Path(file_path))

        assert result == expected
        assert isinstance(result, str)

    @pytest.mark.parametrize(
        ("base64_data", "extension", "mime", "expected"),
        [
            pytest.param(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ",
                "png",
                "image/png",
                "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ",
                id="png",
            ),
            pytest.param("/9j/4AAQSkZJRgABAQAAAQABAAD", "jpg", "image/jpeg", "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD", id="jpeg"),
            pytest.param("JVBERi0xLjQK", "pdf", "application/pdf", "data:application/pdf;base64,JVBERi0xLjQK", id="pdf"),
            pytest.param("UklGRhYAAABXRUJQ", "webp", "image/webp", "data:image/webp;base64,UklGRhYAAABXRUJQ", id="webp"),
        ],
    )
    def test_make_base64_url(self, base64_data: str, extension: str, mime: str, expected: str) -> None:
        assert make_base64_url(base64_data=base64_data, file_type=FileType(extension=extension, mime=mime)) == expected

    @pytest.mark.asyncio
    async def test_make_base64_url_from_path_async_png(self) -> None:
        """Test async creating base64 URL from PNG file path."""
        file_path = ImageTestCases.IMAGE_FILE_PATH_PNG_1

        result = await make_base64_url_from_path(path=Path(file_path))

        assert result.startswith("data:image/png;base64,")
        base64_part = result.split(",", 1)[1]
        decoded = base64.b64decode(base64_part)
        assert decoded[:8] == b"\x89PNG\r\n\x1a\n"

    @pytest.mark.asyncio
    async def test_make_base64_url_from_path_async_jpeg(self) -> None:
        """Test async creating base64 URL from JPEG file path."""
        file_path = ImageTestCases.IMAGE_FILE_PATH_JPG_1

        result = await make_base64_url_from_path(path=Path(file_path))

        assert result.startswith("data:image/jpeg;base64,")
        base64_part = result.split(",", 1)[1]
        decoded = base64.b64decode(base64_part)
        assert decoded[:2] == b"\xff\xd8"

    @pytest.mark.parametrize(
        "url",
        [
            "data:image/png;base64,iVBORw0KGgo=",
            "data:image/jpeg;base64,/9j/4AAQ",
            "data:application/pdf;base64,JVBERi0=",
            "data:image/webp;base64,UklGRhYA",
            "data:text/plain;base64,SGVsbG8=",
        ],
    )
    def test_is_prefixed_base64_url_returns_true(self, url: str) -> None:
        """Test that valid base64 data URLs return True."""
        assert is_prefixed_base64_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            URLs.png_example_1,
            URLs.jpg_example_1,
            "/path/to/file.png",
            "relative/path.jpg",
            "data:text/plain,Hello",  # No ;base64,
            "data:image/png,raw_data",  # No ;base64,
            "",
            "base64,something",  # Missing data: prefix
            "data:application/pdf;,text/plain;base64,aGVsbG8=",  # The header ends at its first comma
        ],
    )
    def test_is_prefixed_base64_url_returns_false(self, url: str) -> None:
        """Test that non-base64 URLs return False."""
        assert is_prefixed_base64_url(url) is False

    @pytest.mark.parametrize(
        ("base64_str", "expected"),
        [
            pytest.param("data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==", "iVBORw0KGgoAAAANSUhEUg==", id="full-data-url"),
            pytest.param("image/png;base64,iVBORw0KGgoAAAANSUhEUg==", "iVBORw0KGgoAAAANSUhEUg==", id="scheme-less-header"),
            pytest.param("iVBORw0KGgoAAAANSUhEUg==", "iVBORw0KGgoAAAANSUhEUg==", id="bare-payload"),
            pytest.param("data:application/pdf;base64,JVBERi0xLjQK", "JVBERi0xLjQK", id="pdf-data-url"),
        ],
    )
    def test_strip_base64_str_if_needed(self, base64_str: str, expected: str) -> None:
        assert strip_base64_str_if_needed(base64_str) == expected

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            pytest.param("data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==", ("iVBORw0KGgoAAAANSUhEUg==", "image/png"), id="png"),
            pytest.param("data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD", ("/9j/4AAQSkZJRgABAQAAAQABAAD", "image/jpeg"), id="jpeg"),
            pytest.param("data:application/pdf;base64,JVBERi0xLjQK", ("JVBERi0xLjQK", "application/pdf"), id="pdf"),
            pytest.param("DATA:text/plain;charset=utf-8;BASE64,aGVsbG8=", ("aGVsbG8=", "text/plain;charset=utf-8"), id="header-parameters-and-case"),
        ],
    )
    def test_extract_base64_str_and_mime_type(self, url: str, expected: tuple[str, str]) -> None:
        assert extract_base64_str_from_base64_url_if_possible(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param(URLs.png_example_1, id="non-data-url"),
            pytest.param("data:text/plain,Hello%20World", id="non-base64-data-url"),
            # The header ends at its first comma, so a marker after it does not make the URL base64.
            pytest.param("data:application/pdf;,text/plain;base64,aGVsbG8=", id="comma-in-header"),
            pytest.param("", id="empty-string"),
            pytest.param("/path/to/file.png", id="local-path"),
        ],
    )
    def test_extract_returns_none_for_a_value_that_is_not_a_base64_data_url(self, url: str) -> None:
        assert extract_base64_str_from_base64_url_if_possible(url) is None
