import io
import struct
import threading

import pytest
from PIL import Image as PilImage

from pipelex.cogt.doc_gen.layout_image_pixels import (
    ImageDecodeMemory,
    declared_image_size,
    decoded_bytes_per_pixel,
    decoding_bytes,
    jpeg_coefficient_bytes,
    png_line_bytes,
)

# Long enough for a thread that is free to go to have gone.
_SETTLE_SECONDS = 0.2
# Long enough for a thread that has been let through to finish.
_JOIN_SECONDS = 5.0


class _Decoder:
    """A thread that holds `nb_bytes` of a budget until it is told to release them."""

    def __init__(self, *, memory: ImageDecodeMemory, nb_bytes: int, budget: int):
        self.entered = threading.Event()
        self.release = threading.Event()
        self._thread = threading.Thread(target=self._run, kwargs={"memory": memory, "nb_bytes": nb_bytes, "budget": budget})

    def _run(self, *, memory: ImageDecodeMemory, nb_bytes: int, budget: int) -> None:
        with memory.held(nb_bytes=nb_bytes, budget=budget):
            self.entered.set()
            self.release.wait(_JOIN_SECONDS)

    def start(self) -> "_Decoder":
        self._thread.start()
        return self

    def finish(self) -> None:
        self.release.set()
        self._thread.join(_JOIN_SECONDS)
        assert not self._thread.is_alive()


