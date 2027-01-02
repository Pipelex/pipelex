"""The built-in PDF engine: it prints the layout tree of a `PipeDocGen` step with no template, on ReportLab.

It writes the tree as ReportLab flowables on A4 portrait pages:

- the document's title at the top, and the title of the render job in a running header on every page, with
  "Page N of M" in the footer, which is why the document is built twice, the first pass counting the pages;
- a field grid as a two-column table of bold labels and their values;
- a table block as a table whose header row repeats on every page, its cells wrapping, its columns fitted to the
  page, and its numeric columns aligned right;
- a section as a heading whose size follows its level, then its own blocks;
- paragraphs as they are, Markdown through its converter (`markdown_flowables`), and an image from the bytes the
  render's resources read, scaled to the page with its caption under it.

Before the build, and so before the lock below, the engine does the work whose cost grows with the run's data, once for
both passes: it reads each image once, whatever number of times the document prints it, refuses one whose header
declares more pixels than `[runtime.doc_gen_limits]` allow, and a document whose images declare more in all, before
decoding it, and decodes each in full, so a file that is not an image is refused there. It counts the bytes decoding
and scaling an image take, from the bytes a pixel of its mode takes, and holds them from one budget for the process
while it decodes, so the images of prints running at once wait their turn rather than add up (`IMAGE_DECODE_MEMORY`);
an image taking more than the budget decodes alone, and one taking more than twice the budget is refused. And it parses
each Markdown text once, under one allowance for the render (`MarkdownAllowance`), which counts what the texts print as
well as what they hold.

A value is written as text, and a column found numeric, by the contract's rules (`layout_display.py`), which every
engine shares, so a document reads the same whichever engine printed it.

Every text is escaped before it enters ReportLab's paragraph markup, so a value prints as written. The engine
fetches nothing itself: an image is read through `RenderResources`, which applies the run's read scope, and a
Markdown image is not read at all. It is the worker of the `reportlab-pdf` model, made for each print; it registers
its bundled fonts once per process (`pdf_elements`) and builds its styles once, and it keeps nothing of one render
into the next, so renders on any thread do not meet.

The pass that counts the pages draws no image, since the size each prints at is known, so each image is made ready for
the document once, between the two passes (`_EmbeddedImages`): one whose longer side passes the limit is scaled down
to it, a tile at a time, and its pixels are compressed, and only what the document stores of it is kept. Until then a
render keeps the files of its images and never their scaled copies, which can be hundreds of times larger. The bytes
the document's images take in it are counted as they are made ready, and a document whose images take more than
`_EmbeddedImages` allows is refused.

What a document stores of its images can still be large, so one document at a time in a process makes its images ready
and is printed with them (`_IMAGES_LOCK`), except one whose images are all small, which waits for no other's. And what a
pass built is let go of as it ends, printed or failed, before the next document takes its turn: ReportLab's objects refer
to one another, and would otherwise stay until Python's cyclic collector ran.

Each pass is built under a second lock, one at a time in a process (`_BUILD_LOCK`): ReportLab subsets a registered
TrueType font through a cursor the font keeps on its file, so two documents saved at once corrupt each other's fonts.
That costs no throughput, since a pass is pure Python and would hold the interpreter lock anyway, and the images are
read, decoded, scaled and compressed outside it, so a document's images do not hold up the renders of others. The
build lock and the decode budget are taken inside the images lock or alone, and nothing is taken inside either, so
renders cannot wait for each other in a circle. The print stage reads a layout's images on its event loop before it
hands the render to its thread, so the reads the engine makes return what was already read.
"""

import hashlib
import io
import math
import struct
import threading
import zlib
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from functools import cache
from typing import Any, NamedTuple

from markdown_it.tree import SyntaxTreeNode
from PIL import Image as PilImage
from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.lib.units import mm  # type: ignore[import-untyped]
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
from reportlab.pdfbase import pdfmetrics, pdfutils  # type: ignore[import-untyped]
from reportlab.pdfbase.pdfdoc import PDFError, PDFImageXObject, PDFObjectReference  # type: ignore[import-untyped]
from reportlab.platypus import BaseDocTemplate, Flowable, Frame, Image, KeepTogether, PageTemplate, Spacer  # type: ignore[import-untyped]
from reportlab.platypus.doctemplate import LayoutError  # type: ignore[import-untyped]
from typing_extensions import override

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.exceptions import DocGenRenderError, MarkdownFormattingBudgetError
from pipelex.cogt.doc_gen.layout_display import display_scalar, is_numeric_column
from pipelex.cogt.doc_gen.layout_image_pixels import (
    IMAGE_DECODE_MEMORY,
    LayoutImagePixels,
    decoded_bytes_per_pixel,
    decoding_bytes,
    image_too_large_error,
    jpeg_coefficient_bytes,
    png_line_bytes,
)
from pipelex.cogt.doc_gen.layout_tree import (
    FieldGridBlock,
    ImageBlock,
    LayoutBlock,
    LayoutDocument,
    MarkdownBlock,
    ParagraphsBlock,
    SectionBlock,
    TableBlock,
)
from pipelex.cogt.doc_gen.render_job import RenderedDocument, RenderJob, RenderResources
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.config import doc_gen_limits
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.providers.reportlab.flowing_text import FlowingParagraph
from pipelex.providers.reportlab.markdown_flowables import markdown_nodes_to_flowables
from pipelex.providers.reportlab.pdf_elements import (
    MUTED_COLOR,
    RULE_COLOR,
    SANS_BOLD_FONT,
    SANS_FONT,
    CellText,
    PdfStyles,
    TableCell,
    build_pdf_styles,
    data_table,
    escape_text,
    field_grid_table,
    fit_column_widths,
    heading_break,
    measure_column,
    register_bundled_fonts,
    text_cell,
)
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.tools.markdown.exceptions import MarkdownTooLargeError
from pipelex.tools.markdown.markdown_parser import MarkdownAllowance, ParsedMarkdown, markdown_syntax_tree
from pipelex.tools.misc.image_utils import OPENED_IMAGE_FORMATS, jpeg_first_scan_components, without_png_side_data, without_repeated_exif

