from __future__ import annotations

import asyncio
import base64
import math
import pathlib
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, TypeVar, cast

import pypdfium2 as pdfium
from pypdfium2 import PdfImage
from pypdfium2.raw import FPDFBitmap_BGRA

from pipelex import log
from pipelex.cogt.extract.bounding_box import BoundingBox
from pipelex.cogt.extract.extract_output import ExtractedImageFromPage
from pipelex.cogt.extract.extracted_images_tally import ExtractedImagesTally
from pipelex.cogt.image.image_size import ImageSize
from pipelex.config import fetch_max_bytes
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work
from pipelex.tools.misc.async_utils import WorkerThreads
from pipelex.tools.misc.file_fetch_utils import fetch_file_from_url_httpx
from pipelex.tools.misc.image_utils import ImageFormat, pil_image_to_bytes
from pipelex.tools.pdf.exceptions import PdfDocumentUnreadableError, PdfTooManyPagesError
from pipelex.tools.uri.resolved_uri import (
    ResolvedBase64DataUrl,
    ResolvedHttpUrl,
    ResolvedLocalPath,
    ResolvedPipelexStorage,
)
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_resolver import resolve_uri

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

    from PIL import Image

    from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig

PDFIUM2_REFERENCE_DPI = 72
DEFAULT_IMAGE_EXTRACTION_MAX_DEPTH = 15

# PDF filter name for direct JPEG extraction
# Note: JPEG2000 (JPXDecode) could also be extracted directly, but ImageFormat
# doesn't support jp2 output, so JPEG2000 images go through bitmap extraction
FILTER_JPEG = "DCTDecode"
FILTER_JPEG_2000 = "JPXDecode"

# How a JPEG 2000 file starts, before its boxes, and how the image inside it does: its first marker, then its size's.
_JP2_SIGNATURE = b"\x00\x00\x00\x0cjP  \r\n\x87\n"
_CODESTREAM_START = b"\xff\x4f\xff\x51"
# The components an ordinary image has at most: four inks and a transparency.
_MAX_ORDINARY_COMPONENTS = 5

# How many objects of a page are gone through between two questions to the work policy.
_PAGE_OBJECTS_BETWEEN_QUESTIONS = 10_000


PdfInput = str | pathlib.Path | bytes

EncodedPageView = TypeVar("EncodedPageView")
StoredPageView = TypeVar("StoredPageView")

# Every call into PDFium runs in this pool, under the renderer's lock. Unlike `asyncio.to_thread`, its `run` waits for a
# call that has started to end before a cancellation goes through, so the lock is never released, and a document never
# closed, while PDFium is still at work on it.
PDFIUM_THREADS = WorkerThreads(name="pipelex-pdfium", max_workers=1)
# Encoding a page view to PNG is Pillow's work, done outside the PDFium lock, with the same wait on cancellation.
PAGE_VIEW_ENCODE_THREADS = WorkerThreads(name="pipelex-page-view-encode", max_workers=4)


async def _resolve_pdf_uri_to_input(pdf_uri: str) -> PdfInput:
    """Resolve a PDF URI to PdfInput (path or bytes).

    Handles all URI types: HTTP URLs, local paths, pipelex-storage:// URIs,
    and base64 data URLs.

    Args:
        pdf_uri: URI string (local path, HTTP URL, pipelex-storage://, or data: URL)

    Returns:
        PdfInput: path string for local files, bytes for remote/storage/base64
    """
    pdf_input: PdfInput
    resolved_uri = resolve_uri(pdf_uri)
    match resolved_uri:
        case ResolvedHttpUrl():
            pdf_input = await fetch_file_from_url_httpx(url=resolved_uri.url)
        case ResolvedLocalPath():
            pdf_input = resolved_uri.path
        case ResolvedPipelexStorage():
            pdf_input = await load_bytes_from_any_uri(pdf_uri, storage_provider=get_storage_provider(), max_bytes=fetch_max_bytes())
        case ResolvedBase64DataUrl():
            pdf_input = base64.b64decode(resolved_uri.base64_data)
    return pdf_input


