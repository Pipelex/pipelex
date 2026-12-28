import io

import pytest
from PIL import Image as PilImage

from pipelex.tools.misc.image_utils import without_repeated_exif

_EXIF_MARKER = 0xE1
_COMMENT_MARKER = 0xFE


def _encoded_image(*, image_format: str) -> bytes:
    buffer = io.BytesIO()
    PilImage.new("RGB", (40, 30), color=(200, 30, 30)).save(buffer, image_format)
    return buffer.getvalue()


def _segment(*, marker: int, content: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(content) + 2).to_bytes(2) + content


def _exif_segment(*, text: bytes) -> bytes:
    return _segment(marker=_EXIF_MARKER, content=b"Exif\0\0" + text)


def _jpeg_with(*, segments: bytes) -> bytes:
    jpeg = _encoded_image(image_format="JPEG")
    return jpeg[:2] + segments + jpeg[2:]


class TestWithoutRepeatedExif:
    @pytest.mark.parametrize("padding", [b"", b"\xff\xff"], ids=["plain", "padded"])
    def test_a_jpeg_keeps_its_first_exif_and_its_other_segments(self, padding: bytes) -> None:
        first = _exif_segment(text=b"first")
        comment = _segment(marker=_COMMENT_MARKER, content=b"a comment")
        other = _segment(marker=_EXIF_MARKER, content=b"another use of the marker")
        repeated = padding + _exif_segment(text=b"further")

        reduced = without_repeated_exif(data=_jpeg_with(segments=first + repeated + comment + repeated + other + repeated))

        assert reduced == _jpeg_with(segments=first + comment + other)
        with PilImage.open(io.BytesIO(reduced)) as pil_image:
            assert pil_image.size == (40, 30)
            assert pil_image.info["exif"] == b"Exif\0\0first"

    @pytest.mark.parametrize(
        "data",
        [
            _jpeg_with(segments=_exif_segment(text=b"only")),
            _encoded_image(image_format="JPEG"),
            _encoded_image(image_format="PNG"),
            # What follows the start of the scan is the image's data, or another image.
            _jpeg_with(segments=_exif_segment(text=b"only")) + _exif_segment(text=b"after"),
            _jpeg_with(segments=_exif_segment(text=b"only"))[:12],
            b"\xff\xd8\xff",
            b"",
        ],
        ids=["one_exif", "no_exif", "png", "exif_after_the_image", "cut_short", "only_a_start", "empty"],
    )
    def test_any_other_file_is_returned_as_it_is(self, data: bytes) -> None:
        assert without_repeated_exif(data=data) == data
