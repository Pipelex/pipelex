import io
import tracemalloc

import pytest
from PIL import Image as PilImage
from PIL import PngImagePlugin

from pipelex.tools.misc.image_utils import without_png_side_data


def _encoded_image(*, image_format: str) -> bytes:
    buffer = io.BytesIO()
    PilImage.new("RGB", (40, 30), color=(200, 30, 30)).save(buffer, image_format)
    return buffer.getvalue()


def _png(*, texts: PngImagePlugin.PngInfo | None) -> bytes:
    buffer = io.BytesIO()
    PilImage.new("P", (40, 30), color=3).save(buffer, "PNG", transparency=3, dpi=(300, 300), pnginfo=texts)
    return buffer.getvalue()


def _png_with_side_data() -> bytes:
    texts = PngImagePlugin.PngInfo()
    texts.add_text("Software", "a drawing program")
    texts.add_text("Description", "a swatch", zip=True)
    texts.add_itxt("Title", "Échantillon")
    texts.add(b"prVt", b"a program's own notes")
    texts.add(b"tEXt", b"Comment\0written after the pixels", after_idat=True)
    return _png(texts=texts)


class TestWithoutPngSideData:
    def test_a_png_loses_what_it_carries_beside_its_picture(self) -> None:
        assert without_png_side_data(data=_png_with_side_data()) == _png(texts=None)

    @pytest.mark.parametrize(
        "data",
        [
            _png(texts=None),
            _encoded_image(image_format="JPEG"),
            # Cut inside its first text.
            _png_with_side_data()[: _png_with_side_data().index(b"tEXt") + 10],
            b"\x89PNG\r\n\x1a\n",
            b"\x89PNG\r\n\x1a\n" + b"\0\0\0\0t\0Xt" + b"\0" * 4,
            b"",
        ],
        ids=["picture_alone", "jpeg", "cut_short", "only_a_start", "broken_type", "empty"],
    )
    def test_any_other_file_is_returned_as_it_is(self, data: bytes) -> None:
        assert without_png_side_data(data=data) == data

    def test_a_png_cut_in_many_places_takes_no_more_memory_than_its_size(self) -> None:
        kept_chunk, text_chunk = (b"\0\0\0\0" + chunk_type + b"\0" * 4 for chunk_type in (b"IDAT", b"tEXt"))
        data = b"\x89PNG\r\n\x1a\n" + (text_chunk + kept_chunk) * 20_000
        tracemalloc.start()
        try:
            reduced = without_png_side_data(data=data)
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert reduced == b"\x89PNG\r\n\x1a\n" + kept_chunk * 20_000
        assert peak_bytes < len(data) * 1.5