def _pixel_count(*, width: float, height: float, scale: float) -> int:
    """The pixels of a page drawn at `scale`, its sides rounded up as pypdfium2 rounds them when it allocates the bitmap."""
    return math.ceil(width * scale) * math.ceil(height * scale)


def _scale_within(*, width: float, height: float, scale: float, max_pixels: int) -> float:
    """The largest scale, at most `scale`, at which a page of `width` by `height` points is drawn in at most `max_pixels` pixels."""
    if _pixel_count(width=width, height=height, scale=scale) <= max_pixels:
        return scale
    bounded_scale = min(scale, math.sqrt(max_pixels / (width * height)))
    # Rounding each side up can still pass the bound by a row or a column, or by far for a page much thinner than a
    # pixel at this scale, whose thin side rounds up to one pixel: shrink until the rounded sides fit.
    while _pixel_count(width=width, height=height, scale=bounded_scale) > max_pixels:
        bounded_scale *= 0.99
    return bounded_scale


def _scale_factor_within(*, page_sizes: list[tuple[float, float]], page_scales: list[float], max_pixels: int) -> float:
    """The largest factor, at most 1, by which every page's scale can shrink so that the page views hold at most `max_pixels`.

    The pixels are counted as each page's rounded sides make them, so the bound holds exactly. They never fall below one
    per page, which the caller checks `max_pixels` allows.
    """

    def _total_pixels(factor: float) -> int:  # kw-only: ignore
        return sum(
            _pixel_count(width=width, height=height, scale=page_scale * factor)
            for (width, height), page_scale in zip(page_sizes, page_scales, strict=True)
        )

    if _total_pixels(1.0) <= max_pixels:
        return 1.0
    # The total grows with the factor, so the largest factor within the bound is found by halving the interval.
    low_factor, high_factor = 0.0, 1.0
    for _ in range(60):
        middle_factor = (low_factor + high_factor) / 2
        if _total_pixels(middle_factor) <= max_pixels:
            low_factor = middle_factor
        else:
            high_factor = middle_factor
    return low_factor


class _PageTextTally:
    """The text read from one PDF so far, which the work policy is asked about page by page."""

    def __init__(self, *, nb_pages: int):
        self._nb_pages = nb_pages
        self._nb_characters = 0
        self._seconds = 0.0

    def ask_for_page(self, *, nb_characters: int = 0) -> None:
        """Ask the work policy whether one more page may be read, of `nb_characters` characters once they are known.

        Raises:
            WorkRefusedError: The work policy refuses it.
        """
        check_work(
            place=WorkPlace.PDF_TEXT,
            amounts={
                WorkMeasure.ITEMS: self._nb_pages,
                WorkMeasure.CHARACTERS: self._nb_characters + nb_characters,
                WorkMeasure.SECONDS: int(self._seconds),
            },
        )

    def count_page(self, *, nb_characters: int, seconds: float) -> None:
        self._nb_characters += nb_characters
        self._seconds += seconds


