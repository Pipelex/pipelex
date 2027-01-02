"""The pixel limits of a layout's images, which `[runtime.doc_gen_limits]` sets and the built-in PDF engine prints under.

The pixels an image's header declares are counted against them, so an image past them is refused before it is
decoded: the print stage counts each image as it reads it, on its event loop, so a refusal stops the reads still to
come, and the engine counts them again from the bytes it is handed, whatever read them.

The memory the engine takes to decode an image is counted in bytes, from its pixels and the bytes a pixel of its mode
takes once decoded (`decoded_bytes_per_pixel`), and the images decoded at once in a process share one budget of bytes
(`ImageDecodeMemory`), so prints running on several threads wait their turn rather than add up.
"""

import io
import threading
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from typing import Final

from PIL import Image as PilImage

from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.cogt.doc_gen.exceptions import DocGenRenderError
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.tools.misc.image_utils import OPENED_IMAGE_FORMATS, PNG_SIGNATURE

# The formats some engine prints: the Word and Excel ones take BMP and TIFF images too, whose headers give their size as well.
_LAYOUT_IMAGE_FORMATS: Final = (*OPENED_IMAGE_FORMATS, "BMP", "TIFF")


def image_too_large_error(*, position: str, detail: str) -> DocGenRenderError:
    msg = f"The PDF engine cannot print {position}: {detail} ([runtime.doc_gen_limits])."
    return DocGenRenderError(msg).with_error_code(PipelexErrorCode.DOCGEN_CONTENT_UNPRINTABLE).with_params(reason="image_too_large", element=position)


class LayoutImagePixels:
    """The pixels of one document's images, each image counted once, against the limits of one image and of them all."""

    def __init__(self, *, limits: DocGenLimitsConfig):
        self._limits = limits
        self._pixels = 0

    def charge(self, *, width_px: int, height_px: int, position: str) -> None:
        """Count an image of `width_px` by `height_px` pixels, refusing it when it is empty or past a limit.

        Raises:
            DocGenRenderError: the image is empty (`image_empty`), or it, or the document's images with it, have more
                pixels than the limits allow (`image_too_large`).
        """
        if width_px <= 0 or height_px <= 0:
            msg = f"The PDF engine cannot print {position}: the image is empty."
            raise (
                DocGenRenderError(msg)
                .with_error_code(PipelexErrorCode.DOCGEN_CONTENT_UNPRINTABLE)
                .with_params(reason="image_empty", element=position)
            )
        pixels = width_px * height_px
        if pixels > self._limits.max_image_pixels:
            detail = f"it is {width_px} by {height_px} pixels, more than the {self._limits.max_image_pixels:,} pixels an image may have"
            raise image_too_large_error(position=position, detail=detail)
        if self._pixels + pixels > self._limits.max_document_image_pixels:
            max_pixels = self._limits.max_document_image_pixels
            detail = f"the document's images would have more than the {max_pixels:,} pixels a document's images may have in all"
            raise image_too_large_error(position=position, detail=detail)
        self._pixels += pixels


def decoded_bytes_per_pixel(*, mode: str) -> int:
    """The bytes a pixel of an image in `mode` takes once Pillow has decoded it.

    Pillow keeps a pixel of one 8-bit band, a bilevel or palette one included, in one byte, a 16-bit grey pixel in
    two, and every other pixel, of one 32-bit band or of two to four 8-bit bands, in four: an RGB pixel takes as many
    bytes as an RGBA one.
    """
    if mode in {"1", "L", "P"}:
        return 1
    if mode.startswith("I;16"):
        return 2
    return 4


# Pillow keeps a pointer to each line of an image, and a decoder holds two lines of the file's pixels: for a PNG, at
# the size its header gives a line, and for any other format at up to eight bytes a pixel (four channels of 16 bits).
_LINE_POINTER_BYTES = 8
_DECODER_LINES = 2
_RAW_PIXEL_MAX_BYTES = 8
# A PNG's header: its signature (`PNG_SIGNATURE`), then its IHDR chunk, whose width, bit depth and colour type sit at these offsets.
_PNG_IHDR_TYPE = slice(12, 16)
_PNG_WIDTH = slice(16, 20)
_PNG_BIT_DEPTH = 24
_PNG_COLOUR_TYPE = 25
# The samples a pixel of each PNG colour type holds: grey, RGB, palette index, grey with alpha, RGBA.
_PNG_SAMPLES_PER_PIXEL = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
# The formats whose decoder holds no more than those lines beside the image Pillow decodes it into.
_LINE_DECODED_FORMATS = frozenset({"PNG", "JPEG", "MPO", "GIF", "BMP", "TIFF", "PPM"})
# The others decode the whole image into buffers of their own first, at four bytes a pixel, this many times as measured
# with Pillow's libwebp, libavif and OpenJPEG, and any format not measured as many times as the costliest of them.
_DECODER_IMAGE_COPIES = {"WEBP": 3, "AVIF": 4, "JPEG2000": 6}
_UNMEASURED_DECODER_IMAGE_COPIES = 6
# libjpeg holds every DCT coefficient of a JPEG that comes in several scans, as every progressive one does: two bytes
# for each sample of each component, at the file's full size whatever size it decodes at.
_JPEG_COEFFICIENT_BYTES = 2