PAGE_WIDTH, PAGE_HEIGHT = A4
LEFT_MARGIN = RIGHT_MARGIN = 18 * mm
TOP_MARGIN = 22 * mm
BOTTOM_MARGIN = 20 * mm
FRAME_WIDTH = PAGE_WIDTH - LEFT_MARGIN - RIGHT_MARGIN
FRAME_HEIGHT = PAGE_HEIGHT - TOP_MARGIN - BOTTOM_MARGIN

# An image is printed at 96 pixels to the inch unless that is wider than the frame or taller than this share of it.
_IMAGE_POINTS_PER_PIXEL = 72 / 96
_IMAGE_MAX_HEIGHT = FRAME_HEIGHT * 0.6
_IMAGE_SPACE_BEFORE = 6.0

# A field grid's label column takes the width of its widest label, up to this share of the frame.
_GRID_LABEL_MAX_SHARE = 0.4

_RUNNING_TEXT_FONT_SIZE = 8.0
_HEADER_BASELINE = PAGE_HEIGHT - 12 * mm
_FOOTER_BASELINE = 10 * mm

_PDF_CREATOR = "Pipelex"

# An image scaled down is stored as a PNG at this zlib level, which favours speed: the build compresses it again.
_SCALED_PNG_COMPRESS_LEVEL = 1
# The formats Pillow opens a JPEG as: one holding several pictures, as some cameras and phones write, is an MPO, of which
# the first picture is printed.
_JPEG_FORMATS = frozenset({"JPEG", "MPO"})
# A JPEG scaled down stays a JPEG, at this quality.
_SCALED_JPEG_QUALITY = 90
# The modes an image is scaled in as it is; any other is converted first, to RGBA when it may be transparent.
_SCALABLE_MODES = frozenset({"L", "LA", "RGB", "RGBA"})
# An image is scaled with this filter, which reaches this many pixels of the scaled image on either side of a pixel,
# one tile of the scaled image at a time, the work of a tile held to about this many bytes.
_SCALING_FILTER = PilImage.Resampling.BICUBIC
_SCALING_FILTER_SUPPORT = 2.0
_SCALING_TILE_BYTES = 16 * 1024 * 1024
# Pillow keeps the weights of its filter as 8-byte floats, for each pixel of a tile along each side.
_SCALING_WEIGHT_BYTES = 8
# An image whose decoding takes more than the process's budget for the images decoded at once decodes alone, up to
# this many times the budget.
_DECODE_ALONE_BUDGETS = 2
# ReportLab saves a document by holding the bytes of its images this many times: as it made them, as the parts of the
# file, and joined into the file.
_SAVING_COPIES = 3
_MARKDOWN_CONVERSION = "converting a Markdown text to print it"

# A document whose images have no more pixels than this in all, 16 MiB once decoded, is printed beside any other.
_SMALL_IMAGES_PIXELS = 4 * 1024 * 1024

_BUILD_LOCK = threading.Lock()
_IMAGES_LOCK = threading.Lock()


@cache
def _pdf_styles() -> PdfStyles:
    """The engine's paragraph and table styles, built once per process, after the fonts they name are registered."""
    register_bundled_fonts()
    return build_pdf_styles()


class ReportlabPdfWorker(DocGenWorkerAbstract):
    """The worker of `reportlab-pdf`, the engine that prints a `pdf` from the layout tree.

    Made for each print by its plugin's factory; `render` keeps its state in objects of its own call, so concurrent
    renders do not meet.
    """

    def __init__(self, *, inference_model: InferenceModelSpec, reporting_delegate: ReportingProtocol | None = None):
        super().__init__(inference_model=inference_model, reporting_delegate=reporting_delegate)
        self._styles = _pdf_styles()

    @override
    def render(self, *, job: RenderJob, resources: RenderResources) -> RenderedDocument:
        """Print a render job's layout tree as a PDF.

        Raises:
            DocGenRenderError: the job is not a PDF from the layout, an image cannot be read as one, or something in
                the document cannot be laid out on an A4 page.
            UriReadRefusedError: the run's read scope does not allow an image the document names.
        """
        layout = _layout_of_pdf_job(job=job)
        limits = doc_gen_limits()
        images = _RenderImages(resources=resources, limits=limits)
        images.preload(layout=layout)
        markdown = _ParsedMarkdown(limits=limits)
        markdown.preload(layout=layout)
        with _BUILD_LOCK:
            page_count = self._build(job=job, layout=layout, images=images, markdown=markdown, page_count=None, embedded_images=None).page_count
        with nullcontext() if images.are_small else _IMAGES_LOCK:
            embedded_images = _EmbeddedImages(limits=limits)
            try:
                embedded_images.make_ready(images=images.loaded)
                with _BUILD_LOCK:
                    printing_pass = self._build(
                        job=job, layout=layout, images=images, markdown=markdown, page_count=page_count, embedded_images=embedded_images
                    )
            finally:
                # Before another document makes its images ready, so the images of two are never held at once.
                embedded_images.release()
        return RenderedDocument(data=printing_pass.data)

    def _build(
        self,
        *,
        job: RenderJob,
        layout: LayoutDocument,
        images: "_RenderImages",
        markdown: "_ParsedMarkdown",
        page_count: int | None,
        embedded_images: "_EmbeddedImages | None",
    ) -> "_BuiltPass":
        origins: dict[int, str] = {}
        story = _LayoutWriter(styles=self._styles, images=images, markdown=markdown, origins=origins, embedded_images=embedded_images).document(
            layout=layout
        )
        pdf_file = _PdfFile()
        doc_template = _PagedDocTemplate(pdf_file=pdf_file, title=job.title, page_count=page_count, origins=origins)
        try:
            doc_template.build(story)
        except LayoutError as exc:
            where = doc_template.last_origin or "an element of the document"
            msg = (
                f"The PDF engine cannot print '{job.filename}': {where} does not fit on an A4 page, "
                "as part of it is taller than a page and cannot be split across pages."
            )
            raise (
                DocGenRenderError(msg)
                .with_error_code(PipelexErrorCode.DOCGEN_CONTENT_UNPRINTABLE)
                .with_params(reason="too_tall_for_page", element=where)
            ) from exc
        else:
            return _BuiltPass(data=pdf_file.data, page_count=doc_template.page)
        finally:
            doc_template.release()
            pdf_file.release()