class TestLayoutImagePixels:
    @pytest.mark.parametrize(
        ("image_format", "size"),
        [
            ("PNG", (64, 32)),
            ("JPEG", (64, 32)),
            ("GIF", (64, 32)),
            ("WEBP", (64, 32)),
            ("BMP", (64, 32)),
            ("TIFF", (64, 32)),
            # Opening an icon decodes it, so its header is left unread.
            ("ICO", None),
            ("JPEG2000", None),
        ],
    )
    def test_the_size_is_read_in_the_formats_an_engine_prints(self, image_format: str, size: tuple[int, int] | None) -> None:
        buffer = io.BytesIO()
        PilImage.new("RGB", (64, 32)).save(buffer, image_format)
        assert declared_image_size(data=buffer.getvalue(), position="image 1 of the document") == size

    @pytest.mark.parametrize(
        ("mode", "bytes_per_pixel"),
        [("1", 1), ("L", 1), ("P", 1), ("I;16", 2), ("I;16B", 2), ("LA", 4), ("RGB", 4), ("RGBA", 4), ("CMYK", 4), ("I", 4), ("F", 4)],
    )
    def test_a_decoded_pixel_takes_the_bytes_pillow_keeps_for_its_mode(self, mode: str, bytes_per_pixel: int) -> None:
        assert decoded_bytes_per_pixel(mode=mode) == bytes_per_pixel

    @pytest.mark.parametrize("size", [(1, 1_000_000), (1_000_000, 1)], ids=["tall", "wide"])
    def test_decoding_a_long_narrow_image_costs_more_than_its_pixels(self, size: tuple[int, int]) -> None:
        """A tall image costs a pointer per line, and a wide one its decoder's two lines."""
        square = decoding_bytes(width_px=1000, height_px=1000, mode="RGBA", image_format="PNG", file_line_bytes=None)
        narrow = decoding_bytes(width_px=size[0], height_px=size[1], mode="RGBA", image_format="PNG", file_line_bytes=None)
        assert square < 1000 * 1000 * 4 * 1.1
        assert narrow > 2 * square

    @pytest.mark.parametrize(
        ("mode", "save_options", "line_bytes"),
        [
            ("RGBA", {}, 1000 * 4 + 1),
            ("RGB", {}, 1000 * 3 + 1),
            ("LA", {}, 1000 * 2 + 1),
            ("L", {}, 1000 + 1),
            ("I;16", {}, 1000 * 2 + 1),
            ("P", {"bits": 4}, 1000 // 2 + 1),
            ("1", {}, 1000 // 8 + 1),
        ],
    )
    def test_a_png_line_takes_the_bytes_its_header_declares(self, mode: str, save_options: dict[str, int], line_bytes: int) -> None:
        buffer = io.BytesIO()
        image = PilImage.new(mode, (1000, 2))
        if mode == "P":
            image.putpalette([value for index in range(16) for value in (index, index, index)])
        image.save(buffer, "PNG", **save_options)
        assert png_line_bytes(data=buffer.getvalue()) == line_bytes

    def test_a_sixteen_bit_png_line_takes_two_bytes_a_sample(self) -> None:
        ihdr = struct.pack(">IIBBBBB", 1000, 2, 16, 6, 0, 0, 0)
        header = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr
        assert png_line_bytes(data=header) == 1000 * 8 + 1

    def test_data_that_is_not_a_png_declares_no_line(self) -> None:
        buffer = io.BytesIO()
        PilImage.new("RGB", (10, 10)).save(buffer, "JPEG")
        assert png_line_bytes(data=buffer.getvalue()) is None

    @pytest.mark.parametrize(
        ("image_format", "extra_copies"),
        [("PNG", 0), ("JPEG", 0), ("GIF", 0), ("TIFF", 0), ("WEBP", 3), ("AVIF", 4), ("JPEG2000", 6), ("PSD", 6), (None, 6)],
    )
    def test_a_format_that_decodes_whole_first_costs_its_buffers(self, image_format: str | None, extra_copies: int) -> None:
        png = decoding_bytes(width_px=1000, height_px=1000, mode="RGB", image_format="PNG", file_line_bytes=None)
        other = decoding_bytes(width_px=1000, height_px=1000, mode="RGB", image_format=image_format, file_line_bytes=None)
        assert other - png == extra_copies * 1000 * 1000 * 4

    @pytest.mark.parametrize(("mode", "nb_samples"), [("RGB", 3), ("CMYK", 4), ("L", 1)])
    def test_a_progressive_jpeg_holds_two_bytes_per_sample(self, mode: str, nb_samples: int) -> None:
        assert jpeg_coefficient_bytes(width_px=100, height_px=50, mode=mode) == 100 * 50 * nb_samples * 2

    def test_an_image_alone_goes_ahead_whatever_it_takes(self) -> None:
        memory = ImageDecodeMemory()
        with memory.held(nb_bytes=500, budget=100):
            assert memory.held_bytes == 500
        assert memory.held_bytes == 0

    def test_an_image_waits_while_the_images_decoding_hold_too_many_bytes(self) -> None:
        memory = ImageDecodeMemory()
        first = _Decoder(memory=memory, nb_bytes=60, budget=100).start()
        assert first.entered.wait(_JOIN_SECONDS)
        beside = _Decoder(memory=memory, nb_bytes=40, budget=100).start()
        assert beside.entered.wait(_JOIN_SECONDS)
        waiting = _Decoder(memory=memory, nb_bytes=10, budget=100).start()
        assert not waiting.entered.wait(_SETTLE_SECONDS)

        first.finish()

        assert waiting.entered.wait(_JOIN_SECONDS)
        assert memory.held_bytes == 50
        beside.finish()
        waiting.finish()
        assert memory.held_bytes == 0

    def test_images_go_in_the_order_they_came(self) -> None:
        """A small image that would fit does not pass a larger one waiting before it."""
        memory = ImageDecodeMemory()
        first = _Decoder(memory=memory, nb_bytes=60, budget=100).start()
        assert first.entered.wait(_JOIN_SECONDS)
        large = _Decoder(memory=memory, nb_bytes=80, budget=100).start()
        assert not large.entered.wait(_SETTLE_SECONDS)
        small = _Decoder(memory=memory, nb_bytes=10, budget=100).start()
        assert not small.entered.wait(_SETTLE_SECONDS)

        first.finish()

        assert large.entered.wait(_JOIN_SECONDS)
        assert small.entered.wait(_JOIN_SECONDS)
        large.finish()
        small.finish()
        assert memory.held_bytes == 0
