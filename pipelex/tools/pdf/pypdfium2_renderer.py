from __future__ import annotations

import asyncio
import base64
import math
import os
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from typing import TYPE_CHECKING, ParamSpec, TypeVar

import pypdfium2 as pdfium
from PIL import Image

from pipelex import log
from pipelex.cogt.extract.bounding_box import BoundingBox
from pipelex.cogt.extract.extract_output import ExtractedImageFromPage
from pipelex.cogt.extract.extracted_images_tally import ExtractedImagesTally
from pipelex.cogt.image.image_size import ImageSize
from pipelex.config import fetch_max_bytes
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.caller_identity import get_current_caller_identity
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work
from pipelex.tools.misc.async_utils import WorkerThreads, loop_takes_callbacks_from_other_threads
from pipelex.tools.misc.file_fetch_utils import fetch_file_from_url_httpx
from pipelex.tools.misc.image_utils import ImageFormat
from pipelex.tools.pdf.exceptions import PdfDocumentUnreadableError, PdfTooManyPagesError
from pipelex.tools.pdf.pdf_session import (
    DrawnPage,
    EmptyAnswer,
    FoundImage,
    Jpeg2000Pixels,
    LoadedImages,
    LoadedText,
    NextImage,
    PageSizes,
    PdfInput,
    PdfSession,
)
from pipelex.tools.pdf.reading_turns import ReadingTurns
from pipelex.tools.uri.resolved_uri import (
    ResolvedBase64DataUrl,
    ResolvedHttpUrl,
    ResolvedLocalPath,
    ResolvedPipelexStorage,
)
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_resolver import resolve_uri

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Generator

    from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig

PDFIUM2_REFERENCE_DPI = 72
DEFAULT_IMAGE_EXTRACTION_MAX_DEPTH = 15

# PDF filter name for direct JPEG extraction
# Note: JPEG2000 (JPXDecode) could also be extracted directly, but ImageFormat
# doesn't support jp2 output, so JPEG2000 images go through bitmap extraction
FILTER_JPEG = "DCTDecode"
FILTER_JPEG_2000 = "JPXDecode"

# How many objects of a page are gone through between two questions to the work policy.
_PAGE_OBJECTS_BETWEEN_QUESTIONS = 10_000


EncodedPageView = TypeVar("EncodedPageView")
StoredPageView = TypeVar("StoredPageView")
_P = ParamSpec("_P")
_T = TypeVar("_T")