def _layout_of_pdf_job(*, job: RenderJob) -> LayoutDocument:
    """The layout tree of a job this engine prints, which is a PDF from the layout: its model declares no other."""
    refusal = f"The built-in PDF engine prints a pdf from the auto-layout of its inputs, not {job.format.with_article} {job.source.desc}."
    match job.format:
        case DocGenFormat.PDF:
            pass
        case DocGenFormat.XLSX | DocGenFormat.DOCX | DocGenFormat.PPTX:
            raise DocGenRenderError(refusal)
    match job.source:
        case DocGenSource.LAYOUT:
            pass
        case DocGenSource.HTML | DocGenSource.TEMPLATE_FILE:
            raise DocGenRenderError(refusal)
    if job.layout is None:
        raise DocGenRenderError(refusal)
    return job.layout


def _empty(*, made: object) -> None:
    """Let go of all an object of ReportLab's refers to, once nothing uses it, so the objects that refer to one another go too."""
    attributes: dict[str, Any] = vars(made)
    attributes.clear()


class _PdfFile(io.BytesIO):
    """The file a build pass writes its document to, which keeps the bytes ReportLab hands it without copying them."""

    def __init__(self) -> None:
        super().__init__()
        self.data = b""

    @override
    def write(self, data: Any, /) -> int:
        # ReportLab writes the whole document at once.
        self.data = self.data + data if self.data else data
        return len(data)

    def release(self) -> None:
        """Let go of the document, which whoever took `data` then holds alone."""
        self.data = b""


class _BuiltPass(NamedTuple):
    data: bytes
    page_count: int


class _LoadedImage(NamedTuple):
    """An image the engine has checked: its file, what identifies it, the size it declares, and the first place it prints."""

    data: bytes
    digest: str
    position: str
    width_px: int
    height_px: int


class _RenderImages:
    """The images of one render, each read once through the render's resources, and kept for both build passes.

    An image is read once whatever number of times the document prints it, and is named after the first place it
    prints, counted in document order, the order `LayoutDocument.image_urls` and the writer both follow: "image 2 of the
    document". The pixels its file declares are counted, once per image, against the document's budget.
    """

    def __init__(self, *, resources: RenderResources, limits: DocGenLimitsConfig):
        self._resources = resources
        self._limits = limits
        self._images: dict[str, _LoadedImage] = {}
        self._pixels = LayoutImagePixels(limits=limits)

    def preload(self, *, layout: LayoutDocument) -> None:
        """Read every image of the layout, before the build takes its lock."""
        for number, url in enumerate(layout.image_urls(), start=1):
            if url not in self._images:
                self._load(url=url, position=f"image {number} of the document")

    def get(self, *, url: str, position: str) -> _LoadedImage:
        loaded = self._images.get(url)
        if loaded is None:
            loaded = self._load(url=url, position=position)
        return loaded

    @property
    def loaded(self) -> Iterable[_LoadedImage]:
        """The images, in the order of the first place each prints."""
        return self._images.values()

    @property
    def are_small(self) -> bool:
        return sum(image.width_px * image.height_px for image in self.loaded) <= _SMALL_IMAGES_PIXELS

    def _load(self, *, url: str, position: str) -> _LoadedImage:
        # The media type goes unread: Pillow identifies the image from its bytes, whatever its source declared.
        resource = self._resources.load(uri=url, position=position)
        loaded = _decode_image(data=resource.data, position=position, limits=self._limits, pixels=self._pixels)
        self._images[url] = loaded
        return loaded


def _decode_image(*, data: bytes, position: str, limits: DocGenLimitsConfig, pixels: LayoutImagePixels) -> _LoadedImage:
    """Decode an image fully, so a file that is not an image, or a truncated one, fails here and names its position.

    A PNG, JPEG, GIF or WebP image is one it reads, and a file in any other format is not.

    Its size is read from its header first, and an image past the limits is refused before it is decoded. The decoded
    pixels are dropped: the file is what the render keeps, and `_embedded_image_bytes` decodes it again for the document.
    """
    data = without_png_side_data(data=without_repeated_exif(data=data))
    try:
        with PilImage.open(io.BytesIO(data), formats=OPENED_IMAGE_FORMATS) as pil_image:
            width_px, height_px = pil_image.size
            pixels.charge(width_px=width_px, height_px=height_px, position=position)
            decoding = _ImageDecoding.of(pil_image=pil_image, data=data, limits=limits, position=position)
            with decoding.held():
                try:
                    pil_image.load()
                finally:
                    # The decoded pixels are released before the bytes they held are, a failed decode's included.
                    pil_image.close()
    except (PilImage.DecompressionBombError, PilImage.DecompressionBombWarning) as exc:
        # Pillow's own bound, past ours unless the deployment raised ours: the warning is an error where the process escalates warnings.
        raise image_too_large_error(position=position, detail="it has more pixels than the image library decodes") from exc
    except (OSError, ValueError, SyntaxError) as exc:
        msg = f"The PDF engine cannot print {position}: its file is not a PNG, JPEG, GIF or WebP image it can read."
        raise (
            DocGenRenderError(msg)
            .with_error_code(PipelexErrorCode.DOCGEN_CONTENT_UNPRINTABLE)
            .with_params(reason="image_unreadable", element=position)
        ) from exc
    return _LoadedImage(data=data, digest=hashlib.sha256(data).hexdigest(), position=position, width_px=width_px, height_px=height_px)


def _decode_memory_budget(*, limits: DocGenLimitsConfig) -> int:
    """The bytes the images decoded at once in this process may hold together.

    It is what the largest image the pixel limits admit takes in an ordinary colour mode: a square PNG of
    `max_image_pixels` pixels in RGB or RGBA, which Pillow keeps at four bytes a pixel, with what scaling any image
    down to `max_image_side_pixels` may hold beside it, a tile and the scaled image twice. So such images decode one at
    a time, and smaller ones beside each other.
    """
    side_px = math.isqrt(limits.max_image_pixels - 1) + 1
    # An 8-bit RGBA line: four bytes a pixel and its filter byte.
    rgba_line_bytes = side_px * decoded_bytes_per_pixel(mode="RGBA") + 1
    nb_bytes = decoding_bytes(width_px=side_px, height_px=side_px, mode="RGBA", image_format="PNG", file_line_bytes=rgba_line_bytes)
    scaled_pixels = min(limits.max_image_side_pixels**2, limits.max_image_pixels)
    return nb_bytes + _SCALING_TILE_BYTES + 2 * scaled_pixels * decoded_bytes_per_pixel(mode="RGBA")