def png_line_bytes(*, data: bytes) -> int | None:
    """The bytes one line of a PNG file's pixels takes, as its header declares them, with the filter byte that opens it.

    Returns:
        The bytes, or `None` when the data does not open with a PNG header this reads.
    """
    if not data.startswith(PNG_SIGNATURE) or len(data) <= _PNG_COLOUR_TYPE or data[_PNG_IHDR_TYPE] != b"IHDR":
        return None
    samples_per_pixel = _PNG_SAMPLES_PER_PIXEL.get(data[_PNG_COLOUR_TYPE])
    if samples_per_pixel is None:
        return None
    width_px = int.from_bytes(data[_PNG_WIDTH], "big")
    return (width_px * data[_PNG_BIT_DEPTH] * samples_per_pixel + 7) // 8 + 1


def decoding_bytes(*, width_px: int, height_px: int, mode: str, image_format: str | None, file_line_bytes: int | None) -> int:
    """The bytes decoding an image of `width_px` by `height_px` pixels in `mode`, from a file in `image_format`, takes.

    They are its pixels, at the bytes a pixel of its mode takes, a pointer for each of its lines, two lines of the
    file's pixels, of `file_line_bytes` each when the file's header gives them (`png_line_bytes`) and otherwise of up
    to eight bytes a pixel, and for a format that decodes the whole image into buffers of its own first, such as WebP,
    AVIF or JPEG 2000, those buffers.
    """
    line_bytes = width_px * _RAW_PIXEL_MAX_BYTES if file_line_bytes is None else file_line_bytes
    nb_bytes = width_px * height_px * decoded_bytes_per_pixel(mode=mode)
    nb_bytes += height_px * _LINE_POINTER_BYTES + _DECODER_LINES * line_bytes
    if image_format not in _LINE_DECODED_FORMATS:
        copies = _DECODER_IMAGE_COPIES.get(image_format or "", _UNMEASURED_DECODER_IMAGE_COPIES)
        nb_bytes += copies * width_px * height_px * decoded_bytes_per_pixel(mode="RGBA")
    return nb_bytes


def jpeg_coefficient_bytes(*, width_px: int, height_px: int, mode: str) -> int:
    """The bytes libjpeg holds for the coefficients of a JPEG in several scans, of `width_px` by `height_px` pixels in `mode`."""
    return width_px * height_px * PilImage.getmodebands(mode) * _JPEG_COEFFICIENT_BYTES


class ImageDecodeMemory:
    """The bytes held by the images a process is decoding, which share one budget.

    Prints run on several threads at once and each decodes its images before it builds, so the images decoded at once
    would add up. An image reserves the bytes its decoding takes before it is decoded, and waits, in the order the
    images came, while those decoding before it hold so many that its own would pass the budget. An image that takes
    more than the budget goes ahead when nothing else is held, alone, so the budget makes an image wait and never
    refuses one.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._held_bytes = 0
        self._waiting: deque[object] = deque()

    @property
    def held_bytes(self) -> int:
        with self._condition:
            return self._held_bytes

    @contextmanager
    def held(self, *, nb_bytes: int, budget: int) -> Generator[None, None, None]:
        """Hold `nb_bytes` of the process's `budget` for the block, once the images that came before fit with them."""
        turn = object()
        with self._condition:
            self._waiting.append(turn)
            try:
                self._condition.wait_for(lambda: self._waiting[0] is turn and (self._held_bytes == 0 or self._held_bytes + nb_bytes <= budget))
            finally:
                self._waiting.remove(turn)
                # The next image waiting may fit beside this one.
                self._condition.notify_all()
            self._held_bytes += nb_bytes
        try:
            yield
        finally:
            with self._condition:
                self._held_bytes -= nb_bytes
                self._condition.notify_all()


IMAGE_DECODE_MEMORY = ImageDecodeMemory()


def declared_image_size(*, data: bytes, position: str) -> tuple[int, int] | None:
    """The width and height in pixels an image file's header declares, read without decoding the image.

    Only the formats an engine prints are opened: opening some others, such as ICO, decodes the image they hold.

    Returns:
        The size, or `None` when the bytes are not an image in one of these formats, which the engine reports as it
        decodes them.

    Raises:
        DocGenRenderError: the header declares more pixels than the image library decodes (`image_too_large`).
    """
    try:
        with PilImage.open(io.BytesIO(data), formats=_LAYOUT_IMAGE_FORMATS) as pil_image:
            return pil_image.size
    except (PilImage.DecompressionBombError, PilImage.DecompressionBombWarning) as exc:
        # Pillow's own bound, past ours unless the deployment raised ours: the warning is an error where the process escalates warnings.
        raise image_too_large_error(position=position, detail="it has more pixels than the image library decodes") from exc
    except (OSError, ValueError, SyntaxError):
        return None
