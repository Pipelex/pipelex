import threading

import pytest

from pipelex.cogt.doc_gen.layout_image_pixels import ImageDecodeMemory, decoded_bytes_per_pixel, decoding_bytes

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

    def test_decoding_a_long_narrow_image_costs_more_than_its_pixels(self) -> None:
        square = decoding_bytes(width_px=1000, height_px=1000, mode="RGBA", image_format="PNG")
        narrow = decoding_bytes(width_px=1, height_px=1_000_000, mode="RGBA", image_format="PNG")
        assert square < 1000 * 1000 * 4 * 1.1
        assert narrow > 2 * square

    def test_decoding_a_webp_costs_more_than_its_pixels(self) -> None:
        png = decoding_bytes(width_px=1000, height_px=1000, mode="RGB", image_format="PNG")
        webp = decoding_bytes(width_px=1000, height_px=1000, mode="RGB", image_format="WEBP")
        assert webp > 3 * png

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
