"""Rendering a finished run's output when the work policy refuses one of its texts.

The run succeeded, so a refusal to write its output as one format never costs the output: its JSON, which a program
loads, is written without indentation, and a text a person reads gives the policy's reason and advice in its place.
"""

import html
from collections.abc import Awaitable

from pipelex import log
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.system.exceptions import WorkRefusedError
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.structured_text import writing_json_compactly


async def render_output_json(*, content: StuffContent) -> str:
    """The output's JSON, without its indentation when the work policy refuses the indented text."""
    try:
        return await content.rendered_json_async()
    except WorkRefusedError:
        with writing_json_compactly():
            return await content.rendered_json_async()


async def rendered_or_refusal(*, render: Awaitable[str], is_html: bool) -> str:
    """The text `render` gives, or the reason and advice of the work policy that refused it."""
    try:
        return await render
    except WorkRefusedError as exc:
        log.warning("The work policy refused to render a run's output", fields=error_fields(exc=exc))
        return refusal_text(refusal=exc, is_html=is_html)


def refusal_text(*, refusal: WorkRefusedError, is_html: bool) -> str:
    """What a person reads in place of a text the work policy refused: its reason and its advice."""
    text = f"{refusal.reason} {refusal.advice}"
    return f"<p>{html.escape(text)}</p>" if is_html else f"{text}\n"
