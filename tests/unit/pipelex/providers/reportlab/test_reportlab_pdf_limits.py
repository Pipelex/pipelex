import base64
import io

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest
from PIL import Image as PilImage
from PIL import PngImagePlugin
from pytest_mock import MockerFixture

from pipelex.cogt.doc_gen.exceptions import DocGenRenderError, MarkdownFormattingBudgetError
from pipelex.cogt.doc_gen.layout_tree import ImageBlock, LayoutBlock, MarkdownBlock, SectionBlock
from pipelex.config import DOC_GEN_LIMITS_FALLBACK
from pipelex.errors.problem import ProblemView
from pipelex.providers.reportlab import reportlab_pdf_renderer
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


def _embedded_image_sizes(*, pdf_data: bytes) -> list[tuple[int, int]]:
    """The pixel size of every image the pages draw."""
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        sizes: list[tuple[int, int]] = []
        for page_index in range(len(pdf)):
            for image in pdf[page_index].get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)):  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                assert isinstance(image, pdfium.PdfImage)
                sizes.append(image.get_size())
        return sizes
    finally:
        pdf.close()


class TestReportlabPdfLimits:
    def test_an_image_printed_twice_is_read_once(self) -> None:
        chart_url = png_data_url(width=64, height=32)
        resources = StubRenderResources()
        pdf_data = render_layout(
            blocks=[
                ImageBlock(url=chart_url, caption="Chart"),
                SectionBlock(title="Again", level=1, blocks=[ImageBlock(url=chart_url, caption=None)]),
            ],
            resources=resources,
        )
        assert resources.reads == [ResourceRead(uri=chart_url, position="image 1 of the document")]
        assert image_count(pdf_data=pdf_data) == 2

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
        assert document_text(pdf_data=scaled_pdf) == document_text(pdf_data=full_size_pdf)

    def test_a_bilevel_image_is_scaled_down_as_grey(self, mocker: MockerFixture) -> None:
        _use_limits(mocker, max_image_side_pixels=100)
        pdf_data = render_layout(blocks=[ImageBlock(url=_bilevel_png_data_url(width=1000, height=500), caption="Scan")])
        assert _embedded_image_sizes(pdf_data=pdf_data) == [(100, 50)]

    def test_a_transparent_palette_image_is_converted_a_strip_of_rows_at_a_time(self, mocker: MockerFixture) -> None:
        """Scaling down an image in a mode it is converted from never converts the whole image at once."""
        _use_limits(mocker, max_image_side_pixels=100)
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_STRIP_PIXELS", 50_000)
        buffer = io.BytesIO()
        PilImage.new("P", (1000, 500), 0).save(buffer, "PNG", transparency=0)
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        convert_spy = mocker.spy(PilImage.Image, "convert")

        pdf_data = render_layout(blocks=[ImageBlock(url=url, caption="Logo")])

        converted_sizes = {call.args[0].size for call in convert_spy.call_args_list}
        assert (1000, 500) not in converted_sizes
        assert (1000, 50) in converted_sizes
        assert _embedded_image_sizes(pdf_data=pdf_data) == [(100, 50)]

    def test_a_tall_transparent_image_is_converted_a_strip_of_columns_at_a_time(self, mocker: MockerFixture) -> None:
        """A tall image is scaled down its height first, so what the first pass holds is as narrow as the image."""
        _use_limits(mocker, max_image_side_pixels=100)
        mocker.patch.object(reportlab_pdf_renderer, "_SCALING_STRIP_PIXELS", 50_000)
        buffer = io.BytesIO()
        PilImage.new("P", (500, 1000), 0).save(buffer, "PNG", transparency=0)
        url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        convert_spy = mocker.spy(PilImage.Image, "convert")

        pdf_data = render_layout(blocks=[ImageBlock(url=url, caption="Banner")])

        converted_sizes = {call.args[0].size for call in convert_spy.call_args_list}
        assert (500, 1000) not in converted_sizes
        assert (50, 1000) in converted_sizes
        assert _embedded_image_sizes(pdf_data=pdf_data) == [(50, 100)]

    def test_a_markdown_text_is_parsed_once_for_both_build_passes(self, mocker: MockerFixture) -> None:
        parse_spy = mocker.spy(reportlab_pdf_renderer, "charged_parse")
        notes = "# Notes\n\n| Item | Qty |\n| --- | --- |\n| Pens | 3 |\n"
        pdf_data = render_layout(blocks=[MarkdownBlock(markdown=notes), SectionBlock(title="Copy", level=1, blocks=[MarkdownBlock(markdown=notes)])])
        assert parse_spy.call_count == 1
        assert document_text(pdf_data=pdf_data).count("Pens") == 2

    def test_a_markdown_table_padded_past_the_conversion_budget_is_refused(self, mocker: MockerFixture) -> None:
        """A short table whose header is wide parses into many padded cells, which the conversion is charged for before it parses."""
        _use_limits(mocker, max_markdown_characters=500)
        header = "|" + "|".join(f" c{index} " for index in range(20)) + "|"
        delimiter = "|" + "|".join(" --- " for _ in range(20)) + "|"
        wide_table = "\n".join([header, delimiter, *(["| x |"] * 50)])
        with pytest.raises(MarkdownFormattingBudgetError, match="Markdown text"):
            render_layout(blocks=[MarkdownBlock(markdown=wide_table)])

    def test_the_markdown_texts_of_a_document_share_one_budget(self, mocker: MockerFixture) -> None:
        """Each text fits on its own, and together they pass the characters a document's Markdown may have."""
        _use_limits(mocker, max_markdown_characters=1500)
        first_notes = "First notes. " * 60
        second_notes = "Second notes. " * 60
        render_layout(blocks=[MarkdownBlock(markdown=first_notes)])
        with pytest.raises(MarkdownFormattingBudgetError, match="1,500 characters"):
            render_layout(blocks=[MarkdownBlock(markdown=first_notes), MarkdownBlock(markdown=second_notes)])