class _ImageDecoding(NamedTuple):
    """What decoding an image takes: the scaling it needs, if any, and the bytes its decoding and scaling hold."""

    scaling: "_ImageScaling | None"
    nb_bytes: int
    budget: int

    @classmethod
    def of(cls, *, pil_image: PilImage.Image, data: bytes, limits: DocGenLimitsConfig, position: str) -> "_ImageDecoding":
        """Count, before the image is decoded, the bytes decoding it takes, in the mode it decodes to, and those its scaling takes.

        A JPEG to scale is set to decode at a fraction of its size when that is still at least the size it is scaled to.

        Raises:
            DocGenRenderError: decoding the image would take more than twice the budget (`image_too_large`).
        """
        max_side = limits.max_image_side_pixels
        is_jpeg = pil_image.format in _JPEG_FORMATS
        nb_bytes = 0
        if is_jpeg and _holds_coefficients(pil_image=pil_image, data=data):
            # Held at the file's full size, before a draft makes it decode smaller.
            nb_bytes += jpeg_coefficient_bytes(width_px=pil_image.size[0], height_px=pil_image.size[1], mode=pil_image.mode)
        scaling: _ImageScaling | None = None
        if max(pil_image.size) > max_side:
            if is_jpeg:
                pil_image.draft("RGB", (max_side, max_side))
            scaling = _ImageScaling.of(
                source_size=pil_image.size, source_mode=pil_image.mode, mode=_scaling_mode(pil_image=pil_image), max_side=max_side
            )
        width_px, height_px = pil_image.size
        file_line_bytes = png_line_bytes(data=data) if pil_image.format == "PNG" else None
        nb_bytes += decoding_bytes(
            width_px=width_px, height_px=height_px, mode=pil_image.mode, image_format=pil_image.format, file_line_bytes=file_line_bytes
        )
        if scaling is not None:
            nb_bytes += scaling.working_bytes
        budget = _decode_memory_budget(limits=limits)
        max_bytes = _DECODE_ALONE_BUDGETS * budget
        if nb_bytes > max_bytes:
            detail = (
                f"decoding it would take about {_mebibytes(nb_bytes=nb_bytes, rounding=math.ceil)} MiB, more than the "
                f"{_mebibytes(nb_bytes=max_bytes, rounding=math.floor)} MiB an image may take to decode"
            )
            raise image_too_large_error(position=position, detail=detail)
        return cls(scaling=scaling, nb_bytes=nb_bytes, budget=budget)

    def held(self) -> AbstractContextManager[None]:
        """Hold the bytes from the process's budget, waiting while other images hold too many; an image past the budget decodes alone."""
        return IMAGE_DECODE_MEMORY.held(nb_bytes=self.nb_bytes, budget=self.budget)


def _embedded_image_bytes(*, data: bytes, limits: DocGenLimitsConfig, position: str) -> bytes:
    """The bytes the document embeds for an image `_decode_image` has checked: the file's own, or, past the longest side, the image scaled to it."""
    with PilImage.open(io.BytesIO(data), formats=OPENED_IMAGE_FORMATS) as pil_image:
        if max(pil_image.size) <= limits.max_image_side_pixels:
            return data
        is_jpeg = pil_image.format in _JPEG_FORMATS
        decoding = _ImageDecoding.of(pil_image=pil_image, data=data, limits=limits, position=position)
        if decoding.scaling is None:
            return data
        with decoding.held():
            try:
                pil_image.load()
                scaled = decoding.scaling.scaled(pil_image=pil_image)
            finally:
                # The decoded pixels are released before the bytes they held are, a failed decode's included.
                pil_image.close()
            buffer = io.BytesIO()
            if is_jpeg and scaled.mode in {"L", "RGB"}:
                scaled.save(buffer, format="JPEG", quality=_SCALED_JPEG_QUALITY)
            else:
                scaled.save(buffer, format="PNG", compress_level=_SCALED_PNG_COMPRESS_LEVEL)
            del scaled
            return buffer.getvalue()


def _holds_coefficients(*, pil_image: PilImage.Image, data: bytes) -> bool:
    """Whether decoding a JPEG holds the coefficients of the whole image: it is progressive, or its components come in several scans.

    libjpeg decides it as it starts to decode, from the file's first scan, which holds every component when it is the only one.
    """
    if pil_image.info.get("progressive"):
        return True
    nb_components = jpeg_first_scan_components(data=data)
    return nb_components is not None and nb_components < PilImage.getmodebands(pil_image.mode)


def _mebibytes(*, nb_bytes: int, rounding: Callable[[float], int]) -> str:
    return f"{rounding(nb_bytes / (1024 * 1024)):,}"


def _scaling_mode(*, pil_image: PilImage.Image) -> str:
    """The mode an image is scaled in: its own when Pillow scales it as it is, otherwise RGBA when it may be transparent."""
    if pil_image.mode in _SCALABLE_MODES:
        return pil_image.mode
    if "A" in pil_image.mode or "transparency" in pil_image.info:
        return "RGBA"
    if pil_image.mode == "1":
        # A bilevel image is scaled as grey, which keeps its look at a third of the size of colour.
        return "L"
    return "RGB"


class _ScalingAxis(NamedTuple):
    """One side of an image scaled down: its pixels before and after, and the part of the source a run of scaled pixels draws on."""

    source_px: int
    scaled_px: int

    @property
    def ratio(self) -> float:
        return self.source_px / self.scaled_px

    @property
    def support(self) -> float:
        """How far, in source pixels, the filter reaches on either side of a scaled pixel's centre."""
        return _SCALING_FILTER_SUPPORT * max(self.ratio, 1.0)

    def reach(self, *, start: int, end: int) -> tuple[int, int]:
        """The source pixels the scaled pixels from `start` to `end` draw on, with a pixel to spare on either side."""
        first = max(0, math.floor(start * self.ratio - self.support) - 1)
        last = min(self.source_px, math.ceil(end * self.ratio + self.support) + 1)
        return first, last

    def reach_length(self, *, nb_scaled: int) -> int:
        """The most source pixels a run of `nb_scaled` scaled pixels draws on."""
        return min(self.source_px, math.ceil(nb_scaled * self.ratio + 2 * self.support) + 3)

    def weights(self, *, nb_scaled: int) -> int:
        """How many filter weights Pillow keeps for a run of `nb_scaled` scaled pixels."""
        return nb_scaled * (2 * math.ceil(self.support) + 1)


