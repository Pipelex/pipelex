import io

import pytest
from PIL import Image as PilImage
from PIL import PngImagePlugin

from pipelex.tools.misc.image_utils import without_png_text


def _encoded_image(*, image_format: str) -> bytes:
    buffer = io.BytesIO()
    PilImage.new("RGB", (40, 30), color=(200, 30, 30)).save(buffer, image_format)
    return buffer.getvalue()


def _png(*, texts: PngImagePlugin.PngInfo | None) -> bytes:
    buffer = io.BytesIO()
    PilImage.new("P", (40, 30), color=3).save(buffer, "PNG", transparency=3, dpi=(300, 300), pnginfo=texts)
    return buffer.getvalue()


def _png_with_texts() -> bytes:
    texts = PngImagePlugin.PngInfo()
    texts.add_text("Software", "a drawing program")
    texts.add_text("Description", "a swatch", zip=True)
    texts.add_itxt("Title", "Échantillon")
    texts.add(b"tEXt", b"Comment\0written after the pixels", after_idat=True)
    return _png(texts=texts)


class TestWithoutPngText:
    def test_a_png_loses_its_texts_and_nothing_else(self) -> None:
        assert without_png_text(data=_png_with_texts()) == _png(texts=None)

    @pytest.mark.parametrize(
        "data",
        [
            _png(texts=None),
            _encoded_image(image_format="JPEG"),
            # Cut inside its first text.
            _png_with_texts()[: _png_with_texts().index(b"tEXt") + 10],
            b"\x89PNG\r\n\x1a\n",
            b"",
        ],
        ids=["no_text", "jpeg", "cut_short", "only_a_start", "empty"],
    )
    def test_any_other_file_is_returned_as_it_is(self, data: bytes) -> None:
        assert without_png_text(data=data) == data
