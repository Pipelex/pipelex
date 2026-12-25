"""The lines of a Markdown text that are certainly inside a code block between fences, found without parsing it.

`table_cells_bound` counts a text's table cells from its lines, before markdown-it parses them, and must never count fewer
than the parser makes. A code block's lines make no table, however much they look like one, so they are left out of the
count, but only those of a fence that hides no table in any reading of the text: a fence taken for one that opens, or
that stays open, while markdown-it reads it otherwise would hide the tables after it.

What is not known from the lines alone is the container a line is in, a list item or a block quote, whose indentation
decides whether a fence opens, closes or is only text. Take a fence indented by `k` columns, in a container whose content
starts at column `b`, which is at most `k`, since a line indented less leaves the container. It opens a code block when
`k` is under `b + 4`, and is otherwise indented code or the rest of a paragraph, as is every line indented as much. So:

- while every line that is not blank is indented by `k` or more, none of them is in a table, in either reading;
- a closing fence indented by exactly `k` closes the code block if there is one, so the text after it reads the same;
- a fence at column 0 leaves every container, so it opens a code block for certain, over lines indented in any way, until
  a closing fence indented by under four columns or the end of the text.

Anything else leaves the readings apart: a line indented by less than its fence, a closing fence indented by up to
three columns more, a fence written on the line of a list item's marker, one in what may be an HTML block, where it is
text to a parser that reads raw HTML, or one whose info string holds a `|`, which is a table's header over a delimiter
row. From such a line on, no line is left out. A fence written after a `>` is no reason to stop, since its code block
ends with its quote at the latest; its lines are counted as they stand.

The scan reads each line once.
"""

import re
from collections.abc import Sequence
from typing import Final, NamedTuple

# A fence that may open a code block: an info string after backticks holds no backtick, one after tildes holds anything.
_OPENING_FENCE: Final = re.compile(r"`{3,}[^`]*|~{3,}.*", re.DOTALL)

# What a list item's marker is, written once or more before what the line holds. A `>` among them starts a quote.
_LIST_MARKERS: Final = re.compile(r"(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)+")

# Every character a line can hold before the content of the containers it is in.
_CONTAINER_CHARACTERS: Final = " \t>-+*.)0123456789"

# An HTML tag that may start a block ending at the next blank line, whatever its name.
_HTML_TAG: Final = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?=[\s/>]|$)")

# The HTML blocks that run over blank lines, each with what starts it and what the line it ends at holds, as in CommonMark.
_LONG_HTML_BLOCKS: Final[tuple[tuple[re.Pattern[str], re.Pattern[str]], ...]] = (
    (re.compile(r"<(?:script|pre|style|textarea)(?=\s|>|$)", re.IGNORECASE), re.compile(r"</(?:script|pre|style|textarea)>", re.IGNORECASE)),
    (re.compile(r"<!--"), re.compile(r"-->")),
    (re.compile(r"<\?"), re.compile(r"\?>")),
    (re.compile(r"<![A-Z]"), re.compile(r">")),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
)

# A line indented by this many columns more than its container is indented code, never a fence.
_CODE_INDENT: Final = 4

_TAB_STOP: Final = 4


class _OpenFence(NamedTuple):
    marker: str
    length: int
    indent: int

    def is_closed_by(self, *, content: str) -> bool:
        """Whether a line's content, its indentation aside, is a closing fence of this one."""
        fence = content.rstrip(" \t")
        return len(fence) >= self.length and not fence.strip(self.marker)


def without_fenced_lines(*, lines: Sequence[str]) -> list[str]:
    """The lines of a text, those certainly in a fenced code block emptied, its fences included."""
    kept: list[str] = []
    open_fence: _OpenFence | None = None
    html = _PossibleHtml()
    for index, line in enumerate(lines):
        content = line.lstrip(" \t")
        if open_fence is None:
            html.read(line=line)
            opening = _opening_fence(line=line, content=content)
            if opening is not None and not html.is_possible and "|" not in content:
                open_fence = opening
                kept.append("")
                continue
            if opening is not None or _opens_after_a_list_marker(content=content):
                return [*kept, *lines[index:]]
            kept.append(line)
            continue
        if content:
            indent = _indent_of(line=line, content=content)
            if indent < open_fence.indent:
                return [*kept, *lines[index:]]
            if indent < open_fence.indent + _CODE_INDENT and open_fence.is_closed_by(content=content):
                if indent > open_fence.indent > 0:
                    return [*kept, *lines[index:]]
                open_fence = None
        kept.append("")
    return kept


class _PossibleHtml:
    """Whether the line last read may be in an HTML block: never missed, though a line may be taken for one that is not."""

    __slots__ = ("_is_in_short_block", "_long_block_ends")

    def __init__(self) -> None:
        self._is_in_short_block = False
        self._long_block_ends: set[re.Pattern[str]] = set()

    @property
    def is_possible(self) -> bool:
        return self._is_in_short_block or bool(self._long_block_ends)

    def read(self, *, line: str) -> None:
        if not line.strip(" \t"):
            self._is_in_short_block = False
        if self._long_block_ends:
            self._long_block_ends = {end for end in self._long_block_ends if not end.search(line)}
        content = line.lstrip(_CONTAINER_CHARACTERS)
        if not content.startswith("<"):
            return
        if _HTML_TAG.match(content):
            self._is_in_short_block = True
        for start, end in _LONG_HTML_BLOCKS:
            if start.match(content) and not end.search(content):
                self._long_block_ends.add(end)


def _opening_fence(*, line: str, content: str) -> _OpenFence | None:
    match = _OPENING_FENCE.fullmatch(content)
    if match is None:
        return None
    marker = content[0]
    return _OpenFence(marker=marker, length=len(content) - len(content.lstrip(marker)), indent=_indent_of(line=line, content=content))


def _opens_after_a_list_marker(*, content: str) -> bool:
    markers = _LIST_MARKERS.match(content)
    return markers is not None and _OPENING_FENCE.fullmatch(content, markers.end()) is not None


def _indent_of(*, line: str, content: str) -> int:
    """The columns of a line's indentation, a tab reaching the next multiple of four."""
    indent = 0
    for character in line[: len(line) - len(content)]:
        indent += _TAB_STOP - indent % _TAB_STOP if character == "\t" else 1
    return indent