class _ImageScaling(NamedTuple):
    """How a decoded image is scaled down so its longer side is `max_side`: in `mode`, one tile of the scaled image at a time.

    Converting the whole image to the mode it is scaled in, and a transparent one again to its premultiplied mode, as
    Pillow's resize does, would hold full-size copies at up to four bytes a pixel beside the decoded image, several
    times its own size for a palette image. So the scaled image is made a tile at a time, each from the part of the
    decoded image its pixels draw on, cut, converted and resized on its own: the pixels are the ones a single resize
    gives, within rounding, and the memory held beside the decoded image is the scaled image and one tile's work,
    whatever the image's shape, a very long side included.
    """

    width: _ScalingAxis
    height: _ScalingAxis
    source_bytes_per_pixel: int
    mode: str
    tile_size: tuple[int, int]

    @classmethod
    def of(cls, *, source_size: tuple[int, int], source_mode: str, mode: str, max_side: int) -> "_ImageScaling":
        width_px, height_px = source_size
        scale = max_side / max(width_px, height_px)
        scaling = cls(
            width=_ScalingAxis(source_px=width_px, scaled_px=max(1, round(width_px * scale))),
            height=_ScalingAxis(source_px=height_px, scaled_px=max(1, round(height_px * scale))),
            source_bytes_per_pixel=decoded_bytes_per_pixel(mode=source_mode),
            mode=mode,
            tile_size=(1, 1),
        )
        # The tile is halved along the side whose source it draws on is longer, until its work fits, or it is one pixel.
        tile_width, tile_height = scaling.scaled_size
        while scaling._tile_bytes(tile_width=tile_width, tile_height=tile_height) > _SCALING_TILE_BYTES and (tile_width > 1 or tile_height > 1):
            reach_width = scaling.width.reach_length(nb_scaled=tile_width)
            reach_height = scaling.height.reach_length(nb_scaled=tile_height)
            if tile_height == 1 or (tile_width > 1 and reach_width >= reach_height):
                tile_width = (tile_width + 1) // 2
            else:
                tile_height = (tile_height + 1) // 2
        return scaling._replace(tile_size=(tile_width, tile_height))

    @property
    def scaled_size(self) -> tuple[int, int]:
        return self.width.scaled_px, self.height.scaled_px

    @property
    def working_bytes(self) -> int:
        """The bytes the scaling holds beside the decoded image: one tile's work, and the scaled image twice, as pixels and stored again."""
        tile_width, tile_height = self.tile_size
        scaled_bytes = self.width.scaled_px * self.height.scaled_px * decoded_bytes_per_pixel(mode=self.mode)
        return self._tile_bytes(tile_width=tile_width, tile_height=tile_height) + 2 * scaled_bytes

    def _tile_bytes(self, *, tile_width: int, tile_height: int) -> int:
        """The bytes one tile's work holds: its source cut in the decoded mode, converted, premultiplied when transparent,
        resized along its width, and resized, with the filter's weights.
        """
        four_bytes = decoded_bytes_per_pixel(mode="RGBA")
        reach_width = self.width.reach_length(nb_scaled=tile_width)
        reach_height = self.height.reach_length(nb_scaled=tile_height)
        source_copies = self.source_bytes_per_pixel + decoded_bytes_per_pixel(mode=self.mode) + four_bytes
        weights = self.width.weights(nb_scaled=tile_width) + self.height.weights(nb_scaled=tile_height)
        return (
            reach_width * reach_height * source_copies
            + tile_width * reach_height * four_bytes
            + 2 * tile_width * tile_height * four_bytes
            + weights * _SCALING_WEIGHT_BYTES
        )

    def scaled(self, *, pil_image: PilImage.Image) -> PilImage.Image:
        """The decoded image in `mode`, scaled down to `scaled_size`, a tile at a time."""
        scaled_width, scaled_height = self.scaled_size
        tile_width, tile_height = self.tile_size
        scaled = PilImage.new(self.mode, self.scaled_size)
        for top in range(0, scaled_height, tile_height):
            bottom = min(top + tile_height, scaled_height)
            source_top, source_bottom = self.height.reach(start=top, end=bottom)
            for left in range(0, scaled_width, tile_width):
                right = min(left + tile_width, scaled_width)
                source_left, source_right = self.width.reach(start=left, end=right)
                tile = pil_image.crop((source_left, source_top, source_right, source_bottom))
                if tile.mode != self.mode:
                    tile = tile.convert(self.mode)
                # The scaled pixels' place in the source, from the cut's corner: a single resize places them the same way.
                box = (
                    left * self.width.ratio - source_left,
                    top * self.height.ratio - source_top,
                    min(right * self.width.ratio, source_right) - source_left,
                    min(bottom * self.height.ratio, source_bottom) - source_top,
                )
                scaled.paste(tile.resize((right - left, bottom - top), _SCALING_FILTER, box=box), (left, top))
                # Released before the next tile is cut, so two tiles are never held at once.
                del tile
        return scaled


class _ParsedMarkdown:
    """The Markdown texts of one render, each parsed once before the build, and kept for both build passes.

    The texts are parsed under one `MarkdownAllowance` for the whole render, charged for every character and every table
    cell before a text is parsed, and for what its tokens make before it is built: about `max_markdown_characters`
    characters of Markdown in all (`[runtime.doc_gen_limits]`). A text the document prints in several places is parsed
    once and charged at each of them, since each prints it.
    """

    def __init__(self, *, limits: DocGenLimitsConfig):
        self._allowance = MarkdownAllowance(max_characters=limits.max_markdown_characters, setting="[runtime.doc_gen_limits] max_markdown_characters")
        self._parsed: dict[str, ParsedMarkdown] = {}
        self._trees: dict[str, SyntaxTreeNode] = {}

    def preload(self, *, layout: LayoutDocument) -> None:
        """Parse and charge every Markdown text of the layout, before the build takes its lock."""
        for markdown_text in layout.markdown_texts():
            try:
                self._take(markdown_text=markdown_text)
            except MarkdownTooLargeError as exc:
                msg = (
                    f"The PDF engine cannot print a Markdown text of {len(markdown_text):,} characters: with the document's other "
                    f"Markdown, its text, its tables and what they print come to more than the about "
                    f"{self._allowance.max_characters:,} characters of Markdown a document may print ([runtime.doc_gen_limits])."
                )
                raise MarkdownFormattingBudgetError(msg).with_params(limit=self._allowance.max_characters) from exc

    def _take(self, *, markdown_text: str) -> None:
        parsed = self._parsed.get(markdown_text)
        if parsed is not None:
            self._allowance.charge_again(markdown_text=markdown_text, parsed=parsed, operation=_MARKDOWN_CONVERSION)
            return
        parsed = self._allowance.parse(markdown_text=markdown_text, operation=_MARKDOWN_CONVERSION)
        self._parsed[markdown_text] = parsed
        self._trees[markdown_text] = markdown_syntax_tree(tokens=parsed.tokens)

    def tree(self, *, markdown_text: str) -> SyntaxTreeNode:
        """The syntax tree of a text of the layout `preload` parsed."""
        return self._trees[markdown_text]