# How many pages are worked on at once, each in the process of its document, the others waiting their turn: one per processor,
# but two at least, so that a caller always leaves one to the others, and four at most, since a page may take a lot of memory.
_PAGE_TURNS = ReadingTurns(max_turns=min(max(os.cpu_count() or 1, 2), 4))
# How many PDFs are open at once. Between two of its pages, as while a page view is stored, a document leaves the turn to
# another one, and its process then usually holds a few tens of megabytes.
_DOCUMENT_TURNS = ReadingTurns(max_turns=2 * _PAGE_TURNS.max_turns)
# A document that waits longer than this for one page view to be stored is closed, and opened again for its next page once it
# is its turn, so that a storage that answers slowly or not at all neither holds up the other PDFs nor keeps a process for each.
_LONGEST_STORING_SECONDS_KEPT_OPEN = 1.0
# Each reading waits for its process in one of these threads, one call at a time.
PDF_READING_THREADS = WorkerThreads(name="pipelex-pdf-reading", max_workers=_DOCUMENT_TURNS.max_turns)
# Encoding a page view to PNG is Pillow's work, done in this process: its `run` waits for a call that has started
# to end before a cancellation goes through.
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

    def ask_for_page(self, *, nb_characters: int = 0, seconds: float = 0.0) -> None:
        """Ask the work policy whether one more page may be read, of `nb_characters` characters once they are known.

        `seconds` is the time already spent on that page.

        Raises:
            WorkRefusedError: The work policy refuses it.
        """
        check_work(
            place=WorkPlace.PDF_TEXT,
            amounts={
                WorkMeasure.ITEMS: self._nb_pages,
                WorkMeasure.CHARACTERS: self._nb_characters + nb_characters,
                WorkMeasure.SECONDS: int(self._seconds + seconds),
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


def _extract_found_image(
    found_image: FoundImage,
    *,
    pdf_session: PdfSession,
    output_format: ImageFormat | None,
    budget: _EmbeddedImageBudget,
) -> ExtractedImageFromPage | None:
    """Extract the image the PDF's reader found last, preferring direct extraction when possible.

    For a JPEG image embedded in a PDF with no other filter, this extracts the original compressed bytes directly
    without decompressing and re-compressing, which is faster, preserves quality and decodes nothing.

    For other images, the reader decodes the bitmap and encodes it with PIL, once the image's size is within `budget`.

    Args:
        found_image: What the reader said of the image
        pdf_session: The PDF being read, whose reader holds the image
        output_format: Desired output format (PNG, JPEG, WEBP), or None to preserve
            the original format when possible (JPEG) or default to PNG
        budget: The pixels the document's images may still be decoded into, and the images kept so far

    Returns:
        ExtractedImageFromPage with the extracted image data and page coordinates, or None when the image would
        decode into more pixels than `budget` allows, or is a JPEG 2000 one with no size to read, which leaves it out

    Raises:
        WorkRefusedError: The work policy refuses the images kept so far and this one.
    """
    # The position on the page (left, bottom, right, top) is in PDF coordinates.
    # PDF uses bottom-left as origin, so we map:
    # - left → top_left_x
    # - top → top_left_y
    # - right → bottom_right_x
    # - bottom → bottom_right_y
    left, bottom, right, top = found_image.position
    bounding_box = BoundingBox.make_from_two_corners(
        top_left_x=left,
        top_left_y=top,
        bottom_right_x=right,
        bottom_right_y=bottom,
    )
    size = ImageSize(width=found_image.width, height=found_image.height)

    # Check if we can extract directly as JPEG:
    # - Image must be JPEG (DCTDecode filter) and nothing else: another filter, such as FlateDecode, would have to be
    #   decompressed to reach the JPEG bytes, which is a decode the image's declared size does not bound
    # - AND output_format is None (preserve original) or explicitly JPEG
    is_plain_jpeg = found_image.filters == [FILTER_JPEG]
    wants_jpeg = output_format is None or output_format.is_jpeg

    if is_plain_jpeg and wants_jpeg:
        # Direct extraction: get the compressed JPEG bytes without decompressing
        budget.ask_for_image()
        _, jpeg_bytes = pdf_session.ask("image_data", answer_type=EmptyAnswer, while_waiting=budget.ask_to_look_further)
        return ExtractedImageFromPage(
            size=size,
            actual_bytes=budget.hold(image_bytes=bytes(jpeg_bytes)),
            image_format=ImageFormat.JPEG,
            bounding_box=bounding_box,
        )

    # Fallback: use bitmap extraction with PIL encoding
    # This is needed when:
    # - The image is not JPEG (raw, PNG, etc.), or is a JPEG behind another filter
    # - A specific non-JPEG output format is requested (e.g., PNG, WEBP)
    # The bitmap is allocated at the size the image declares, and a JPEG 2000 image is decoded first at the size it holds
    # itself, so both are checked before anything is decoded.
    pixels = found_image.width * found_image.height
    # The data is read for the size it holds only once the declared one is within the budget, as it may sit behind another filter.
    if FILTER_JPEG_2000 in found_image.filters and budget.allows(pixels=pixels):
        held, _ = pdf_session.ask("image_jpeg_2000_pixels", answer_type=Jpeg2000Pixels, while_waiting=budget.ask_to_look_further)
        if held.pixels is None:
            budget.leave_out()
            return None
        pixels = max(pixels, held.pixels)
    if not budget.take_decode(pixels=pixels):
        return None
    budget.ask_for_image()
    effective_format = output_format or ImageFormat.PNG
    _, encoded_bytes = pdf_session.ask(
        "image_encoded", answer_type=EmptyAnswer, while_waiting=budget.ask_to_look_further, image_format=effective_format.value.upper()
    )
    return ExtractedImageFromPage(
        size=size,
        actual_bytes=budget.hold(image_bytes=bytes(encoded_bytes)),
        image_format=effective_format,
        bounding_box=bounding_box,
    )


class _PdfReading:
    """A PDF being read, a page or so at a time, by calls made off the event loop."""

    def __init__(self, *, session: PdfSession, caller_id: str | None) -> None:
        self.session = session
        self._caller_id = caller_id

    async def run(self, func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        """Make a blocking call that reads the PDF, in a thread, once it is its turn.

        A cancellation stops the reading, then waits for the call to end, which it does at once in a process of its own.
        """
        async with _PAGE_TURNS.turn(caller_id=self._caller_id):
            return await self._run_now(func, *args, **kwargs)

    async def _run_now(self, func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        call = asyncio.ensure_future(PDF_READING_THREADS.run(func, *args, **kwargs))
        try:
            return await asyncio.shield(call)
        except asyncio.CancelledError:
            self.session.stop()
            while not call.done():
                # A cancellation repeated meanwhile changes nothing.
                with suppress(asyncio.CancelledError):
                    await asyncio.wait({call})
            if not call.cancelled():
                # Read, so that asyncio does not report it as never retrieved.
                call.exception()
            raise


@asynccontextmanager
async def _reading_pdf(
    *, pdf_input: PdfInput, unopened_advice: str | None = None, session: PdfSession | None = None
) -> AsyncGenerator[tuple[_PdfReading, int], None]:
    """Open a PDF for the block, once it is its turn, and give it with how many pages it has.

    Args:
        pdf_input: The PDF.
        unopened_advice: What follows the message that the file is no PDF PDFium opens. None lets PDFium's own error through.
        session: What opens the PDF again after the block, for a caller who then closes it. None closes the PDF with the block.

    Raises:
        FileNotFoundError: The path names no file.
        pdfium.PdfiumError: PDFium could not open it, and no advice is given.
        PdfDocumentUnreadableError: PDFium could not open it, and some is.
    """
    caller_identity = get_current_caller_identity()
    caller_id = caller_identity.user_id if caller_identity is not None else None
    async with _DOCUMENT_TURNS.turn(caller_id=caller_id):
        reading = _PdfReading(session=session or PdfSession(), caller_id=caller_id)
        try:
            try:
                nb_pages = await reading.run(reading.session.open, pdf_input=pdf_input)
            except pdfium.PdfiumError as exc:
                if unopened_advice is None:
                    raise
                msg = f"The file could not be opened as a PDF ({exc}).{unopened_advice}"
                raise PdfDocumentUnreadableError(msg) from exc
            yield reading, nb_pages
        finally:
            # Shielded, so that a second cancellation cannot leave the process and the file behind.
            await asyncio.shield(PDF_READING_THREADS.run(reading.session.close if session is None else reading.session.leave))


class PyPdfium2Renderer:
    """PDF reader built on pypdfium2: page views, text, embedded images and the count of pages.

    • Each PDF is read in a process of its own (`pipelex.tools.pdf.pdf_session`), so a document PDFium cannot survive, or
      that needs more memory than there is, ends that process and not this one. A few pages are worked on at once, those of
      other documents waiting their turn, and a caller who is known leaves one of the turns to the others.

    • Reading waits in worker threads, keeping the event-loop responsive for the rest of your application; a cancelled
      reading is stopped at once.

    • Page views are drawn one at a time: each is encoded and handed to the caller to store before the next one is drawn, so
      a document holds one page's bitmap at most here, and none while its pages are being stored.

    • The page views and the embedded images are sized before anything is drawn or decoded, within the limits of
      `[runtime.pdf_reading]`: a page view is drawn smaller to fit them, a document with too many pages is refused, and an
      embedded image past them is left out.
    """

    # ---- internal blocking helpers -----------------------------------
    @staticmethod
    def _plan_page_views_sync(*, pdf_session: PdfSession, nb_pages: int, scale: float, limits: PdfReadingConfig) -> list[float]:
        """The scale each page of the document is drawn at, within the limits, checked before any page is drawn.

        The pages' sizes are read from the page tree, without loading the pages, which only drawing them does.

        Raises:
            PdfTooManyPagesError: The document has more pages than `limits.max_page_views_pages`, or than the
                `limits.max_page_views_pixels` pixels of its page views can give one pixel each.
            PdfDocumentUnreadableError: A page's size cannot be read, or the page has no area.
        """
        max_pages = min(limits.max_page_views_pages, limits.max_page_views_pixels)
        if nb_pages > max_pages:
            msg = (
                f"The PDF has {nb_pages} pages, more than the {max_pages} pages whose page views are drawn "
                "([runtime.pdf_reading] max_page_views_pages and max_page_views_pixels): split it into documents with fewer pages."
            )
            raise PdfTooManyPagesError(msg, limit=max_pages, size=nb_pages)
        page_sizes, _ = pdf_session.ask("page_sizes", answer_type=PageSizes)
        for index, (width, height) in enumerate(page_sizes.page_sizes):
            # Checked rather than caught: for a page with no area pypdfium2 raises the same ValueError as for a bad
            # scale, which is the step's fault and not the file's.
            if width <= 0 or height <= 0:
                msg = f"Page {index + 1} of the PDF could not be drawn (the page has no area)."
                raise PdfDocumentUnreadableError(msg)
        if page_sizes.unreadable is not None:
            # A damaged file opens and then fails here: PDFium cannot size a page its page tree counts and does not hold.
            msg = f"Page {len(page_sizes.page_sizes) + 1} of the PDF could not be drawn ({page_sizes.unreadable})."
            raise PdfDocumentUnreadableError(msg)

        if scale <= 0:
            # Not a scale any page is drawn at: pypdfium2 refuses it when the first page is drawn, as the step's fault.
            return [scale] * nb_pages
        sizes = page_sizes.page_sizes
        page_scales = [_scale_within(width=width, height=height, scale=scale, max_pixels=limits.max_page_view_pixels) for width, height in sizes]
        # Every page is drawn smaller by the same factor, so the page views keep their relative sizes.
        factor = _scale_factor_within(page_sizes=sizes, page_scales=page_scales, max_pixels=limits.max_page_views_pixels)
        if factor < 1:
            page_scales = [page_scale * factor for page_scale in page_scales]
        if any(page_scale < scale for page_scale in page_scales):
            log.warning(
                "Page views were drawn below the step's DPI to stay within their pixel limits",
                fields={"page_count": nb_pages, "smaller_page_count": sum(1 for page_scale in page_scales if page_scale < scale)},
            )
        return page_scales

    @staticmethod
    def _render_page_sync(*, pdf_session: PdfSession, page_index: int, scale: float) -> Image.Image:
        try:
            drawn, pixels = pdf_session.ask("draw_page", answer_type=DrawnPage, page_index=page_index, scale=scale)
        except pdfium.PdfiumError as exc:
            msg = f"Page {page_index + 1} of the PDF could not be drawn ({exc})."
            raise PdfDocumentUnreadableError(msg) from exc
        # The image reads the pixels where they are, without a copy of them.
        size = (drawn.width, drawn.height)
        return Image.frombuffer("RGBA", size, pixels, "raw", "RGBA", 0, 1)  # type: ignore[arg-type,unused-ignore] # pyright: ignore[reportArgumentType] - any buffer will do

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
    def _extract_page_text_sync(*, pdf_session: PdfSession, page_index: int, tally: _PageTextTally) -> str:
        tally.ask_for_page()
        started_at = time.monotonic()

        nb_characters = 0

        def ask_to_wait() -> None:
            tally.ask_for_page(nb_characters=nb_characters, seconds=time.monotonic() - started_at)

        loaded, _ = pdf_session.ask("load_text", answer_type=LoadedText, while_waiting=ask_to_wait, page_index=page_index)
        nb_characters = loaded.nb_characters
        tally.ask_for_page(nb_characters=nb_characters)
        _, text = pdf_session.ask("take_text", answer_type=EmptyAnswer, while_waiting=ask_to_wait)
        tally.count_page(nb_characters=nb_characters, seconds=time.monotonic() - started_at)
        return bytes(text).decode("utf-8", errors="surrogatepass")

    @staticmethod
    def _extract_page_images_sync(
        *,
        pdf_session: PdfSession,
        page_index: int,
        max_depth: int,
        output_format: ImageFormat | None,
        budget: _EmbeddedImageBudget,
    ) -> list[ExtractedImageFromPage]:
        """Extract the embedded images of one page, until `budget` is full.

        The work policy is asked before the page is loaded, once it is, as its objects are gone through, and each second that
        one of these takes.

        Raises:
            WorkRefusedError: The work policy refuses the images kept so far and the next one, or the time they took.
        """
        page_images: list[ExtractedImageFromPage] = []
        with budget.reading_page():
            loaded, _ = pdf_session.ask(
                "load_images", answer_type=LoadedImages, while_waiting=budget.ask_to_look_further, page_index=page_index, max_depth=max_depth
            )
            is_over = loaded.is_over
            nb_objects_to_question = 0
            # Every object is gone through, and not the images alone, so that a page of many others is asked about too.
            while not is_over and not budget.is_full:
                if nb_objects_to_question == 0:
                    budget.ask_to_look_further()
                    nb_objects_to_question = _PAGE_OBJECTS_BETWEEN_QUESTIONS
                found, _ = pdf_session.ask(
                    "next_image", answer_type=NextImage, while_waiting=budget.ask_to_look_further, max_objects=nb_objects_to_question
                )
                is_over = found.is_over
                nb_objects_to_question -= found.nb_objects
                if found.image is None:
                    continue
                raw_details = _extract_found_image(found.image, pdf_session=pdf_session, output_format=output_format, budget=budget)
                if raw_details is None:
                    continue
                page_images.append(raw_details)
                budget.count_kept()
            pdf_session.ask("leave_page", answer_type=EmptyAnswer)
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

        The pages are sized before any is drawn, within `limits`. Each page is drawn by the PDF's own process, then encoded
        by `encode_page_view` in a thread of this one, which frees the page's pixel buffer before `store_page_view` is
        awaited, so this process holds at most one page bitmap per document, and none while storing. A document whose page
        view is slow to be stored is closed meanwhile. A cancellation stops the page being drawn, or the storing.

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
            WorkRefusedError: Reading the document needed more memory than the installed plugin allows.
            ProcessOutOfMemoryError: Memory ran out.
        """
        scale = dpi / PDFIUM2_REFERENCE_DPI
        # A loop that takes no callbacks from other threads takes no turns either, so nothing is gained there by closing the PDF.
        may_close = loop_takes_callbacks_from_other_threads(loop=asyncio.get_running_loop())
        page_scales: list[float] | None = None
        stored_page_views: list[StoredPageView] = []
        storing: asyncio.Future[StoredPageView] | None = None
        # The same from one opening to the next, so that every page is of the document whose pages were sized.
        session = PdfSession()
        try:
            while page_scales is None or len(stored_page_views) < len(page_scales):
                async with _reading_pdf(pdf_input=pdf_input, unopened_advice=" Page views are drawn from a PDF.", session=session) as (
                    reading,
                    nb_pages,
                ):
                    if page_scales is None:
                        page_scales = await reading.run(
                            self._plan_page_views_sync, pdf_session=reading.session, nb_pages=nb_pages, scale=scale, limits=limits
                        )
                    for page_index in range(len(stored_page_views), len(page_scales)):
                        page_view = await reading.run(
                            self._render_page_sync, pdf_session=reading.session, page_index=page_index, scale=page_scales[page_index]
                        )
                        encoded_page_view = await PAGE_VIEW_ENCODE_THREADS.run(
                            self._encode_page_view_sync, page_view=page_view, encode_page_view=encode_page_view
                        )
                        storing = asyncio.ensure_future(store_page_view(encoded_page_view))
                        await asyncio.wait({storing}, timeout=_LONGEST_STORING_SECONDS_KEPT_OPEN if may_close else None)
                        if not storing.done():
                            break
                        stored_page_views.append(storing.result())
                if storing is not None and len(stored_page_views) < len(page_scales):
                    stored_page_views.append(await storing)
            return stored_page_views
        finally:
            try:
                if storing is not None:
                    # Still under way when the rendering is given up: it ends before this does.
                    storing.cancel()
                    await asyncio.gather(storing, return_exceptions=True)
            finally:
                await asyncio.shield(PDF_READING_THREADS.run(session.close))

    async def count_pdf_pages(self, *, pdf_input: PdfInput) -> int:
        """The number of pages of a PDF, read without drawing any of them.

        Raises:
            PdfDocumentUnreadableError: PDFium could not open the file as a PDF.
        """
        async with _reading_pdf(pdf_input=pdf_input, unopened_advice="") as (_, nb_pages):
            return nb_pages

    async def extract_text_from_pdf_pages(self, pdf_input: PdfInput) -> list[str]:
        """Extract text from all pages of a PDF, one page at a time, in a process of its own.

        The work policy is asked before each page is read, with the document's pages and the text read so far, again
        with the page's own characters before its text is taken, and each second the page takes.

        Raises:
            WorkRefusedError: The work policy refuses the document's pages, their text or their time, or reading them needed
                more memory than the installed plugin allows.
            PdfReadingStoppedError: The document ended the process reading it.
            ProcessOutOfMemoryError: Memory ran out.
        """
        async with _reading_pdf(pdf_input=pdf_input) as (reading, nb_pages):
            tally = _PageTextTally(nb_pages=nb_pages)
            return [
                await reading.run(self._extract_page_text_sync, pdf_session=reading.session, page_index=page_index, tally=tally)
                for page_index in range(nb_pages)
            ]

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
        left out without being decoded. The pages are read one at a time in a process of their own, and the work policy is
        asked before each, with the images kept and the time taken so far, and each second it takes.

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
            WorkRefusedError: The work policy refuses the images kept so far and the next one, or the time they took, or
                reading the document needed more memory than the installed plugin allows.
            PdfReadingStoppedError: The document ended the process reading it.
            ProcessOutOfMemoryError: Memory ran out.
        """
        budget = _EmbeddedImageBudget(limits=limits, max_nb_images=max_nb_images)
        all_images: dict[int, list[ExtractedImageFromPage]] = {}
        async with _reading_pdf(pdf_input=pdf_input) as (reading, nb_pages):
            for page_index in range(nb_pages):
                if budget.is_full:
                    break
                # Use 1-based page index for consistency with other page-related APIs
                all_images[page_index + 1] = await reading.run(
                    self._extract_page_images_sync,
                    pdf_session=reading.session,
                    page_index=page_index,
                    max_depth=max_depth,
                    output_format=output_format,
                    budget=budget,
                )
        if budget.skipped_image_count:
            log.warning(
                "Embedded images past their pixel limits were left out of a PDF extraction",
                fields={"skipped_image_count": budget.skipped_image_count},
            )
        return all_images


pypdfium2_renderer = PyPdfium2Renderer()