class _EmbeddedImageBudget:
    """What a PDF extraction may still decode from one document's embedded images, and how many images it still keeps.

    Counted once per document, in page order: an image past `max_embedded_image_pixels`, or past what is left of
    `max_embedded_images_pixels`, is left out without being decoded, and extraction stops once `max_nb_images` images
    are kept. An image the pages draw several times is held once, its places sharing the bytes, and the work policy is
    asked about the images as they are kept.
    """

    def __init__(self, *, limits: PdfReadingConfig, max_nb_images: int | None):
        self.max_image_pixels = limits.max_embedded_image_pixels
        self.pixels_left = limits.max_embedded_images_pixels
        self.images_left = max_nb_images
        self.skipped_image_count = 0
        self._tally = ExtractedImagesTally()
        self._held_images: dict[bytes, bytes] = {}

    @property
    def is_full(self) -> bool:
        return self.images_left is not None and self.images_left <= 0

    def allows(self, *, pixels: int) -> bool:
        return pixels <= self.max_image_pixels and pixels <= self.pixels_left

    def take_decode(self, *, pixels: int) -> bool:
        """Whether an image of `pixels` pixels may be decoded, counting it against the document's pixels when it may."""
        if not self.allows(pixels=pixels):
            self.leave_out()
            return False
        self.pixels_left -= pixels
        return True

    def leave_out(self) -> None:
        self.skipped_image_count += 1

    def ask_for_image(self) -> None:
        """Ask the work policy whether one more image may be read.

        Raises:
            WorkRefusedError: The work policy refuses it.
        """
        self._tally.ask_for_image()

    @contextmanager
    def reading_page(self) -> Generator[None, None, None]:
        """Count the time of the block as time taken by the document's images, and ask the work policy whether it may start.

        Raises:
            WorkRefusedError: The work policy refuses the images kept so far or the time they took.
        """
        with self._tally.turn():
            self.ask_to_look_further()
            yield

    def ask_to_look_further(self) -> None:
        """Ask the work policy whether the document may be searched further.

        Raises:
            WorkRefusedError: The work policy refuses the images kept so far or the time they took.
        """
        self._tally.ask_to_look_further()

    def hold(self, *, image_bytes: bytes) -> bytes:
        """The bytes to keep for an image: those already held when it is the same image as an earlier one.

        Raises:
            WorkRefusedError: The work policy refuses the bytes of an image not held yet.
        """
        held_bytes = self._held_images.get(image_bytes)
        if held_bytes is None:
            self._tally.ask_for_image(nb_bytes=len(image_bytes))
            self._tally.count_bytes(nb_bytes=len(image_bytes))
            held_bytes = self._held_images[image_bytes] = image_bytes
        return held_bytes

    def count_kept(self) -> None:
        self._tally.count_image()
        if self.images_left is not None:
            self.images_left -= 1


def _jpeg_2000_pixels(*, data: bytes) -> int | None:
    """The pixels a JPEG 2000 image decodes into, read from its header, or None when it has no header to read.

    Every component the image holds is decoded, whatever the colours the page shows of it, so in an image with more of them
    than an ordinary one has, the pixels of each component are counted.
    """
    start = 0
    if data.startswith(_JP2_SIGNATURE):
        # A file is a series of boxes, each its length, its type and its content; the image is in the first `jp2c`.
        while data[start + 4 : start + 8] != b"jp2c":
            box_length = int.from_bytes(data[start : start + 4])
            if box_length == 1:
                box_length = int.from_bytes(data[start + 8 : start + 16])
            if box_length < 8:
                return None
            start += box_length
        start += 16 if int.from_bytes(data[start : start + 4]) == 1 else 8
    # The markers, the length of the size's segment and its capabilities, then the image's area and where it starts, its
    # tiles' own, and how many components it has.
    sizes = data[start + 8 : start + 24]
    nb_components = int.from_bytes(data[start + 40 : start + 42])
    if not data.startswith(_CODESTREAM_START, start) or not nb_components:
        return None
    right, bottom, left, top = (int.from_bytes(sizes[index : index + 4]) for index in range(0, 16, 4))
    pixels = max(right - left, 0) * max(bottom - top, 0)
    return pixels if nb_components <= _MAX_ORDINARY_COMPONENTS else pixels * nb_components