class _PagedDocTemplate(BaseDocTemplate):
    """An A4 document whose pages carry a running header and "Page N of M", and which remembers what it was laying out.

    `page_count` is None on the first pass, which is the pass that counts the pages. `origins` names, in the author's
    terms, the flowables the writer made, so a layout error can say which part of the document did not fit.
    """

    def __init__(self, *, pdf_file: _PdfFile, title: str, page_count: int | None, origins: dict[int, str]):
        super().__init__(  # pyright: ignore[reportUnknownMemberType] - the stubs leave BaseDocTemplate.__init__ partly untyped
            pdf_file,
            pagesize=A4,
            leftMargin=LEFT_MARGIN,
            rightMargin=RIGHT_MARGIN,
            topMargin=TOP_MARGIN,
            bottomMargin=BOTTOM_MARGIN,
            title=title,
            creator=_PDF_CREATOR,
        )
        # One frame with no padding, so the frame is exactly `FRAME_WIDTH` wide, which the writers size tables to.
        body_frame = Frame(
            LEFT_MARGIN, BOTTOM_MARGIN, FRAME_WIDTH, FRAME_HEIGHT, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="body"
        )
        self.addPageTemplates([PageTemplate(id="page", frames=[body_frame])])
        self._running_title = title
        self._page_count = page_count
        self._origins = origins
        self.last_origin: str | None = None

    @override
    def handle_flowable(self, flowables: list[Flowable]) -> None:
        # The part of a table or a paragraph split over a page is a flowable the writer did not make, and it follows
        # the one it was split from: the last origin seen is still the right one.
        if flowables:
            origin = self._origins.get(id(flowables[0]))
            if origin is not None:
                self.last_origin = origin
        super().handle_flowable(flowables)

    @override
    def beforePage(self) -> None:
        # Drawn as the page begins, so the header and the page number come first in the page's text.
        canvas = self.canv
        canvas.saveState()
        canvas.setFont(SANS_FONT, _RUNNING_TEXT_FONT_SIZE)
        canvas.setFillColor(MUTED_COLOR)
        canvas.drawString(
            LEFT_MARGIN,
            _HEADER_BASELINE,
            _fit_line(text=self._running_title, font_name=SANS_FONT, font_size=_RUNNING_TEXT_FONT_SIZE, max_width=FRAME_WIDTH),
        )
        canvas.setStrokeColor(RULE_COLOR)
        canvas.setLineWidth(0.4)
        canvas.line(LEFT_MARGIN, _HEADER_BASELINE - 3, PAGE_WIDTH - RIGHT_MARGIN, _HEADER_BASELINE - 3)
        page_label = f"Page {self.page}" if self._page_count is None else f"Page {self.page} of {self._page_count}"
        canvas.drawRightString(PAGE_WIDTH - RIGHT_MARGIN, _FOOTER_BASELINE, page_label)
        canvas.restoreState()

    def release(self) -> None:
        """Let go of all the build made, once the pass has ended, whether it printed the document or failed.

        ReportLab's template, canvas and document refer to one another and to what they drew, so without this they stay
        in memory until Python's cyclic collector runs, which a print that makes few objects can put off for long, and a
        failed build for as long as its error is held. Each is emptied whole, and none of them can be used after.
        """
        canvas: Any = getattr(self, "canv", None)
        if canvas is not None:
            _empty(made=canvas._doc)  # ruff: ignore[private-member-access]
            _empty(made=canvas)
        _empty(made=self)


def _fit_line(*, text: str, font_name: str, font_size: float, max_width: float) -> str:
    """A text on one line, cut with an ellipsis when it is wider than `max_width`."""
    line = " ".join(text.split())
    if pdfmetrics.stringWidth(line, font_name, font_size) <= max_width:
        return line
    ellipsis = "…"
    kept_length = 0
    too_long_length = len(line)
    while too_long_length - kept_length > 1:
        middle_length = (kept_length + too_long_length) // 2
        if pdfmetrics.stringWidth(line[:middle_length] + ellipsis, font_name, font_size) <= max_width:
            kept_length = middle_length
        else:
            too_long_length = middle_length
    return line[:kept_length].rstrip() + ellipsis


