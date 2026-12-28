"""Framework-agnostic page-view rendering leaf, sibling of ``img_gen_generate``.

Single home for "render a PDF's pages as images and store them": the direct
``ContentGenerator`` calls it inline; the Temporal ``act_render_page_views`` activity calls it
on a worker. Rendering and storage happen inside the leaf so large binary data never crosses a
Temporal workflow boundary — only URL-bearing ``ImageContent`` references are returned.
"""

from typing import TYPE_CHECKING

from pipelex.cogt.content_generation.assignment_models import RenderPageViewsAssignment
from pipelex.cogt.content_generation.dry_mock import dry_render_page_views
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.cogt.image.generated_image import GeneratedImageRawDetails
from pipelex.config import pdf_reading_limits
from pipelex.core.pipes.declared_item_count import dry_leaf_limits
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.tools.misc.file_fetch_utils import fetching_for_input
from pipelex.tools.misc.image_utils import ImageFormat
from pipelex.tools.pdf.exceptions import PdfDocumentUnreadableError, PdfTooManyPagesError
from pipelex.tools.uri.exceptions import UriContentTooLargeError

if TYPE_CHECKING:
    from PIL import Image


async def render_page_views_and_store(
    render_assignment: RenderPageViewsAssignment,
    *,
    generated_content_factory: GeneratedContentFactory,
) -> list[ImageContent]:
    """Render PDF pages as images, store them, and return lightweight ImageContent references.

    The DRY branch sits here, above both the pypdfium2 rendering and the store step, so a dry run
    performs no rendering and no storage IO (eng review D10). The read scope is authorized above it,
    so a dry run refuses what a live one would.
    """
    authorize_assignment_reads(job_metadata=render_assignment.job_metadata, uri_references=render_assignment.referenced_uris())
    if render_assignment.cogt_run_params.run_mode.is_dry:
        # A worker's activity runs this leaf with no scope open: its run's limits come from its job's metadata.
        with dry_leaf_limits(run_max_declared_item_count=render_assignment.job_metadata.run_metadata.max_declared_item_count):
            return dry_render_page_views()
    # Deferred import: avoid pulling the pdf rendering SDK at module-load time
    from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer  # ruff: ignore[import-outside-top-level]

    def _encode_page_view(  # kw-only: ignore
        page_view_image: "Image.Image",
    ) -> GeneratedImageRawDetails:
        # Run by the renderer in a worker thread, which frees the page's pixel buffer once this returns, before the
        # encoding is stored, so a long PDF or a slow store never holds more than one page bitmap.
        return GeneratedImageRawDetails.make_from_pil_image(page_view_image, image_format=ImageFormat.PNG)

    async def _store_page_view(  # kw-only: ignore
        raw_details: GeneratedImageRawDetails,
    ) -> ImageContent:
        return await generated_content_factory.make_image_content(
            storage_scope=render_assignment.job_metadata.run_metadata.storage_scope,
            raw_details=raw_details,
        )

    with fetching_for_input(input_name=render_assignment.input_name):
        try:
            return await pypdfium2_renderer.render_page_views_from_uri(
                pdf_uri=render_assignment.document_uri,
                dpi=render_assignment.page_views_dpi,
                limits=pdf_reading_limits(),
                encode_page_view=_encode_page_view,
                store_page_view=_store_page_view,
            )
        except (PdfDocumentUnreadableError, PdfTooManyPagesError, UriContentTooLargeError) as exc:
            if render_assignment.input_name is not None:
                exc.with_input(input_name=render_assignment.input_name)
            raise