def _extract_image_from_pdf_object(
    image_obj: PdfImage,
    *,
    output_format: ImageFormat | None,
    budget: _EmbeddedImageBudget,
) -> ExtractedImageFromPage | None:
    """Extract an image from a PdfImage object, preferring direct extraction when possible.

    For a JPEG image embedded in a PDF with no other filter, this extracts the original compressed bytes directly
    without decompressing and re-compressing, which is faster, preserves quality and decodes nothing.

    For other images, it decodes the bitmap and encodes it with PIL, once the image's size is within `budget`.

    Args:
        image_obj: A PdfImage object from pypdfium2
        output_format: Desired output format (PNG, JPEG, WEBP), or None to preserve
            the original format when possible (JPEG) or default to PNG
        budget: The pixels the document's images may still be decoded into, and the images kept so far

    Returns:
        ExtractedImageFromPage with the extracted image data and page coordinates, or None when the image would
        decode into more pixels than `budget` allows, or is a JPEG 2000 one with no size to read, which leaves it out

    Raises:
        WorkRefusedError: The work policy refuses the images kept so far and this one.
    """
    # Get image dimensions directly from the PDF object
    width, height = image_obj.get_size()

    # Get the position on the page (left, bottom, right, top) in PDF coordinates
    # PDF uses bottom-left as origin, so we map:
    # - left → top_left_x
    # - top → top_left_y
    # - right → bottom_right_x
    # - bottom → bottom_right_y
    left, bottom, right, top = image_obj.get_pos()
    bounding_box = BoundingBox.make_from_two_corners(
        top_left_x=left,
        top_left_y=top,
        bottom_right_x=right,
        bottom_right_y=bottom,
    )

    # Get the filters applied to this image to determine compression type
    filters = cast("list[str]", image_obj.get_filters())

    # Check if we can extract directly as JPEG:
    # - Image must be JPEG (DCTDecode filter) and nothing else: another filter, such as FlateDecode, would have to be
    #   decompressed to reach the JPEG bytes, which is a decode the image's declared size does not bound
    # - AND output_format is None (preserve original) or explicitly JPEG
    is_plain_jpeg = filters == [FILTER_JPEG]
    wants_jpeg = output_format is None or output_format.is_jpeg

    if is_plain_jpeg and wants_jpeg:
        # Direct extraction: get the compressed JPEG bytes without decompressing
        # get_data returns a ctypes array (c_ubyte) that can be converted to bytes
        budget.ask_for_image()
        actual_bytes = budget.hold(image_bytes=bytes(image_obj.get_data(decode_simple=True)))  # pyright: ignore[reportUnknownArgumentType]

        return ExtractedImageFromPage(
            size=ImageSize(width=width, height=height),
            actual_bytes=actual_bytes,
            image_format=ImageFormat.JPEG,
            bounding_box=bounding_box,
        )

    # Fallback: use bitmap extraction with PIL encoding
    # This is needed when:
    # - The image is not JPEG (raw, PNG, etc.), or is a JPEG behind another filter
    # - A specific non-JPEG output format is requested (e.g., PNG, WEBP)
    # The bitmap is allocated at the size the image declares, and a JPEG 2000 image is decoded first at the size it holds
    # itself, so both are checked before anything is decoded.
    pixels = width * height
    # The data is read for the size it holds only once the declared one is within the budget, as it may sit behind another filter.
    if FILTER_JPEG_2000 in filters and budget.allows(pixels=pixels):
        held_pixels = _jpeg_2000_pixels(data=bytes(image_obj.get_data(decode_simple=True)))  # pyright: ignore[reportUnknownArgumentType]
        if held_pixels is None:
            budget.leave_out()
            return None
        pixels = max(pixels, held_pixels)
    if not budget.take_decode(pixels=pixels):
        return None
    budget.ask_for_image()
    effective_format = output_format or ImageFormat.PNG
    bitmap = image_obj.get_bitmap()
    pil_image: Image.Image = bitmap.to_pil()
    encoded_bytes = pil_image_to_bytes(pil_image=pil_image, image_format=effective_format)
    pil_image.close()
    actual_bytes = budget.hold(image_bytes=encoded_bytes)

    return ExtractedImageFromPage(
        size=ImageSize(width=width, height=height),
        actual_bytes=actual_bytes,
        image_format=effective_format,
        bounding_box=bounding_box,
    )