class _EmbeddedImages:
    """The images of a document as it stores them, each once whatever number of times it is printed.

    An image is stored as its decoded pixels, compressed, unless it is a JPEG, so one that compresses badly, such as a
    noisy picture, takes far more bytes in the document than in its file. Saving the document holds the images' bytes
    `_SAVING_COPIES` times, so they are counted as each is made, and a document whose images would take more to save
    than one image may take to decode is refused. `release` lets go of them once the document is printed.
    """

    def __init__(self, *, limits: DocGenLimitsConfig):
        self._limits = limits
        self._max_bytes = _DECODE_ALONE_BUDGETS * _decode_memory_budget(limits=limits) // _SAVING_COPIES
        self._nb_bytes = 0
        self._by_digest: dict[str, _StoredImage] = {}
        # Two files with the same pixels share one stored image, and two images with the same transparency share that.
        self._by_name: dict[str, _StoredImage] = {}

    def make_ready(self, *, images: Iterable[_LoadedImage]) -> None:
        """Make each image ready for the document, scaled down and compressed when it has to be.

        Raises:
            DocGenRenderError: the document's images take more bytes than they may (`image_too_large`).
        """
        for image in images:
            if image.digest not in self._by_digest:
                self._add(digest=image.digest, stored=self._made_ready(image=image), position=image.position)

    def release(self) -> None:
        """Let go of the bytes of every image, whatever still refers to the images, such as the error of a failed print."""
        for stored in self._by_name.values():
            stored.streamContent = b""  # pyright: ignore[reportAttributeAccessIssue]
        self._by_name.clear()
        self._by_digest.clear()

    def _made_ready(self, *, image: _LoadedImage) -> "_StoredImage":
        embedded = _embedded_image_bytes(data=image.data, limits=self._limits, position=image.position)
        reader: Any = ImageReader(io.BytesIO(embedded))
        try:
            return _StoredImage(reader=reader)
        finally:
            # ReportLab's reader of a JPEG refers to itself: emptied, it does not keep the file, nor its decoded pixels.
            _empty(made=reader)

    def stored(self, *, digest: str) -> "_StoredImage":
        """The stored image of the file with this digest."""
        return self._by_digest[digest]

    def _add(self, *, digest: str, stored: "_StoredImage", position: str) -> None:
        if stored.transparency is not None:
            stored.transparency = self._shared(stored=stored.transparency)
        self._by_digest[digest] = self._shared(stored=stored)
        if self._nb_bytes > self._max_bytes:
            detail = (
                f"with it, the document's images would take more than the {_mebibytes(nb_bytes=self._max_bytes, rounding=math.floor)} MiB "
                "they may take in the PDF"
            )
            raise image_too_large_error(position=position, detail=detail)

    def _shared(self, *, stored: "_StoredImage") -> "_StoredImage":
        """The image already kept under this one's name, or this one, kept and its bytes counted."""
        kept = self._by_name.get(stored.name)
        if kept is None:
            kept = self._by_name[stored.name] = stored
            self._nb_bytes += stored.nb_bytes
        return kept


class _StoredImage(PDFImageXObject):  # type: ignore[misc]
    """An image as the document stores it: the file of a JPEG, and the compressed pixels of any other, both as bytes.

    ReportLab writes them as base-85 text by default, a quarter larger and slow to make. Its setting for that belongs
    to the whole process, and changing it breaks a PDF another thread makes with ReportLab meanwhile, so this class
    stores the bytes itself and reads no setting.
    """

    def __init__(self, *, reader: Any):
        self.transparency: _StoredImage | None = None
        super().__init__("", source=reader, mask="auto")  # pyright: ignore[reportUnknownMemberType]
        content: Any = self.streamContent
        digest = hashlib.sha256(content)
        digest.update(repr((self.width, self.height, self.colorSpace, self.mask)).encode())
        if self.transparency is not None:
            digest.update(self.transparency.name.encode())
        # Two images stored alike share a name, so the document holds one of them, and so do two alike transparencies.
        self.name = digest.hexdigest()

    @property
    def nb_bytes(self) -> int:
        """The bytes of the image itself, its transparency being an image of its own."""
        return len(self.streamContent)

    def register(self, *, document: Any) -> Any:
        """Add the image to ReportLab's document under its name, unless one stored alike is there, and return its reference."""
        registered_name = document.getXObjectName(self.name)
        if registered_name not in document.idToObject:
            if self.transparency is not None:
                self.smask = self.transparency.register(document=document)
            document.Reference(self, registered_name)
        return PDFObjectReference(registered_name)

    @override
    def loadImageFromSRC(self, im: Any) -> None:
        jpeg_file = im.jpeg_fh()
        if jpeg_file is None or not self.loadImageFromJPEG(jpeg_file):
            pixels = im.getRGBData()
            self.width, self.height = im.getSize()
            self.colorSpace = {"L": "DeviceGray", "RGB": "DeviceRGB", "CMYK": "DeviceCMYK"}[im.mode]
            self.bitsPerComponent = 8
            self._filters = ("FlateDecode",)
            self.streamContent = zlib.compress(pixels)  # pyright: ignore[reportAttributeAccessIssue]
            self._checkTransparency(im)

    @override
    def loadImageFromJPEG(self, imageFile: Any) -> bool:
        """Store the file as it is, or answer False for one whose header ReportLab cannot read, stored as its pixels."""
        try:
            header: Any = pdfutils.readJPEGInfo(imageFile)  # pyright: ignore[reportUnknownMemberType]
        except (PDFError, struct.error, IndexError):
            return False
        finally:
            imageFile.seek(0)
        if header is None:
            return False
        self.width, self.height, nb_components, _ = header
        self.bitsPerComponent = 8
        self.colorSpace = {1: "DeviceGray", 3: "DeviceRGB"}.get(nb_components, "DeviceCMYK")
        if self.colorSpace == "DeviceCMYK":
            self._dotrans = 1
        self._filters = ("DCTDecode",)
        self.streamContent = imageFile.read()
        self.mask = None
        return True

    @override
    def _checkTransparency(self, im: Any) -> None:  # pyright: ignore[reportGeneralTypeIssues]
        alpha: Any = im._dataA  # ruff: ignore[private-member-access]
        if alpha is None:
            super()._checkTransparency(im)  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]
            return
        self.mask = None
        self.transparency = _StoredImage(reader=alpha)


class _PrintedImage(Image):  # type: ignore[misc]
    """An image of the document, drawn from what the document stores of it.

    ReportLab keeps one copy of an image printed several times, but finds out that it is the same one from its decoded
    pixels, which it decodes and hashes at every place. `embedded_images` holds the document's images, made ready
    before it is printed; it is None on the pass that counts the pages, which takes the image's place on the page and
    draws nothing. The file is not opened to lay the document out either, since the size to print at is given.
    """

    def __init__(self, *, loaded: _LoadedImage, width: float, height: float, embedded_images: _EmbeddedImages | None):
        # ReportLab opens the file as soon as it reads this attribute unset, which it does to lay the image out.
        self._img = None
        super().__init__(io.BytesIO(loaded.data), width=width, height=height, hAlign="CENTER")  # pyright: ignore[reportUnknownMemberType]
        self._digest = loaded.digest
        self._embedded_images = embedded_images

    @override
    def draw(self) -> None:
        if self._embedded_images is None:
            return
        canvas: Any = self.canv
        stored = self._embedded_images.stored(digest=self._digest)
        stored.register(document=canvas._doc)  # ruff: ignore[private-member-access]
        canvas.saveState()
        canvas.scale(self.drawWidth, self.drawHeight)
        canvas.doForm(stored.name)
        canvas.restoreState()


