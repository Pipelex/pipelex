"""Unit tests for the ``run_mode == DRY`` branch in the page-view render leaf (render_generate).

The DRY branch sits above both the pypdfium2 rendering and the store step (eng review D10): a dry
run renders nothing and stores nothing, returning ``nb_extract_pages`` URL-only page-view mocks.
"""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.assignment_models import RenderPageViewsAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.render_generate import render_page_views_and_store
from pipelex.config import get_config
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.misc.exceptions import RemoteFileFetchError


class TestRenderGenerateDryBranch:
    def _assignment(self, *, run_mode: PipeRunMode, input_name: str | None = None) -> RenderPageViewsAssignment:
        return RenderPageViewsAssignment(
            job_metadata=JobMetadata(
                run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="u", pipeline_run_id="run_render_dry")
            ),
            cogt_run_params=CogtRunParams(run_mode=run_mode),
            document_uri="file:///tmp/doc.pdf",
            page_views_dpi=72,
            input_name=input_name,
        )

    @pytest.mark.asyncio
    async def test_dry_mocks_page_views_without_rendering_or_storage(self, mocker: MockerFixture) -> None:
        """DRY: nb_extract_pages URL-only page-view mocks, no pdf rendering, no storage IO."""
        factory = mocker.MagicMock()

        page_views = await render_page_views_and_store(
            render_assignment=self._assignment(run_mode=PipeRunMode.DRY),
            generated_content_factory=factory,
        )

        factory.make_image_content.assert_not_called()
        assert len(page_views) == get_config().inference.dry_run.nb_extract_pages
        assert all(page_view.url for page_view in page_views)

    @pytest.mark.asyncio
    async def test_live_renders_and_stores(self, mocker: MockerFixture) -> None:
        """LIVE keeps the real path: pypdfium2 renders, factory stores each page view."""
        pil_image = mocker.MagicMock()

        async def _render_two_pages(*, encode_page_view: Any, store_page_view: Any, **_kwargs: Any) -> list[Any]:
            return [await store_page_view(encode_page_view(pil_image)), await store_page_view(encode_page_view(pil_image))]

        mocker.patch(
            "pipelex.tools.pdf.pypdfium2_renderer.pypdfium2_renderer.render_page_views_from_uri",
            new=mocker.AsyncMock(side_effect=_render_two_pages),
        )
        mocker.patch(
            "pipelex.cogt.content_generation.render_generate.GeneratedImageRawDetails.make_from_pil_image",
            return_value=mocker.MagicMock(),
        )
        factory = mocker.MagicMock()
        factory.make_image_content = mocker.AsyncMock(return_value=mocker.MagicMock())

        page_views = await render_page_views_and_store(
            render_assignment=self._assignment(run_mode=PipeRunMode.LIVE),
            generated_content_factory=factory,
        )

        assert len(page_views) == 2
        assert factory.make_image_content.await_count == 2

    @pytest.mark.asyncio
    async def test_a_failed_fetch_names_the_input_the_document_came_from(self, mocker: MockerFixture) -> None:
        """The document's URL could not be fetched: the failure names the input, which the assignment carries, never the URL."""
        mocker.patch(
            "pipelex.tools.pdf.pypdfium2_renderer.pypdfium2_renderer.render_page_views_from_uri",
            new=mocker.AsyncMock(side_effect=RemoteFileFetchError("Could not fetch a remote file", host="files.example.com")),
        )

        with pytest.raises(RemoteFileFetchError) as exc_info:
            await render_page_views_and_store(
                render_assignment=self._assignment(run_mode=PipeRunMode.LIVE, input_name="contracts[1]"),
                generated_content_factory=mocker.MagicMock(),
            )

        assert exc_info.value.input_name == "contracts[1]"
