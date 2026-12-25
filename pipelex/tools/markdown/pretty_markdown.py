"""Markdown as Rich shows it in a terminal and in the Pretty tab of a result's viewer page, within the conversion limit.

Rich reads Markdown with a parser of its own, so `pretty_markdown` hands it the tokens instead, parsed as Rich parses them
except that text fragments are joined in one pass (`join_text_fragments`). The text is charged to the Markdown allowance
for its characters, its tables and what they print, as a conversion to HTML is, and one past it is shown as written.

Rich is the `cli` extra, so it is imported when a text is rendered, never when this module is.
"""

from functools import cache
from typing import TYPE_CHECKING, Final, Union

from markdown_it import MarkdownIt

from pipelex.tools.markdown.exceptions import MarkdownTooLargeError
from pipelex.tools.markdown.markdown_parser import current_markdown_allowance, join_text_fragments
from pipelex.tools.misc.pretty import require_rich_for_rendering

if TYPE_CHECKING:
    from rich.markdown import Markdown
    from rich.text import Text

_FORMATTING: Final = "formatting Markdown for the pretty view"


@cache
def _pretty_parser() -> MarkdownIt:
    """The parser Rich builds for itself, with Pipelex's joining of text fragments."""
    parser = MarkdownIt().enable("strikethrough").enable("table")
    parser.inline.ruler2.at("fragments_join", join_text_fragments)
    return parser


def pretty_markdown(*, markdown_text: str) -> Union["Markdown", "Text"]:
    """A Markdown text formatted by Rich, or the text as written when it is past the allowance it is formatted under."""
    require_rich_for_rendering()
    from rich.markdown import Markdown
    from rich.text import Text

    try:
        parsed = current_markdown_allowance().parse(markdown_text=markdown_text, operation=_FORMATTING, parser=_pretty_parser())
    except MarkdownTooLargeError:
        return Text(markdown_text)
    markdown = Markdown("")
    markdown.markup = markdown_text
    markdown.parsed = parsed.tokens
    return markdown