class _LayoutWriter:
    """Writes one layout tree as the flowables of one build pass."""

    def __init__(
        self, *, styles: PdfStyles, images: _RenderImages, markdown: _ParsedMarkdown, origins: dict[int, str], embedded_images: _EmbeddedImages | None
    ):
        self._styles = styles
        self._images = images
        self._markdown = markdown
        self._origins = origins
        self._image_count = 0
        self._embedded_images = embedded_images

    def document(self, *, layout: LayoutDocument) -> list[Flowable]:
        story: list[Flowable] = [FlowingParagraph(escape_text(text=layout.title), self._styles.title)]
        story.extend(self._blocks(blocks=layout.blocks, level=1, section_title=None))
        return story

    def _blocks(self, *, blocks: list[LayoutBlock], level: int, section_title: str | None) -> list[Flowable]:
        """The flowables of a list of blocks, `level` being the heading level of a titled block among them."""
        where = f"'{section_title}'" if section_title is not None else "the document"
        flowables: list[Flowable] = []
        for block in blocks:
            match block:
                case FieldGridBlock():
                    if block.fields:
                        flowables.append(self._tagged(flowable=self._field_grid(block=block), origin=f"the fields of {where}"))
                case TableBlock():
                    flowables.extend(self._heading(title=block.title, level=level))
                    flowables.extend(self._table(block=block))
                case ParagraphsBlock():
                    for paragraph in block.paragraphs:
                        flowables.append(
                            self._tagged(flowable=FlowingParagraph(escape_text(text=paragraph), self._styles.body), origin=f"the text of {where}")
                        )
                case MarkdownBlock():
                    tree = self._markdown.tree(markdown_text=block.markdown)
                    for flowable in markdown_nodes_to_flowables(nodes=tree.children, styles=self._styles, available_width=FRAME_WIDTH):
                        flowables.append(self._tagged(flowable=flowable, origin=f"the Markdown of {where}"))
                case ImageBlock():
                    flowables.append(self._image(block=block))
                case SectionBlock():
                    flowables.extend(self._heading(title=block.title, level=block.level))
                    flowables.extend(self._blocks(blocks=block.blocks, level=block.level + 1, section_title=block.title))
        return flowables

    def _tagged(self, *, flowable: Flowable, origin: str) -> Flowable:
        self._origins[id(flowable)] = origin
        return flowable

    def _heading(self, *, title: str, level: int) -> list[Flowable]:
        return [heading_break(), FlowingParagraph(escape_text(text=title), self._styles.heading(level=level))]

    def _field_grid(self, *, block: FieldGridBlock) -> Flowable:
        label_style = self._styles.grid_label
        widest_label = max(
            pdfmetrics.stringWidth(word, SANS_BOLD_FONT, label_style.fontSize)
            for field in block.fields
            for word in [field.label, *field.label.split()]
        )
        label_width = min(widest_label + 12, FRAME_WIDTH * _GRID_LABEL_MAX_SHARE)
        rows: list[list[Flowable]] = [
            [
                FlowingParagraph(escape_text(text=field.label), label_style),
                FlowingParagraph(escape_text(text=display_scalar(value=field.value)), self._styles.body),
            ]
            for field in block.fields
        ]
        return field_grid_table(rows=rows, col_widths=[label_width, FRAME_WIDTH - label_width])

    def _table(self, *, block: TableBlock) -> list[Flowable]:
        if not block.columns:
            return []
        column_count = len(block.columns)
        displayed_rows = [[display_scalar(value=row.get(column.key)) for column in block.columns] for row in block.rows]
        extents = [
            measure_column(
                header=CellText(text=column.label, font_names=(SANS_BOLD_FONT,)),
                cells=(CellText(text=displayed_row[index]) for displayed_row in displayed_rows),
                available_width=FRAME_WIDTH,
                column_count=column_count,
            )
            for index, column in enumerate(block.columns)
        ]
        col_widths = fit_column_widths(extents=extents, available_width=FRAME_WIDTH)
        numeric_columns = [is_numeric_column(values=[row.get(column.key) for row in block.rows]) for column in block.columns]
        styles = self._styles
        header_row: list[TableCell] = [
            text_cell(text=column.label, width=col_widths[index], style=styles.cell_header_right if numeric_columns[index] else styles.cell_header)
            for index, column in enumerate(block.columns)
        ]
        body_rows: list[list[TableCell]] = [
            [
                text_cell(text=cell_text, width=col_widths[index], style=styles.cell_right if numeric_columns[index] else styles.cell)
                for index, cell_text in enumerate(displayed_row)
            ]
            for displayed_row in displayed_rows
        ]
        right_aligned_columns = [index for index, is_numeric in enumerate(numeric_columns) if is_numeric]
        table = data_table(rows=[header_row, *body_rows], col_widths=col_widths, has_header=True, right_aligned_columns=right_aligned_columns)
        flowables: list[Flowable] = [self._tagged(flowable=table, origin=f"the table '{block.title}'")]
        if not block.rows:
            flowables.append(FlowingParagraph("No rows.", styles.muted))
        return flowables

    def _image(self, *, block: ImageBlock) -> Flowable:
        self._image_count += 1
        number = self._image_count
        loaded = self._images.get(url=block.url, position=f"image {number} of the document")
        natural_width = loaded.width_px * _IMAGE_POINTS_PER_PIXEL
        natural_height = loaded.height_px * _IMAGE_POINTS_PER_PIXEL
        scale = min(1.0, FRAME_WIDTH / natural_width, _IMAGE_MAX_HEIGHT / natural_height)
        image = _PrintedImage(
            loaded=loaded,
            width=natural_width * scale,
            height=natural_height * scale,
            embedded_images=self._embedded_images,
        )
        members: list[Flowable] = [Spacer(1, _IMAGE_SPACE_BEFORE), image]
        if block.caption:
            members.append(FlowingParagraph(escape_text(text=block.caption), self._styles.caption))
        return self._tagged(flowable=KeepTogether(members), origin=f"image {number} of the document")
