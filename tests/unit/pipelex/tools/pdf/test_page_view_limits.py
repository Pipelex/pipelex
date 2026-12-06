"""Page views are sized before they are drawn: a large page is drawn smaller, and a very long PDF is refused."""

import asyncio
import threading

import pytest
from mthds.protocol.problem.registry import CoreCode
from PIL import Image
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.assignment_models import RenderPageViewsAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.render_generate import render_page_views_and_store
from pipelex.config import PDF_READING_FALLBACK
from pipelex.errors.problem import ProblemView
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.pdf import pypdfium2_renderer as renderer_module
from pipelex.tools.pdf.exceptions import PdfTooManyPagesError
from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from tests.unit.pipelex.tools.pdf.pdf_builder import blank_pages_pdf, pdf_data_url


def _limits(**overrides: int) -> PdfReadingConfig:
    return PDF_READING_FALLBACK.model_copy(update=overrides)


def _keep_size(page_view: Image.Image) -> tuple[int, int]:
    return page_view.size


async def _keep_encoded(page_view_size: tuple[int, int]) -> tuple[int, int]:  # ruff: ignore[unused-async]
    return page_view_size


async def _page_view_sizes(*, pdf: bytes, dpi: int, limits: PdfReadingConfig) -> list[tuple[int, int]]:
    return await pypdfium2_renderer.render_page_views(
        pdf_input=pdf, dpi=dpi, limits=limits, encode_page_view=_keep_size, store_page_view=_keep_encoded
    )


@pytest.mark.asyncio(loop_scope="class")
class TestPageViewLimits:
    async def test_a_page_within_the_limits_is_drawn_at_the_step_dpi(self):
        sizes = await _page_view_sizes(pdf=blank_pages_pdf(page_sizes=[(200, 100)]), dpi=144, limits=_limits())

        assert sizes == [(400, 200)]

    async def test_a_large_page_is_drawn_at_the_largest_scale_within_its_pixel_limit(self):
        sizes = await _page_view_sizes(pdf=blank_pages_pdf(page_sizes=[(400, 200)]), dpi=72, limits=_limits(max_page_view_pixels=20_000))

        [(width, height)] = sizes
        assert width * height <= 20_000
        assert width * height > 19_000
        assert abs(width - 2 * height) <= 2

    @pytest.mark.parametrize(
        ("page_sizes", "max_page_views_pixels", "expected_sizes"),
        [
            pytest.param([(100, 100)] * 3, 12_000, [(63, 63)] * 3, id="square-pages-shrink-alike"),
            pytest.param([(100, 1)] * 2, 2, [(1, 1)] * 2, id="the-rounded-sides-count-against-the-limit"),
        ],
    )
    async def test_page_views_past_their_document_limit_are_all_drawn_smaller_alike(
        self,
        page_sizes: list[tuple[int, int]],
        max_page_views_pixels: int,
        expected_sizes: list[tuple[int, int]],
    ):
        sizes = await _page_view_sizes(
            pdf=blank_pages_pdf(page_sizes=page_sizes), dpi=72, limits=_limits(max_page_views_pixels=max_page_views_pixels)
        )

        assert sizes == expected_sizes
        assert sum(width * height for width, height in sizes) <= max_page_views_pixels

    async def test_each_page_view_is_freed_before_it_is_stored(self):
        encoded: list[Image.Image] = []

        def _keep_image(page_view: Image.Image) -> Image.Image:
            encoded.append(page_view)
            return page_view

        async def _check_freed(page_view: Image.Image) -> None:  # ruff: ignore[unused-async]
            with pytest.raises(ValueError, match="closed image"):
                page_view.getpixel((0, 0))

        await pypdfium2_renderer.render_page_views(
            pdf_input=blank_pages_pdf(page_sizes=[(50, 50), (50, 50), (50, 50)]),
            dpi=72,
            limits=_limits(),
            encode_page_view=_keep_image,
            store_page_view=_check_freed,
        )

        assert len(encoded) == 3

    async def test_a_cancelled_render_closes_the_document_only_once_the_page_being_drawn_is_done(self, mocker: MockerFixture):
        drawing_started = threading.Event()
        release_drawing = threading.Event()
        events: list[str] = []
        original_render = renderer_module.PyPdfium2Renderer._render_page_sync  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]

        def _slow_render(**kwargs: object) -> Image.Image:
            drawing_started.set()
            release_drawing.wait(timeout=10)
            page_view = original_render(**kwargs)  # type: ignore[arg-type]
            events.append("page drawn")
            return page_view

        mocker.patch.object(renderer_module.PyPdfium2Renderer, "_render_page_sync", side_effect=_slow_render)

        def _record_close(_pdf_doc: object) -> None:
            events.append("closed")

        close_document = mocker.patch.object(renderer_module.pdfium.PdfDocument, "close", autospec=True, side_effect=_record_close)
        task = asyncio.create_task(_page_view_sizes(pdf=blank_pages_pdf(page_sizes=[(50, 50)]), dpi=72, limits=_limits()))
        await asyncio.to_thread(drawing_started.wait, 10)

        task.cancel()
        await asyncio.sleep(0.05)
        release_drawing.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == ["page drawn", "closed"]
        close_document.assert_called_once()

    @pytest.mark.parametrize(
        ("limit_overrides", "expected_limit"),
        [
            pytest.param({"max_page_views_pages": 2}, 2, id="past-the-page-limit"),
            pytest.param({"max_page_views_pixels": 2}, 2, id="past-one-pixel-per-page"),
        ],
    )
    async def test_a_pdf_with_more_pages_than_the_limits_draw_is_refused_before_any_page_is_stored(
        self,
        mocker: MockerFixture,
        limit_overrides: dict[str, int],
        expected_limit: int,
    ):
        factory = mocker.MagicMock()
        mocker.patch("pipelex.cogt.content_generation.render_generate.pdf_reading_limits", return_value=_limits(**limit_overrides))
        assignment = RenderPageViewsAssignment(
            job_metadata=JobMetadata(
                run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="u", pipeline_run_id="run_page_view_limits")
            ),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            document_uri=pdf_data_url(data=blank_pages_pdf(page_sizes=[(50, 50), (50, 50), (50, 50)])),
            page_views_dpi=72,
            input_name="report",
        )

        with pytest.raises(PdfTooManyPagesError) as exc_info:
            await render_page_views_and_store(render_assignment=assignment, generated_content_factory=factory)

        factory.make_image_content.assert_not_called()
        problem = exc_info.value.to_problem(view=ProblemView.CALLER).to_wire()
        assert problem["code"] == CoreCode.INPUT_TOO_LARGE
        assert problem.get("params") == {"input": "report", "limit": expected_limit, "size": 3}, problem