class PyPdfium2Renderer:
    """Thread-safe PDF page renderer built on pypdfium2.

    • All entry into the native PDFium library is protected by a single
      asyncio.Lock, so the enclosing *process* is safe even if other
      libraries spin up worker threads. Page views, text and embedded
      images take it page by page, so a long document does not hold every
      other caller's PDF work.

    • Heavy work runs in worker threads, keeping the event-loop responsive
      for the rest of your application; a cancelled call is waited for
      until its thread ends, so the lock is never released while PDFium
      is still at work.

    • What a PDF declares is sized before it is allocated: a page view
      within `[runtime.pdf_reading]`'s pixel and page limits, an embedded
      image within its pixel limits.
    """

    _pdfium_lock: asyncio.Lock = asyncio.Lock()  # shared per process

    # ---- internal blocking helpers -----------------------------------
    @staticmethod
    def _open_and_plan_page_views_sync(
        *,
        pdf_input: PdfInput,
        scale: float,
        limits: PdfReadingConfig,
        opened: list[pdfium.PdfDocument],
    ) -> list[float]:
        """Open the document, adding it to `opened` so that the caller closes it whatever follows, and size its page views.

        Raises:
            PdfDocumentUnreadableError: The file is not a PDF PDFium opens, or one of its pages has no size or no area.
            PdfTooManyPagesError: The document has more pages than the limits draw.
        """
        try:
            pdf_doc = pdfium.PdfDocument(pdf_input)
        except pdfium.PdfiumError as exc:
            msg = f"The file could not be opened as a PDF ({exc}). Page views are drawn from a PDF."
            raise PdfDocumentUnreadableError(msg) from exc
        opened.append(pdf_doc)
        return PyPdfium2Renderer._plan_page_views_sync(pdf_doc, scale=scale, limits=limits)

    @staticmethod
    def _plan_page_views_sync(pdf_doc: pdfium.PdfDocument, *, scale: float, limits: PdfReadingConfig) -> list[float]:
        """The scale each page of the document is drawn at, within the limits, checked before any page is drawn.

        The pages' sizes are read from the page tree, without loading the pages, which only drawing them does.

        Raises:
            PdfTooManyPagesError: The document has more pages than `limits.max_page_views_pages`, or than the
                `limits.max_page_views_pixels` pixels of its page views can give one pixel each.
            PdfDocumentUnreadableError: A page's size cannot be read, or the page has no area.
        """
        nb_pages = len(pdf_doc)
        max_pages = min(limits.max_page_views_pages, limits.max_page_views_pixels)
        if nb_pages > max_pages:
            msg = (
                f"The PDF has {nb_pages} pages, more than the {max_pages} pages whose page views are drawn "
                "([runtime.pdf_reading] max_page_views_pages and max_page_views_pixels): split it into documents with fewer pages."
            )
            raise PdfTooManyPagesError(msg, limit=max_pages, size=nb_pages)
        page_sizes: list[tuple[float, float]] = []
        for index in range(nb_pages):
            try:
                width, height = cast("tuple[float, float]", pdf_doc.get_page_size(index))  # pyright: ignore[reportUnknownMemberType]
            except pdfium.PdfiumError as exc:
                # A damaged file opens and then fails here: PDFium cannot size a page its page tree counts and does not hold.
                msg = f"Page {index + 1} of the PDF could not be drawn ({exc})."
                raise PdfDocumentUnreadableError(msg) from exc
            # Checked rather than caught: for a page with no area pypdfium2 raises the same ValueError as for a bad
            # scale, which is the step's fault and not the file's.
            if width <= 0 or height <= 0:
                msg = f"Page {index + 1} of the PDF could not be drawn (the page has no area)."
                raise PdfDocumentUnreadableError(msg)
            page_sizes.append((width, height))

        if scale <= 0:
            # Not a scale any page is drawn at: pypdfium2 refuses it when the first page is drawn, as the step's fault.
            return [scale] * nb_pages
        page_scales = [_scale_within(width=width, height=height, scale=scale, max_pixels=limits.max_page_view_pixels) for width, height in page_sizes]
        # Every page is drawn smaller by the same factor, so the page views keep their relative sizes.
        factor = _scale_factor_within(page_sizes=page_sizes, page_scales=page_scales, max_pixels=limits.max_page_views_pixels)
        if factor < 1:
            page_scales = [page_scale * factor for page_scale in page_scales]
        if any(page_scale < scale for page_scale in page_scales):
            log.warning(
                "Page views were drawn below the step's DPI to stay within their pixel limits",
                fields={"page_count": nb_pages, "smaller_page_count": sum(1 for page_scale in page_scales if page_scale < scale)},
            )
        return page_scales

    @staticmethod
    def _render_page_sync(*, pdf_doc: pdfium.PdfDocument, page_index: int, scale: float) -> Image.Image:
        try:
            page = pdf_doc[page_index]
        except pdfium.PdfiumError as exc:
            msg = f"Page {page_index + 1} of the PDF could not be drawn ({exc})."
            raise PdfDocumentUnreadableError(msg) from exc
        try:
            pil_img: Image.Image = page.render(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                scale=scale,  # pyright: ignore[reportArgumentType]
                force_bitmap_format=FPDFBitmap_BGRA,  # always 4-channel
                rev_byteorder=True,  # so we get RGBA
            ).to_pil()
        finally:
            page.close()
        return pil_img  # pyright: ignore[reportUnknownVariableType]

    @staticmethod
    def _encode_page_view_sync(
        *,
        page_view: Image.Image,
        encode_page_view: Callable[[Image.Image], EncodedPageView],
    ) -> EncodedPageView:
        """Encode a page view and free its pixel buffer, before anything awaits what is done with the encoding."""
        try:
            return encode_page_view(page_view)
        finally:
            page_view.close()

    @staticmethod
    def _count_pdf_pages_sync(*, pdf_input: PdfInput) -> int:
        try:
            pdf_doc = pdfium.PdfDocument(pdf_input)
        except pdfium.PdfiumError as exc:
            msg = f"The file could not be opened as a PDF ({exc})."
            raise PdfDocumentUnreadableError(msg) from exc
        try:
            return len(pdf_doc)
        finally:
            pdf_doc.close()

    @staticmethod
    def _open_and_count_pages_sync(*, pdf_input: PdfInput, opened: list[pdfium.PdfDocument]) -> int:
        """Open the document, adding it to `opened` so that the caller closes it whatever follows, and count its pages."""
        pdf_doc = pdfium.PdfDocument(pdf_input)
        opened.append(pdf_doc)
        return len(pdf_doc)

    @staticmethod
    def _extract_page_text_sync(*, pdf_doc: pdfium.PdfDocument, page_index: int, tally: _PageTextTally) -> str:
        tally.ask_for_page()
        started_at = time.monotonic()
        # Closed here even when the page does not load, so that nothing is left to a finalizer outside the PDFium lock.
        pdf_page = pdf_doc[page_index]
        try:
            text_page = pdf_page.get_textpage()
            try:
                nb_characters = cast("int", text_page.count_chars())
                tally.ask_for_page(nb_characters=nb_characters)
                text: str = text_page.get_text_bounded()  # pyright: ignore[reportUnknownMemberType]
            finally:
                text_page.close()
        finally:
            pdf_page.close()
        tally.count_page(nb_characters=nb_characters, seconds=time.monotonic() - started_at)
        return text

    @staticmethod
    def _extract_page_images_sync(
        *,
        pdf_doc: pdfium.PdfDocument,
        page_index: int,
        max_depth: int,
        output_format: ImageFormat | None,
        budget: _EmbeddedImageBudget,
    ) -> list[ExtractedImageFromPage]:
        """Extract the embedded images of one page, until `budget` is full.

        The work policy is asked before the page is loaded, once it is, and as its objects are gone through.

        Raises:
            WorkRefusedError: The work policy refuses the images kept so far and the next one, or the time they took.
        """
        page_images: list[ExtractedImageFromPage] = []
        with budget.reading_page():
            page = pdf_doc[page_index]
            try:
                # Every object is asked for, and not the images alone, so that a page of many others is asked about too.
                for object_index, obj in enumerate(page.get_objects(max_depth=max_depth)):  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType, reportUnknownArgumentType]
                    if budget.is_full:
                        break
                    if object_index % _PAGE_OBJECTS_BETWEEN_QUESTIONS == 0:
                        budget.ask_to_look_further()
                    if not isinstance(obj, PdfImage):
                        continue
                    raw_details = _extract_image_from_pdf_object(image_obj=obj, output_format=output_format, budget=budget)
                    if raw_details is None:
                        continue
                    page_images.append(raw_details)
                    budget.count_kept()
            finally:
                page.close()
        return page_images

    # ---- public async façade -----------------------------------------
    async def render_page_views(
        self,
        pdf_input: PdfInput,
        *,
        dpi: int,
        limits: PdfReadingConfig,
        encode_page_view: Callable[[Image.Image], EncodedPageView],
        store_page_view: Callable[[EncodedPageView], Awaitable[StoredPageView]],
    ) -> list[StoredPageView]:
        """Draw each page of a PDF, encode it and hand the encoding to `store_page_view`, one page at a time.

        The pages are sized before any is drawn, within `limits`. Each page is drawn under the PDFium lock, then encoded
        by `encode_page_view` in a thread outside it, which frees the page's pixel buffer before `store_page_view` is
        awaited, so the process holds at most one page bitmap per document, and none while storing. A cancellation
        waits for the PDFium call under way to end before the lock is released and the document is closed.

        Args:
            pdf_input: PDF file path, bytes, or pathlib.Path
            dpi: The resolution the step asks for; a page larger than `limits` allow at it is drawn smaller
            limits: The pages and pixels the page views may hold
            encode_page_view: Encodes one page view; it runs in a worker thread and must not keep the image
            store_page_view: Stores one encoded page view and returns what stands for it

        Returns:
            What `store_page_view` returned for each page, in page order

        Raises:
            PdfDocumentUnreadableError: The file is not a PDF PDFium opens, or one of its pages cannot be drawn.
            PdfTooManyPagesError: The document has more pages than `limits` draw.
        """
        scale = dpi / PDFIUM2_REFERENCE_DPI
        # Filled by the worker thread as soon as the document is open, so that it is closed even when sizing fails.
        opened: list[pdfium.PdfDocument] = []
        try:
            async with self._pdfium_lock:
                page_scales = await PDFIUM_THREADS.run(
                    self._open_and_plan_page_views_sync, pdf_input=pdf_input, scale=scale, limits=limits, opened=opened
                )
            [pdf_doc] = opened
            stored_page_views: list[StoredPageView] = []
            for page_index, page_scale in enumerate(page_scales):
                async with self._pdfium_lock:
                    page_view = await PDFIUM_THREADS.run(self._render_page_sync, pdf_doc=pdf_doc, page_index=page_index, scale=page_scale)
                encoded_page_view = await PAGE_VIEW_ENCODE_THREADS.run(
                    self._encode_page_view_sync, page_view=page_view, encode_page_view=encode_page_view
                )
                stored_page_views.append(await store_page_view(encoded_page_view))
            return stored_page_views
        finally:
            if opened:
                # Shielded, so that a second cancellation cannot leave the document to a finalizer outside the lock.
                await asyncio.shield(self._close_document(pdf_doc=opened[0]))

    async def _close_document(self, *, pdf_doc: pdfium.PdfDocument) -> None:
        async with self._pdfium_lock:
            await PDFIUM_THREADS.run(pdf_doc.close)

    async def count_pdf_pages(self, *, pdf_input: PdfInput) -> int:
        """The number of pages of a PDF, read without drawing any of them.

        Raises:
            PdfDocumentUnreadableError: PDFium could not open the file as a PDF.
        """
        async with self._pdfium_lock:
            return await PDFIUM_THREADS.run(self._count_pdf_pages_sync, pdf_input=pdf_input)

    async def extract_text_from_pdf_pages(self, pdf_input: PdfInput) -> list[str]:
        """Extract text from all pages of a PDF, one page at a time under the PDFium lock.

        The work policy is asked before each page is read, with the document's pages and the text read so far, and again
        with the page's own characters before its text is taken.

        Raises:
            WorkRefusedError: The work policy refuses the document's pages or their text.
        """
        # Filled by the worker thread as soon as the document is open, so that it is closed even when counting fails.
        opened: list[pdfium.PdfDocument] = []
        try:
            async with self._pdfium_lock:
                nb_pages = await PDFIUM_THREADS.run(self._open_and_count_pages_sync, pdf_input=pdf_input, opened=opened)
            [pdf_doc] = opened
            tally = _PageTextTally(nb_pages=nb_pages)
            texts: list[str] = []
            for page_index in range(nb_pages):
                async with self._pdfium_lock:
                    texts.append(await PDFIUM_THREADS.run(self._extract_page_text_sync, pdf_doc=pdf_doc, page_index=page_index, tally=tally))
            return texts
        finally:
            if opened:
                # Shielded, so that a second cancellation cannot leave the document to a finalizer outside the lock.
                await asyncio.shield(self._close_document(pdf_doc=opened[0]))

    async def render_page_views_from_uri(
        self,
        pdf_uri: str,
        *,
        dpi: int,
        limits: PdfReadingConfig,
        encode_page_view: Callable[[Image.Image], EncodedPageView],
        store_page_view: Callable[[EncodedPageView], Awaitable[StoredPageView]],
    ) -> list[StoredPageView]:
        """Draw, encode and store the page views of the PDF at a URI, as :meth:`render_page_views` does."""
        pdf_input = await _resolve_pdf_uri_to_input(pdf_uri)
        return await self.render_page_views(
            pdf_input=pdf_input,
            dpi=dpi,
            limits=limits,
            encode_page_view=encode_page_view,
            store_page_view=store_page_view,
        )

    async def extract_text_from_pdf_pages_from_uri(self, pdf_uri: str) -> list[str]:
        """Extract text from all pages of a PDF from URI."""
        pdf_input = await _resolve_pdf_uri_to_input(pdf_uri)
        return await self.extract_text_from_pdf_pages(pdf_input=pdf_input)

    async def extract_embedded_images_from_pdf(
        self,
        pdf_input: PdfInput,
        *,
        limits: PdfReadingConfig,
        max_nb_images: int | None,
        max_depth: int = DEFAULT_IMAGE_EXTRACTION_MAX_DEPTH,
        output_format: ImageFormat | None = None,
    ) -> dict[int, list[ExtractedImageFromPage]]:
        """Extract embedded images from the pages of a PDF, in page order, until `max_nb_images` are kept.

        An image that would decode into more pixels than `limits` allow, alone or with those decoded before it, is
        left out without being decoded. The pages are read one at a time under the PDFium lock, and the work policy is asked
        before each, with the images kept and the time taken so far.

        Args:
            pdf_input: PDF file path, bytes, or pathlib.Path
            limits: The pixels the document's images may be decoded into
            max_nb_images: The most images kept, None for no limit
            max_depth: Maximum depth to descend into Form XObjects (default 15)
            output_format: Output format for images, or None to preserve original
                format when possible (JPEG) or default to PNG

        Returns:
            Dictionary mapping page index (1-based) to list of ExtractedImageFromPage, for the pages read before
            extraction stopped

        Raises:
            WorkRefusedError: The work policy refuses the images kept so far and the next one, or the time they took.
        """
        # Filled by the worker thread as soon as the document is open, so that it is closed even when counting fails.
        opened: list[pdfium.PdfDocument] = []
        try:
            async with self._pdfium_lock:
                nb_pages = await PDFIUM_THREADS.run(self._open_and_count_pages_sync, pdf_input=pdf_input, opened=opened)
            [pdf_doc] = opened
            budget = _EmbeddedImageBudget(limits=limits, max_nb_images=max_nb_images)
            all_images: dict[int, list[ExtractedImageFromPage]] = {}
            for page_index in range(nb_pages):
                if budget.is_full:
                    break
                async with self._pdfium_lock:
                    # Use 1-based page index for consistency with other page-related APIs
                    all_images[page_index + 1] = await PDFIUM_THREADS.run(
                        self._extract_page_images_sync,
                        pdf_doc=pdf_doc,
                        page_index=page_index,
                        max_depth=max_depth,
                        output_format=output_format,
                        budget=budget,
                    )
        finally:
            if opened:
                # Shielded, so that a second cancellation cannot leave the document to a finalizer outside the lock.
                await asyncio.shield(self._close_document(pdf_doc=opened[0]))
        if budget.skipped_image_count:
            log.warning(
                "Embedded images past their pixel limits were left out of a PDF extraction",
                fields={"skipped_image_count": budget.skipped_image_count},
            )
        return all_images


pypdfium2_renderer = PyPdfium2Renderer()
