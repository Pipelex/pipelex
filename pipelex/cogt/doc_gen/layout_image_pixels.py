"""The pixel limits of a layout's images, which `[runtime.doc_gen_limits]` sets and the built-in PDF engine prints under.

The pixels an image's header declares are counted against them, so an image past them is refused before it is
decoded: the print stage counts each image as it reads it, on its event loop, so a refusal stops the reads still to
come, and the engine counts them again from the bytes it is handed, whatever read them.
"""

import io

from PIL import Image as PilImage

from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.cogt.doc_gen.exceptions import DocGenRenderError
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode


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


def declared_image_size(*, data: bytes, position: str) -> tuple[int, int] | None:
    """The width and height in pixels an image file's header declares, read without decoding the image.

    Returns:
        The size, or `None` when the bytes are not an image Pillow identifies, which the engine reports as it decodes them.

    Raises:
        DocGenRenderError: the header declares more pixels than the image library decodes (`image_too_large`).
    """
    try:
        with PilImage.open(io.BytesIO(data)) as pil_image:
            return pil_image.size
    except (PilImage.DecompressionBombError, PilImage.DecompressionBombWarning) as exc:
        # Pillow's own bound, past ours unless the deployment raised ours: the warning is an error where the process escalates warnings.
        raise image_too_large_error(position=position, detail="it has more pixels than the image library decodes") from exc
    except (OSError, ValueError, SyntaxError):
        return None
