"""Page views are sized before they are drawn: a large page is drawn smaller, and a very long PDF is refused."""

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
from pipelex.tools.pdf.exceptions import PdfTooManyPagesError
from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from tests.unit.pipelex.tools.pdf.pdf_builder import blank_pages_pdf, pdf_data_url


def _limits(**overrides: int) -> PdfReadingConfig:
    return PDF_READING_FALLBACK.model_copy(update=overrides)


async def _page_view_sizes(*, pdf: bytes, dpi: int, limits: PdfReadingConfig) -> list[tuple[int, int]]:
    async def _keep_size(page_view: Image.Image) -> tuple[int, int]:  # ruff: ignore[unused-async]
        return page_view.size

    return await pypdfium2_renderer.render_page_views(pdf_input=pdf, dpi=dpi, limits=limits, store_page_view=_keep_size)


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

    async def test_page_views_past_their_document_limit_are_all_drawn_smaller_alike(self):
        sizes = await _page_view_sizes(
            pdf=blank_pages_pdf(page_sizes=[(100, 100), (100, 100), (100, 100)]),
            dpi=72,
            limits=_limits(max_page_views_pixels=12_000),
        )

        assert len(sizes) == 3
        assert len(set(sizes)) == 1
        assert sum(width * height for width, height in sizes) <= 12_000

    async def test_each_page_view_is_freed_before_the_next_page_is_drawn(self):
        stored: list[Image.Image] = []

        async def _check_previous_freed(page_view: Image.Image) -> None:  # ruff: ignore[unused-async]
            if stored:
                with pytest.raises(ValueError, match="closed image"):
                    stored[-1].getpixel((0, 0))
            stored.append(page_view)

        await pypdfium2_renderer.render_page_views(
            pdf_input=blank_pages_pdf(page_sizes=[(50, 50), (50, 50), (50, 50)]),
            dpi=72,
            limits=_limits(),
            store_page_view=_check_previous_freed,
        )

        assert len(stored) == 3

    async def test_a_pdf_with_more_pages_than_the_limit_is_refused_before_any_page_is_stored(self, mocker: MockerFixture):
        factory = mocker.MagicMock()
        mocker.patch("pipelex.cogt.content_generation.render_generate.pdf_reading_limits", return_value=_limits(max_page_views_pages=2))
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
        assert problem.get("params") == {"input": "report", "limit": 2, "size": 3}, problem
