import base64
import gc
import io
import random
import struct
import time
import tracemalloc
import zlib
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest
from markdown_it import MarkdownIt
from PIL import Image as PilImage
from PIL import ImageChops, PngImagePlugin
from PIL.PngImagePlugin import PngImageFile
from pytest_mock import MockerFixture
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
from reportlab.pdfgen.canvas import Canvas  # type: ignore[import-untyped]
from reportlab.platypus import BaseDocTemplate, Flowable, Table  # type: ignore[import-untyped]
from reportlab.platypus.doctemplate import LayoutError  # type: ignore[import-untyped]

from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.cogt.doc_gen.exceptions import DocGenRenderError, MarkdownFormattingBudgetError
from pipelex.cogt.doc_gen.layout_image_pixels import IMAGE_DECODE_MEMORY
from pipelex.cogt.doc_gen.layout_tree import ImageBlock, LayoutBlock, LayoutDocument, MarkdownBlock, SectionBlock
from pipelex.config import DOC_GEN_LIMITS_FALLBACK
from pipelex.errors.problem import ProblemView
from pipelex.providers.reportlab import reportlab_pdf_renderer
from pipelex.tools.markdown.markdown_parser import MarkdownAllowance
from tests.helpers.markdown_documents import fenced_manifests, long_report, reused_reference
from tests.unit.pipelex.providers.reportlab.cases import line_items_table
from tests.unit.pipelex.providers.reportlab.reportlab_test_helpers import (
    ResourceRead,
    StubRenderResources,
    document_text,
    image_count,
    png_data_url,
    render_layout,
)


def _use_limits(mocker: MockerFixture, **limits: int) -> None:
    """The engine prints under the shipped limits, with the ones given changed."""
    mocker.patch.object(reportlab_pdf_renderer, "doc_gen_limits", return_value=DOC_GEN_LIMITS_FALLBACK.model_copy(update=limits))


def _bilevel_png_data_url(*, width: int, height: int) -> str:
    """A black-and-white PNG, a few hundred bytes however large it is."""
    buffer = io.BytesIO()
    PilImage.new("1", (width, height), 1).save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _rgba_png_bytes(*, width: int, height: int, bit_depth: int) -> bytes:
    """An opaque RGBA PNG of `bit_depth` bits a sample, written by hand since Pillow writes RGBA in 8 bits only."""
    sample = b"\x80" * (bit_depth // 8)
    line = b"\x00" + sample * 4 * width
    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, 6, 0, 0, 0)

    def chunk(chunk_type: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", zlib.crc32(chunk_type + payload))

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(line * height)) + chunk(b"IEND", b"")


def _embedded_images(*, pdf_data: bytes) -> list[PilImage.Image]:
    """Every image the pages draw, as it is stored."""
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        images: list[PilImage.Image] = []
        for page_index in range(len(pdf)):
            for image in pdf[page_index].get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)):  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                assert isinstance(image, pdfium.PdfImage)
                images.append(image.get_bitmap().to_pil().copy())
        return images
    finally:
        pdf.close()


def _embedded_image_sizes(*, pdf_data: bytes) -> list[tuple[int, int]]:
    """The pixel size of every image the pages draw."""
    return [image.size for image in _embedded_images(pdf_data=pdf_data)]


def _printed_image_boxes(*, pdf_data: bytes) -> list[tuple[float, float, float, float]]:
    """Where every image the pages draw is printed: its left, bottom, right and top, in points."""
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        boxes: list[tuple[float, float, float, float]] = []
        for page_index in range(len(pdf)):
            for image in pdf[page_index].get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)):  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                assert isinstance(image, pdfium.PdfImage)
                boxes.append(image.get_bounds())
        return boxes
    finally:
        pdf.close()


def _data_url(*, data: bytes) -> str:
    """The engine identifies an image from its bytes, whatever type its address declares."""
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


def _noisy_image(*, image_format: str) -> bytes:
    """A picture that does not compress: a WebP of it at a low quality is a small file the PDF stores as many bytes."""
    buffer = io.BytesIO()
    quality = 95 if image_format == "JPEG" else 5
    PilImage.frombytes("RGB", (600, 600), random.Random(7).randbytes(600 * 600 * 3)).save(buffer, image_format, quality=quality)
    return buffer.getvalue()


