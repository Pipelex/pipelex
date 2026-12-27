"""Standalone HTML viewer rendering for Stuff content.

This module renders a Stuff object as a standalone HTML viewer page
with format tabs (HTML/JSON/Pretty) and action buttons (copy, download, open external).
"""

from kajson import dumps

from pipelex.core.stuffs.output_html import render_output_html
from pipelex.core.stuffs.stuff import Stuff
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_async
from pipelex.tools.jinja2.jinja2_template_registry import TemplateRegistry
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.markdown.markdown_parser import sharing_markdown_allowance
from pipelex.tools.misc.pretty import PRETTY_WIDTH_FOR_EXPORT
from pipelex.tools.misc.rich_extra import is_rich_installed

# Template registry key
_STUFF_VIEWER_TEMPLATE_KEY = "stuff/stuff_viewer.html.jinja2"


async def render_stuff_viewer(
    stuff: Stuff,
    *,
    title: str | None = None,
    subtitle: str | None = None,
) -> str:
    """Render a Stuff object as a standalone HTML viewer page.

    Creates an HTML page with format tabs (HTML/JSON/Pretty) and action buttons
    (copy, download, open external). Uses the shared templates for consistent
    styling with graph visualizations.

    Args:
        stuff: The Stuff object to render.
        title: Page title. Defaults to the stuff's title.
        subtitle: Optional subtitle (e.g., concept info).

    Returns:
        Complete HTML page as a string.
    """
    # Prepare title
    display_title = title or stuff.title
    display_subtitle = subtitle or f"Concept: {stuff.concept.code}"

    # Get content data in various formats
    stuff_data = stuff.content.smart_dump()
    # The Pretty tab is Rich's text rendering, and Rich is the `cli` extra: without it the tab shows the JSON,
    # which is the fallback the page already has for a missing text rendering. The texts of one output are formatted
    # as Markdown there under one allowance, those past it shown as written.
    with sharing_markdown_allowance():
        stuff_data_text = stuff.content.rendered_pretty_text(width=PRETTY_WIDTH_FOR_EXPORT) if is_rich_installed() else None
    stuff_data_html = await render_output_html(content=stuff.content)
    content_type = stuff.content.content_type

    # Determine HTML tab label based on content type
    html_tab_label = _get_html_tab_label(content_type)

    # Get template and render
    template_source = TemplateRegistry.get(_STUFF_VIEWER_TEMPLATE_KEY)
    return await render_jinja2_async(
        template_source=template_source,
        template_category=TemplateCategory.HTML,
        templating_context={
            "title": display_title,
            "subtitle": display_subtitle,
            "html_tab_label": html_tab_label,
            "stuff_data_json": dumps(stuff_data),
            "stuff_data_text_json": dumps(stuff_data_text),
            "stuff_data_html_json": dumps(stuff_data_html),
            "content_type_json": dumps(content_type),
        },
        use_registry=True,
    )


def _get_html_tab_label(content_type: str | None) -> str:
    """Get the appropriate tab label based on content type."""
    if content_type == "application/pdf":
        return "PDF"
    if content_type and content_type.startswith("image/"):
        return "Image"
    return "HTML"
