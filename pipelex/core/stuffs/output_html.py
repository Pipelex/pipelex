"""The HTML a person reads of a run's main output, written whatever the size of the Markdown the output holds.

Formatting Markdown as HTML is bounded (`[runtime.markdown_conversion]`), and the Markdown values one output holds are
bounded together, since they are written into one page. An output past the bound belongs to a run that succeeded, so its
HTML is never left out: it says that the output is shown as plain text, and shows the output's Markdown as written, every
character escaped, at a size that follows the Markdown's own. The output's other files are written as usual.

The code that writes a run's result for a person calls it: a delivery, the viewer page and the local `pipelex run` and
`pipelex-agent run`.
"""

import html
from typing import Final, NamedTuple

from pipelex import log
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.markdown.exceptions import MarkdownTooLargeError
from pipelex.tools.markdown.markdown_parser import sharing_markdown_allowance

UNFORMATTED_OUTPUT_NOTICE: Final = "This output holds more Markdown than can be formatted as HTML, so it is shown as plain text."


class OutputHtml(NamedTuple):
    """An output's HTML, and whether its Markdown is formatted in it or shown as plain text."""

    html: str
    is_formatted: bool


async def render_output_html(*, content: StuffContent) -> OutputHtml:
    """The HTML of a run's output, or its Markdown as escaped plain text when it holds more Markdown than can be formatted."""
    try:
        with sharing_markdown_allowance():
            return OutputHtml(html=await content.rendered_html_async(), is_formatted=True)
    except MarkdownTooLargeError as exc:
        log.info("A run's output holds too much Markdown to format as HTML and is shown as text", fields=error_fields(exc=exc))
    markdown_text = await content.rendered_markdown_async()
    return OutputHtml(html=f"<p>{UNFORMATTED_OUTPUT_NOTICE}</p>\n<pre>{html.escape(markdown_text)}</pre>", is_formatted=False)