def _jpeg_with_a_scan_for_each_component(*, grey: PilImage.Image) -> bytes:
    """A JPEG in colour that is not progressive and stores its three components one after the other, each alike `grey`.

    Pillow writes the components of a JPEG together, so the one scan of a grey JPEG is written here once for each.
    """
    buffer = io.BytesIO()
    grey.save(buffer, "JPEG")
    jpeg = buffer.getvalue()
    frame_start = jpeg.index(b"\xff\xc0")
    frame_end = frame_start + 2 + int.from_bytes(jpeg[frame_start + 2 : frame_start + 4])
    scan_start = jpeg.index(b"\xff\xda")
    pixels_start = scan_start + 2 + int.from_bytes(jpeg[scan_start + 2 : scan_start + 4])
    pixels = jpeg[pixels_start:-2]
    component_ids = (1, 2, 3)
    components = b"".join(bytes([component_id, 0x11, 0]) for component_id in component_ids)
    frame = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, grey.height, grey.width, 3) + components
    scans = b"".join(b"\xff\xda" + struct.pack(">HBBBBBB", 8, 1, component_id, 0, 0, 63, 0) + pixels for component_id in component_ids)
    return jpeg[:frame_start] + frame + jpeg[frame_end:scan_start] + scans + jpeg[-2:]


@contextmanager
def _kept_memory() -> Generator[Callable[[], int], None, None]:
    """With the cyclic collector off, how many bytes Python holds more than as the block began."""
    gc.collect()
    gc.disable()
    tracemalloc.start()
    try:
        held_at_first, _ = tracemalloc.get_traced_memory()
        yield lambda: tracemalloc.get_traced_memory()[0] - held_at_first
    finally:
        tracemalloc.stop()
        gc.enable()


