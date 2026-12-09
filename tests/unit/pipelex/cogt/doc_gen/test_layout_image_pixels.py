import threading

import pytest

from pipelex.cogt.doc_gen.layout_image_pixels import ImageDecodeMemory, decoded_bytes_per_pixel, decoding_bytes, jpeg_coefficient_bytes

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
        ("mode", "bytes_per_pixel"),
        [("1", 1), ("L", 1), ("P", 1), ("I;16", 2), ("I;16B", 2), ("LA", 4), ("RGB", 4), ("RGBA", 4), ("CMYK", 4), ("I", 4), ("F", 4)],
    )
    def test_a_decoded_pixel_takes_the_bytes_pillow_keeps_for_its_mode(self, mode: str, bytes_per_pixel: int) -> None:
        assert decoded_bytes_per_pixel(mode=mode) == bytes_per_pixel

    @pytest.mark.parametrize("size", [(1, 1_000_000), (1_000_000, 1)], ids=["tall", "wide"])
    def test_decoding_a_long_narrow_image_costs_more_than_its_pixels(self, size: tuple[int, int]) -> None:
        """A tall image costs a pointer per line, and a wide one its decoder's two lines."""
        square = decoding_bytes(width_px=1000, height_px=1000, mode="RGBA", image_format="PNG")
        narrow = decoding_bytes(width_px=size[0], height_px=size[1], mode="RGBA", image_format="PNG")
        assert square < 1000 * 1000 * 4 * 1.1
        assert narrow > 2 * square

    @pytest.mark.parametrize(
        ("image_format", "extra_copies"),
        [("PNG", 0), ("JPEG", 0), ("GIF", 0), ("TIFF", 0), ("WEBP", 3), ("AVIF", 4), ("JPEG2000", 6), ("PSD", 6), (None, 6)],
    )
    def test_a_format_that_decodes_whole_first_costs_its_buffers(self, image_format: str | None, extra_copies: int) -> None:
        png = decoding_bytes(width_px=1000, height_px=1000, mode="RGB", image_format="PNG")
        other = decoding_bytes(width_px=1000, height_px=1000, mode="RGB", image_format=image_format)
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