class TestReportlabPdfLimits:
    def test_an_image_printed_twice_is_read_once(self) -> None:
        chart_url = png_data_url(width=64, height=32)
        photo_url = png_data_url(width=32, height=64, color=(200, 40, 40))
        resources = StubRenderResources()
        pdf_data = render_layout(
            blocks=[
                ImageBlock(url=chart_url, caption="Chart"),
                SectionBlock(title="Again", level=1, blocks=[ImageBlock(url=chart_url, caption=None), ImageBlock(url=photo_url, caption=None)]),
            ],
            resources=resources,
        )
        assert resources.reads == [
            ResourceRead(uri=chart_url, position="image 1 of the document"),
            ResourceRead(uri=photo_url, position="image 3 of the document"),
        ]
        assert image_count(pdf_data=pdf_data) == 3
        assert "Chart\nAgain" in document_text(pdf_data=pdf_data)

    def test_an_image_with_more_pixels_than_allowed_is_refused_before_it_is_decoded(self, mocker: MockerFixture) -> None:
        _use_limits(mocker, max_image_pixels=1_000_000)
        load_spy = mocker.spy(PngImagePlugin.PngImageFile, "load")
        with pytest.raises(DocGenRenderError, match="2000 by 2000 pixels") as exc_info:
            render_layout(blocks=[ImageBlock(url=_bilevel_png_data_url(width=2000, height=2000), caption="Scan")])
        load_spy.assert_not_called()
        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.params is not None
        assert caller.params.as_wire() == {"reason": "image_too_large", "element": "image 1 of the document"}

    def test_a_document_whose_images_have_more_pixels_in_all_than_allowed_is_refused(self, mocker: MockerFixture) -> None:
        _use_limits(mocker, max_document_image_pixels=15_000)
        blocks: list[LayoutBlock] = [
            ImageBlock(url=png_data_url(width=100, height=100)),
            ImageBlock(url=png_data_url(width=100, height=100, color=(200, 40, 40))),
        ]
        with pytest.raises(DocGenRenderError, match="image 2 of the document") as exc_info:
            render_layout(blocks=blocks)
        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.params is not None
        assert caller.params.as_wire() == {"reason": "image_too_large", "element": "image 2 of the document"}

    @pytest.mark.parametrize("image_format", ["PNG", "JPEG"])
    def test_a_large_image_is_embedded_scaled_down_at_the_same_printed_size(self, mocker: MockerFixture, image_format: str) -> None:
        buffer = io.BytesIO()
        PilImage.new("RGB", (400, 200), (40, 90, 200)).save(buffer, image_format)
        mime_type = "image/png" if image_format == "PNG" else "image/jpeg"
        url = f"data:{mime_type};base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        full_size_pdf = render_layout(blocks=[ImageBlock(url=url, caption="Banner")])
        _use_limits(mocker, max_image_side_pixels=100)

        scaled_pdf = render_layout(blocks=[ImageBlock(url=url, caption="Banner")])

        assert _embedded_image_sizes(pdf_data=full_size_pdf) == [(400, 200)]
        assert _embedded_image_sizes(pdf_data=scaled_pdf) == [(100, 50)]
        ((full_size_box,), (scaled_box,)) = (_printed_image_boxes(pdf_data=pdf_data) for pdf_data in (full_size_pdf, scaled_pdf))
        assert scaled_box == pytest.approx(full_size_box)  # pyright: ignore[reportUnknownMemberType]
        assert document_text(pdf_data=scaled_pdf) == document_text(pdf_data=full_size_pdf)

    def test_no_scaled_copy_is_kept_before_the_build_and_a_repeated_file_is_scaled_once(self, mocker: MockerFixture) -> None:
        """What a render keeps before its build is its images' files: a scaled copy can be hundreds of times larger."""
        _use_limits(mocker, max_image_side_pixels=100)
        scaled_spy = mocker.spy(reportlab_pdf_renderer, "_embedded_image_bytes")
        scaled_before_build: list[int] = []
        preload = reportlab_pdf_renderer._RenderImages.preload  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        def preload_then_count(images: reportlab_pdf_renderer._RenderImages, *, layout: LayoutDocument) -> None:  # pyright: ignore[reportPrivateUsage]
            preload(images, layout=layout)
            scaled_before_build.append(scaled_spy.call_count)

        mocker.patch.object(reportlab_pdf_renderer._RenderImages, "preload", preload_then_count)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        banner_url = png_data_url(width=400, height=200)
        # The same file under another address.
        same_file_url = banner_url.replace("data:image/png;", "data:image/png;name=copy;", 1)
        photo_url = png_data_url(width=200, height=400, color=(200, 40, 40))

        pdf_data = render_layout(blocks=[ImageBlock(url=url) for url in (banner_url, same_file_url, photo_url)])

        assert scaled_before_build == [0]
        assert scaled_spy.call_count == 2
        assert _embedded_image_sizes(pdf_data=pdf_data) == [(100, 50), (100, 50), (50, 100)]

    def test_a_document_prints_while_the_images_of_another_are_made_ready(self, mocker: MockerFixture) -> None:
        """Preparing large images takes seconds, and a document with no image, or a small one, does not wait for it."""
        mocker.patch.object(reportlab_pdf_renderer, "_SMALL_IMAGES_PIXELS", 10_000)
        embedded_image_bytes = reportlab_pdf_renderer._embedded_image_bytes  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        others_drawn: list[int] = []
        others: list[list[LayoutBlock]] = [[], [ImageBlock(url=png_data_url(width=64, height=32))]]

        def print_others_then_embed(*, data: bytes, limits: DocGenLimitsConfig, position: str) -> bytes:
            if not others_drawn:
                others_drawn.append(0)
                for blocks in others:
                    pdf_data = executor.submit(render_layout, blocks=blocks).result(timeout=30)
                    others_drawn.append(image_count(pdf_data=pdf_data))
            return embedded_image_bytes(data=data, limits=limits, position=position)

        mocker.patch.object(reportlab_pdf_renderer, "_embedded_image_bytes", print_others_then_embed)

        # Closed once this document's print has ended, so a print that waited for it fails the test and does not hang it.
        with ThreadPoolExecutor(max_workers=1) as executor:
            pdf_data = render_layout(blocks=[ImageBlock(url=png_data_url(width=400, height=200))])

        assert others_drawn == [0, 0, 1]
        assert image_count(pdf_data=pdf_data) == 1

    def test_the_images_of_two_documents_are_made_ready_one_document_at_a_time(self, mocker: MockerFixture) -> None:
        mocker.patch.object(reportlab_pdf_renderer, "_SMALL_IMAGES_PIXELS", 0)
        embedded_image_bytes = reportlab_pdf_renderer._embedded_image_bytes  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        widths: list[int] = []

        def record_then_embed(*, data: bytes, limits: DocGenLimitsConfig, position: str) -> bytes:
            with PilImage.open(io.BytesIO(data)) as image:
                widths.append(image.width // 100)
            # Lets another document's images in, were nothing holding them back.
            time.sleep(0.05)
            return embedded_image_bytes(data=data, limits=limits, position=position)

        mocker.patch.object(reportlab_pdf_renderer, "_embedded_image_bytes", record_then_embed)
        documents: list[list[LayoutBlock]] = [
            [ImageBlock(url=png_data_url(width=hundreds * 100 + index, height=20)) for index in range(3)] for hundreds in (1, 2)
        ]
        with ThreadPoolExecutor(max_workers=2) as executor:
            prints = [executor.submit(render_layout, blocks=blocks) for blocks in documents]
            assert [image_count(pdf_data=one_print.result(timeout=30)) for one_print in prints] == [3, 3]

        assert widths in ([1, 1, 1, 2, 2, 2], [2, 2, 2, 1, 1, 1])

    def test_a_bilevel_image_is_scaled_down_as_grey(self, mocker: MockerFixture) -> None:
        _use_limits(mocker, max_image_side_pixels=100)
        pdf_data = render_layout(blocks=[ImageBlock(url=_bilevel_png_data_url(width=1000, height=500), caption="Scan")])
        assert [(image.mode, image.size) for image in _embedded_images(pdf_data=pdf_data)] == [("L", (100, 50))]

    @pytest.mark.parametrize(
        ("image_size", "embedded_size"),
        [((1000, 500), (100, 50)), ((500, 1000), (50, 100)), ((40_000, 4), (100, 1)), ((4, 40_000), (1, 100))],
        ids=["wide", "tall", "long_rows", "long_columns"],
    )
    def test_a_scaled_image_is_cut_and_converted_a_tile_at_a_time(
        self, mocker: MockerFixture, image_size: tuple[int, int], embedded_size: tuple[int, int]
    ) -> None:
        """Scaling an image down converts no more of it at once than one tile's part, a line far longer than a tile included."""
        _use_limits(mocker, max_image_side_pixels=100)
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_TILE_BYTES", 200_000)
        buffer = io.BytesIO()
        PilImage.new("P", image_size, 0).save(buffer, "PNG", transparency=0)
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        crop_spy = mocker.spy(PilImage.Image, "crop")
        convert_spy = mocker.spy(PilImage.Image, "convert")

        pdf_data = render_layout(blocks=[ImageBlock(url=url, caption="Logo")])

        cut_pixels = [(call.args[1][2] - call.args[1][0]) * (call.args[1][3] - call.args[1][1]) for call in crop_spy.call_args_list]
        converted_sizes = [call.args[0].size for call in convert_spy.call_args_list]
        whole_pixels = image_size[0] * image_size[1]
        assert len(cut_pixels) > 1
        assert max(cut_pixels) < whole_pixels / 4
        assert image_size not in converted_sizes
        assert _embedded_image_sizes(pdf_data=pdf_data) == [embedded_size]

    @pytest.mark.parametrize("mode", ["L", "RGB", "RGBA"])
    def test_an_image_scaled_a_tile_at_a_time_has_the_pixels_of_a_single_resize(self, mocker: MockerFixture, mode: str) -> None:
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_TILE_BYTES", 100_000)
        source = PilImage.frombytes(mode, (600, 300), random.Random(7).randbytes(600 * 300 * len(mode)))
        scaling = reportlab_pdf_renderer._ImageScaling.of(source_size=source.size, source_mode=mode, mode=mode, max_side=100)  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        assert scaling.tile_size < (100, 50)

        scaled = scaling.scaled(pil_image=source)

        single_resize = source.resize((100, 50), PilImage.Resampling.BICUBIC)
        assert scaled.size == single_resize.size
        # Within rounding: a tile places its pixels from its own corner, which can move a filter weight by one step. A
        # transparent image is compared premultiplied, as both were scaled, since a step in a nearly clear pixel is
        # several steps of its colour once its alpha is divided out again.
        compared_mode = "RGBa" if mode == "RGBA" else mode
        differences = ImageChops.difference(scaled.convert(compared_mode), single_resize.convert(compared_mode))
        assert max(differences.tobytes()) <= 2

    @pytest.mark.parametrize(
        ("mode", "bytes_per_pixel"),
        [("1", 1), ("L", 1), ("P", 1), ("I;16", 2), ("LA", 4), ("RGB", 4), ("RGBA", 4)],
    )
    def test_an_image_holds_the_bytes_its_decoded_mode_takes_while_it_is_decoded(
        self, mocker: MockerFixture, mode: str, bytes_per_pixel: int
    ) -> None:
        held_spy = mocker.spy(IMAGE_DECODE_MEMORY, "held")
        buffer = io.BytesIO()
        PilImage.new(mode, (200, 100)).save(buffer, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

        render_layout(blocks=[ImageBlock(url=url, caption="Swatch")])

        held_bytes = [call.kwargs["nb_bytes"] for call in held_spy.call_args_list]
        assert len(held_bytes) == 1
        assert 200 * 100 * bytes_per_pixel <= held_bytes[0] < 200 * 100 * bytes_per_pixel + 10_000
        assert IMAGE_DECODE_MEMORY.held_bytes == 0

    def test_an_image_that_takes_more_than_twice_the_budget_to_decode_is_refused_before_it_is_decoded(self, mocker: MockerFixture) -> None:
        """A one-pixel-wide image within the pixel limits costs a pointer and a decoder line per line, past twice the budget."""
        _use_limits(mocker, max_image_pixels=100_000, max_image_side_pixels=100)
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_TILE_BYTES", 1000)
        load_spy = mocker.spy(PngImageFile, "load")
        buffer = io.BytesIO()
        PilImage.new("RGBA", (1, 100_000), (40, 90, 200, 255)).save(buffer, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        with pytest.raises(DocGenRenderError, match="decoding it would take about") as exc_info:
            render_layout(blocks=[ImageBlock(url=url, caption="Rule")])
        load_spy.assert_not_called()
        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.params is not None
        assert caller.params.as_wire() == {"reason": "image_too_large", "element": "image 1 of the document"}

    def test_an_image_that_takes_more_than_the_budget_to_decode_is_decoded_alone(self, mocker: MockerFixture) -> None:
        _use_limits(mocker, max_image_pixels=100_000, max_image_side_pixels=100)
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_TILE_BYTES", 1000)
        held_spy = mocker.spy(IMAGE_DECODE_MEMORY, "held")
        buffer = io.BytesIO()
        PilImage.new("RGBA", (2, 50_000), (40, 90, 200, 255)).save(buffer, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

        pdf_data = render_layout(blocks=[ImageBlock(url=url, caption="Rule")])

        held_call = held_spy.call_args_list[0]
        assert held_call.kwargs["nb_bytes"] > held_call.kwargs["budget"]
        assert _embedded_image_sizes(pdf_data=pdf_data) == [(1, 100)]

    @pytest.mark.parametrize(("bit_depth", "is_printed"), [(8, True), (16, False)])
    def test_a_wide_png_is_charged_the_lines_its_bit_depth_makes(self, mocker: MockerFixture, bit_depth: int, is_printed: bool) -> None:
        """Its decoder holds two lines of the file's pixels: an 8-bit one decodes alone, a 16-bit one, twice their size, is refused."""
        _use_limits(mocker, max_image_pixels=100_000, max_image_side_pixels=100)
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_TILE_BYTES", 1000)
        url = "data:image/png;base64," + base64.b64encode(_rgba_png_bytes(width=50_000, height=2, bit_depth=bit_depth)).decode("ascii")
        if is_printed:
            pdf_data = render_layout(blocks=[ImageBlock(url=url, caption="Rule")])
            assert _embedded_image_sizes(pdf_data=pdf_data) == [(100, 1)]
        else:
            with pytest.raises(DocGenRenderError, match="decoding it would take about"):
                render_layout(blocks=[ImageBlock(url=url, caption="Rule")])

    @pytest.mark.parametrize(
        ("max_image_pixels", "max_image_side_pixels", "image_size", "embedded_size"),
        [
            (250_000, 100, (500, 500), (100, 100)),
            (250_000, 100, (501, 499), (100, 100)),
            (10_000, 100, (101, 99), (100, 98)),
            (10_000, 100, (200, 50), (100, 25)),
            (250_000, 600, (501, 499), (501, 499)),
        ],
        ids=["square_at_the_limit", "near_square", "scaled_past_a_side_the_square_fits", "wide", "unscaled_near_square"],
    )
    def test_an_ordinary_image_the_pixel_limits_admit_is_printed_within_the_budget(
        self,
        mocker: MockerFixture,
        max_image_pixels: int,
        max_image_side_pixels: int,
        image_size: tuple[int, int],
        embedded_size: tuple[int, int],
    ) -> None:
        _use_limits(mocker, max_image_pixels=max_image_pixels, max_image_side_pixels=max_image_side_pixels)
        buffer = io.BytesIO()
        PilImage.new("RGBA", image_size, (40, 90, 200, 128)).save(buffer, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        held_spy = mocker.spy(IMAGE_DECODE_MEMORY, "held")
        pdf_data = render_layout(blocks=[ImageBlock(url=url, caption="Swatch")])
        held_call = held_spy.call_args_list[0]
        assert held_call.kwargs["nb_bytes"] <= held_call.kwargs["budget"]
        assert _embedded_image_sizes(pdf_data=pdf_data) == [embedded_size]

    @pytest.mark.parametrize(
        ("image_format", "is_progressive", "has_several_scans"),
        [
            pytest.param("JPEG", True, False, id="progressive"),
            pytest.param("JPEG", False, True, id="a_scan_for_each_component"),
            pytest.param("MPO", False, False, id="several_pictures"),
            pytest.param("MPO", True, False, id="several_progressive_pictures"),
        ],
    )
    def test_a_jpeg_in_several_scans_holds_its_coefficients_at_its_full_size(
        self, mocker: MockerFixture, image_format: str, is_progressive: bool, has_several_scans: bool
    ) -> None:
        """Any JPEG is scaled the same way, one holding several pictures included, and one in several scans holds its coefficients too."""
        _use_limits(mocker, max_image_side_pixels=100)
        held_spy = mocker.spy(IMAGE_DECODE_MEMORY, "held")
        source = PilImage.new("RGB", (800, 400), (40, 90, 200))

        def held_bytes_of(*, jpeg: bytes) -> int:
            pdf_data = render_layout(blocks=[ImageBlock(url=_data_url(data=jpeg), caption="Banner")])
            assert _embedded_image_sizes(pdf_data=pdf_data) == [(100, 50)]
            nb_bytes: int = held_spy.call_args_list[-1].kwargs["nb_bytes"]
            return nb_bytes

        plain = io.BytesIO()
        source.save(plain, "JPEG")
        if has_several_scans:
            jpeg = _jpeg_with_a_scan_for_each_component(grey=source.convert("L"))
        else:
            buffer = io.BytesIO()
            more_pictures = {"save_all": True, "append_images": [source]} if image_format == "MPO" else {}
            source.save(buffer, image_format, progressive=is_progressive, **more_pictures)
            jpeg = buffer.getvalue()
        with PilImage.open(io.BytesIO(jpeg)) as opened:
            assert opened.format == image_format

        coefficient_bytes = 800 * 400 * 3 * 2 if is_progressive or has_several_scans else 0
        assert held_bytes_of(jpeg=jpeg) - held_bytes_of(jpeg=plain.getvalue()) == coefficient_bytes

    def test_the_texts_of_a_png_are_left_out_of_its_print(self, mocker: MockerFixture) -> None:
        texts = PngImagePlugin.PngInfo()
        texts.add_text("Description", "A plain swatch", zip=True)
        texts.add_itxt("Title", "Échantillon")
        buffer = io.BytesIO()
        PilImage.new("RGB", (64, 32), (200, 40, 40)).save(buffer, "PNG", pnginfo=texts)
        text_spy = mocker.spy(PngImagePlugin.PngStream, "check_text_memory")

        pdf_data = render_layout(blocks=[ImageBlock(url=_data_url(data=buffer.getvalue()))])

        text_spy.assert_not_called()
        (image,) = _embedded_images(pdf_data=pdf_data)
        assert image.convert("RGB").getcolors() == [(64 * 32, (200, 40, 40))]

    @pytest.mark.parametrize("image_format", ["WEBP", "JPEG"])
    def test_a_print_gives_back_the_memory_of_its_images_as_it_returns(self, image_format: str) -> None:
        """Without waiting for Python's cyclic collector, which is off here."""
        blocks: list[LayoutBlock] = [ImageBlock(url=_data_url(data=_noisy_image(image_format=image_format)))]
        # What the engine keeps from its first print, such as its fonts, is not the print's.
        pdf_size = len(render_layout(blocks=blocks))
        with _kept_memory() as kept_bytes:
            render_layout(blocks=blocks)
            assert kept_bytes() < pdf_size / 4

    def test_a_failed_print_gives_back_the_memory_of_its_images(self, mocker: MockerFixture) -> None:
        """Even while its error, whose traceback refers to what was being printed, is held."""
        handle_flowable = BaseDocTemplate.handle_flowable  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        blocks: list[LayoutBlock] = [ImageBlock(url=_data_url(data=_noisy_image(image_format="WEBP"))), line_items_table(row_count=3)]
        pdf_size = len(render_layout(blocks=blocks))

        def refuse_the_table_once_images_are_drawn(doc_template: BaseDocTemplate, flowables: list[Flowable]) -> None:
            if flowables and isinstance(flowables[0], Table) and image_spy.call_count:
                msg = "Flowable too large on page 1"
                raise LayoutError(msg)
            handle_flowable(doc_template, flowables)

        image_spy = mocker.spy(Canvas, "doForm")
        mocker.patch.object(BaseDocTemplate, "handle_flowable", autospec=True, side_effect=refuse_the_table_once_images_are_drawn)
        with _kept_memory() as kept_bytes:
            with pytest.raises(DocGenRenderError, match="does not fit on an A4 page") as exc_info:
                render_layout(blocks=blocks)
            assert image_spy.call_count == 1
            assert kept_bytes() < pdf_size / 2
        assert exc_info.value.__traceback__ is not None

    def test_another_pdf_made_with_reportlab_during_a_build_is_left_alone(self, mocker: MockerFixture) -> None:
        """The images are stored as bytes without changing ReportLab's own setting, which an inline image depends on."""
        store_image = reportlab_pdf_renderer._StoredImage  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        other_pdfs: list[bytes] = []

        def store_while_another_pdf_is_made(*, reader: ImageReader) -> object:
            other_file = io.BytesIO()
            canvas = Canvas(other_file)
            canvas.drawInlineImage(PilImage.new("RGB", (16, 16), (200, 40, 40)), 0, 0)  # pyright: ignore[reportUnknownMemberType]
            canvas.save()
            other_pdfs.append(other_file.getvalue())
            return store_image(reader=reader)

        mocker.patch.object(reportlab_pdf_renderer, "_StoredImage", side_effect=store_while_another_pdf_is_made)
        pdf_data = render_layout(blocks=[ImageBlock(url=png_data_url(width=64, height=32))])
        assert b"/Filter [ /FlateDecode ]" in pdf_data
        assert [image.convert("RGB").getpixel((8, 8)) for image in _embedded_images(pdf_data=other_pdfs[0])] == [(200, 40, 40)]

    def test_two_images_that_differ_by_their_transparent_color_are_both_stored(self) -> None:
        picture = PilImage.new("P", (64, 32), 1)
        picture.putpalette([0, 0, 0, 200, 40, 40])
        urls: list[str] = []
        for options in ({}, {"transparency": 1}):
            buffer = io.BytesIO()
            picture.save(buffer, "GIF", **options)
            urls.append("data:image/gif;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"))
        pdf_data = render_layout(blocks=[ImageBlock(url=url) for url in urls])
        assert pdf_data.count(b"/Subtype /Image") == 2

    def test_images_with_the_same_transparency_share_it(self, mocker: MockerFixture) -> None:
        """The transparency is stored once and counted once: counted for each image, it would pass the limit."""
        side = 100
        transparency = PilImage.frombytes("L", (side, side), random.Random(7).randbytes(side * side))
        saving_budget = 2 * reportlab_pdf_renderer._decode_memory_budget(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            limits=DOC_GEN_LIMITS_FALLBACK
        )
        # Room for the transparency and a half.
        mocker.patch.object(reportlab_pdf_renderer, "_SAVING_COPIES", saving_budget // (side * side * 3 // 2))
        urls: list[str] = []
        for color in ((200, 40, 40), (40, 200, 40), (40, 40, 200)):
            picture = PilImage.new("RGB", (side, side), color)
            picture.putalpha(transparency)
            buffer = io.BytesIO()
            picture.save(buffer, "PNG")
            urls.append("data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"))
        pdf_data = render_layout(blocks=[ImageBlock(url=url) for url in urls])
        assert pdf_data.count(b"/Subtype /Image") == 4
        assert image_count(pdf_data=pdf_data) == 3

    @pytest.mark.parametrize("mode", ["L", "RGB", "CMYK"])
    def test_a_jpeg_is_stored_as_its_file(self, mode: str) -> None:
        buffer = io.BytesIO()
        PilImage.new("RGB", (64, 32), (200, 40, 40)).convert(mode).save(buffer, "JPEG")
        pdf_data = render_layout(blocks=[ImageBlock(url="data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"))])
        assert buffer.getvalue() in pdf_data
        assert _embedded_image_sizes(pdf_data=pdf_data) == [(64, 32)]

    def test_a_jpeg_whose_header_reportlab_cannot_read_prints_its_pixels(self) -> None:
        buffer = io.BytesIO()
        PilImage.new("RGB", (64, 32), (200, 40, 40)).save(buffer, "JPEG")
        # An application segment too short to be the one ReportLab expects, which Pillow skips.
        jpeg = buffer.getvalue()[:2] + b"\xff\xe0\x00\x04\x00\x00" + buffer.getvalue()[2:]
        pdf_data = render_layout(blocks=[ImageBlock(url="data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"))])
        (image,) = _embedded_images(pdf_data=pdf_data)
        assert image.size == (64, 32)
        drift = ImageChops.difference(image.convert("RGB"), PilImage.new("RGB", (64, 32), (200, 40, 40)))
        assert max(high for _, high in drift.getextrema()) <= 10  # type: ignore[misc]

    @pytest.mark.parametrize(
        ("mode", "stored_bytes_per_pixel"),
        [
            pytest.param("RGB", 3, id="opaque"),
            pytest.param("RGBA", 4, id="transparent"),
        ],
    )
    def test_a_document_whose_images_take_too_many_bytes_in_the_pdf_is_refused(
        self, mocker: MockerFixture, mode: str, stored_bytes_per_pixel: int
    ) -> None:
        """Noise does not compress, so each image is stored in about the bytes of its pixels, its transparency included."""
        side = 100
        image_stored_bytes = side * side * stored_bytes_per_pixel
        saving_budget = 2 * reportlab_pdf_renderer._decode_memory_budget(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            limits=DOC_GEN_LIMITS_FALLBACK
        )
        # Room for two images and a half.
        mocker.patch.object(reportlab_pdf_renderer, "_SAVING_COPIES", saving_budget // (image_stored_bytes * 5 // 2))
        noise = random.Random(7)
        pictures = [PilImage.frombytes(mode, (side, side), noise.randbytes(side * side * len(mode))) for _ in range(3)]

        def url_of(*, picture: PilImage.Image, compress_level: int) -> str:
            buffer = io.BytesIO()
            picture.save(buffer, "PNG", compress_level=compress_level)
            return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

        urls = [url_of(picture=picture, compress_level=6) for picture in pictures]
        # Another file with the pixels of the first picture, which the document holds once.
        same_pixels = url_of(picture=pictures[0], compress_level=0)
        assert same_pixels != urls[0]

        repeated = render_layout(blocks=[ImageBlock(url=url) for url in [*urls[:2], *urls[:2], same_pixels]])
        assert image_count(pdf_data=repeated) == 5
        with pytest.raises(DocGenRenderError, match="image 3 of the document") as exc_info:
            render_layout(blocks=[ImageBlock(url=url) for url in urls])
        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.params is not None
        assert caller.params.as_wire() == {"reason": "image_too_large", "element": "image 3 of the document"}

    def test_a_markdown_text_is_parsed_once_for_both_build_passes(self, mocker: MockerFixture) -> None:
        parse_spy = mocker.spy(MarkdownAllowance, "parse")
        notes = "# Notes\n\n| Item | Qty |\n| --- | --- |\n| Pens | 3 |\n"
        pdf_data = render_layout(blocks=[MarkdownBlock(markdown=notes), SectionBlock(title="Copy", level=1, blocks=[MarkdownBlock(markdown=notes)])])
        assert parse_spy.call_count == 1
        assert document_text(pdf_data=pdf_data).count("Pens") == 2

    def test_a_markdown_table_padded_past_the_conversion_budget_is_refused(self, mocker: MockerFixture) -> None:
        """A short table whose header is wide parses into many padded cells, which the conversion is charged for before it parses."""
        _use_limits(mocker, max_markdown_characters=500)
        header = "|" + "|".join(f" c{index} " for index in range(20)) + "|"
        delimiter = "|" + "|".join(" --- " for _ in range(20)) + "|"
        wide_table = "\n".join([header, delimiter, *(["| x |"] * 20)])
        assert len(wide_table) < 500
        parse_spy = mocker.spy(MarkdownIt, "parse")
        with pytest.raises(MarkdownFormattingBudgetError, match="Markdown text"):
            render_layout(blocks=[MarkdownBlock(markdown=wide_table)])
        assert parse_spy.call_count == 0

    def test_the_markdown_texts_of_a_document_share_one_budget(self, mocker: MockerFixture) -> None:
        """Each text fits on its own, and together they pass the characters a document's Markdown may have."""
        _use_limits(mocker, max_markdown_characters=1500)
        first_notes = "First notes. " * 60
        second_notes = "Second notes. " * 60
        render_layout(blocks=[MarkdownBlock(markdown=first_notes)])
        with pytest.raises(MarkdownFormattingBudgetError, match="1,500 characters"):
            render_layout(blocks=[MarkdownBlock(markdown=first_notes), MarkdownBlock(markdown=second_notes)])

    @pytest.mark.builds_problems_without_required_params(
        reason="the Markdown conversion knows neither the input it converts nor the size it would reach"
    )
    def test_what_a_markdown_text_prints_counts_against_the_limit(self, mocker: MockerFixture) -> None:
        build_spy = mocker.spy(reportlab_pdf_renderer.ReportlabPdfWorker, "_build")
        links = reused_reference(uses=6_600, address_length=46_500)
        with pytest.raises(MarkdownFormattingBudgetError, match="what they print") as caught:
            render_layout(blocks=[MarkdownBlock(markdown=links)])
        assert build_spy.call_count == 0
        caller = caught.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == "input.too_large"
        assert caller.params is not None
        assert caller.params.as_wire() == {"limit": DOC_GEN_LIMITS_FALLBACK.max_markdown_characters}

    def test_a_markdown_text_counts_at_every_place_it_prints(self, mocker: MockerFixture) -> None:
        _use_limits(mocker, max_markdown_characters=12_000)
        links = reused_reference(uses=100, address_length=1_000)
        render_layout(blocks=[MarkdownBlock(markdown=links)])
        with pytest.raises(MarkdownFormattingBudgetError):
            render_layout(blocks=[MarkdownBlock(markdown=links), SectionBlock(title="Copy", level=1, blocks=[MarkdownBlock(markdown=links)])])

    def test_a_long_report_prints(self) -> None:
        pdf_data = render_layout(blocks=[MarkdownBlock(markdown=long_report(length=100_000))])
        assert "Results of period 200" in document_text(pdf_data=pdf_data)

    def test_a_long_code_block_prints_whatever_its_lines_look_like(self) -> None:
        text = document_text(pdf_data=render_layout(blocks=[MarkdownBlock(markdown=fenced_manifests(count=400))]))
        assert "probe-399" in text
        assert "That is all." in text
