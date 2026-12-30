"""The one Markdown parser Pipelex formats Markdown with, whatever it turns it into.

The `markdown` filter of HTML templates, the `Markdown` concept's HTML view and the built-in PDF engine all
read Markdown an LLM or a person wrote, so they parse it the same way, here:

- CommonMark, with tables and strikethrough, which LLM reports use;
- raw HTML disabled, so HTML inside the Markdown shows as text rather than entering the document;
- bare URLs linked, but only those with a scheme: markdown-it's default fuzzy matching links `README.md` to
  `http://README.md` and `config.py` to `http://config.py`, `.md` and `.py` being country domains, so fuzzy
  links and fuzzy emails are off, and `www.` addresses and bare emails stay text.

The parser joins the text fragments emphasis leaves behind in one pass (`join_text_fragments`), where
markdown-it's own rule holds a copy of every prefix of a run of fragments at once: 64,000 characters of
unclosed `**a ` peaked at 1.5 GB with it and at 19 MB with this one, for the same tokens. It links a bare URL without
reading the whole line again at each `://` (`link_bare_url`), for the same tokens too, except in a link whose text
holds a URL, which markdown-it-py reads otherwise from 4.4. It reads a link or an image without going
through the same text again for each opening bracket (`markdown_link_rules.py`), for the same tokens. The addresses that
start with `//` or `mailto:`, linked once the text is parsed, are found without matching again the text of one already
found (`link_remaining_addresses`), for the same tokens.

A conversion to HTML that a template sets off is charged to that template's render budget
(`jinja2_render_budget.py`), wherever it happens: the `markdown` filter, and markupsafe's `__html__`, which
converts a Markdown value whenever an HTML template prints, joins or formats one. It costs far more than the
bytes it produces, and can produce far more than it reads, so it is charged before it parses, for every
character of its source and every cell of its tables (`table_cells_bound`), since the table rule pads a short
row with empty cells; and its output, bounded from the parsed tokens (`html_length_bound`), must fit what is
left before it renders, since a reference link's destination and title are written once and printed at
every link that uses the reference. The formatting a document engine prints from (`markdown_formatting.py`) is
charged the same way, so both parse through `charged_parse`, which holds that order.

Outside any template render, a conversion spends from a `MarkdownAllowance`: about a number of characters, each table
cell counting as several and the output counting too. The HTML conversion takes the one shared at the time
(`sharing_markdown_allowance`), which is how the Markdown values of one output, or the Markdown blocks of one printed
document, are bounded together, and one of its own otherwise, sized by `[runtime.markdown_conversion]`; the built-in PDF
engine gives each document its own. A text past its allowance is refused with `MarkdownTooLargeError`.

A converter that walks the syntax tree rather than the flat tokens, the built-in PDF engine and that formatting,
builds it with `markdown_syntax_tree`, which caps how deep inline markup nests first (`cap_inline_nesting`):
markdown-it caps the nesting of blocks, but not that of emphasis, and the tree and every walk of it recurse once
per level, so four hundred nested `*a ` would overflow Python's stack.
"""

import re
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple, Protocol, cast

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markdown_it.tree import SyntaxTreeNode
from typing_extensions import override

from pipelex.tools.jinja2.jinja2_render_budget import (
    MARKDOWN_UNITS_PER_CHARACTER,
    BudgetKind,
    RenderBudget,
    RenderBudgetExceededError,
    active_render_budget,
)
from pipelex.tools.markdown.exceptions import MarkdownParserDependencyError, MarkdownTooLargeError
from pipelex.tools.markdown.markdown_conversion_config import markdown_conversion_limits_slot
from pipelex.tools.markdown.markdown_link_rules import link_text, show_image

if TYPE_CHECKING:
    from markdown_it.rules_inline import StateInline

_CONVERTING: Final = "converting Markdown to HTML"

# What the renderer writes around one token at most, besides its tag name: `<`, `</`, `>`, ` /`, a line
# feed, and for a code block `<pre><code class="language-">` and `</code></pre>`.
_TOKEN_MARKUP_UNITS: Final = 48

# The factor by which escaping can grow a text: `"` becomes `&quot;`.
_ESCAPE_FACTOR: Final = 6

# What a `MarkdownAllowance` charges for a table cell, as that many characters: parsing a cell takes about ten
# microseconds and a kilobyte of tokens, several times what a character of the densest text measured takes.
ALLOWANCE_CHARACTERS_PER_CELL: Final = 4

# What a `MarkdownAllowance` charges for each character of the output's bound, so 128 of them cost what a character of
# the source does: a report's output, bounded at about twenty characters for one of its source, adds about a seventh to
# its cost, while an allowance of 500,000 characters never makes more than about 64 million characters of bound.
_ALLOWANCE_UNITS_PER_OUTPUT_CHARACTER: Final = MARKDOWN_UNITS_PER_CHARACTER // 128

# markdown-it's line endings (its `normalize` rule), and nothing else: `str.splitlines` would also break at
# characters markdown-it keeps inside a line. A text cut at these has the lines a parsed token's `map` counts.
LINE_ENDING: Final = re.compile(r"\r\n?|\n")

# The schemes linkify-it links before a `://`, at the end of a text and after no other character of a scheme. They are read
# in as many of the text's last characters as the longest one has, and one more.
_LINKED_SCHEME: Final = re.compile(r"(?:^|[^a-z0-9.+-])(https?|ftp)$", re.IGNORECASE)
_SCHEME_LOOK_BACK: Final = len("https") + 1

_EMAIL_SCHEME: Final = "mailto:"

# An opening bracket and the text after it up to what no linked URL holds: a space or a control character, as linkify-it-py lists them.
_TEXT_FROM_BRACKET: Final = re.compile(r"[(\[{][^\x00-\x20\x7f-\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*")
_BRACKET_PAIRS: Final = (("(", ")"), ("[", "]"), ("{", "}"))
# Where the state of an inline parse keeps the text its URLs are matched in.
_URL_TEXT_ATTRIBUTE: Final = "pipelex_url_text"

# What a table's delimiter row is made of, once its container's indentation and `>` markers are left out.
_DELIMITER_ROW_CHARACTERS: Final = frozenset("|-: \t")

# How deep inline markup may nest in a syntax tree, emphasis inside emphasis inside a link, an image's alt text one
# level below the image: far beyond what a written text nests, and far within Python's stack for a walk of the tree.
MAX_INLINE_NESTING: Final = 50


@cache
def get_markdown_parser() -> MarkdownIt:
    """The shared parser, built once. Parsing and rendering keep no state between calls, so it is shared freely."""
    parser = MarkdownIt("commonmark", {"html": False, "linkify": True}).enable(["table", "strikethrough", "linkify"])
    linkify = parser.linkify
    if linkify is None:
        msg = "markdown-it-py found no linkify-it-py: Pipelex requires markdown-it-py[linkify]."
        raise MarkdownParserDependencyError(msg)
    linkify.set({"fuzzy_link": False, "fuzzy_email": False})  # pyright: ignore[reportUnknownMemberType]
    parser.inline.ruler.at("linkify", link_bare_url)
    parser.inline.ruler.at("link", link_text)
    parser.inline.ruler.at("image", show_image)
    parser.core.ruler.at("linkify", link_remaining_addresses)
    parser.inline.ruler2.at("fragments_join", join_text_fragments)
    return parser


def link_bare_url(state: "StateInline", silent: bool) -> bool:  # kw-only: ignore
    """markdown-it's inline `linkify`, linking a URL from its `://` without reading the text around it again.

    At each `://`, markdown-it's rule searches all the text read since the last token for a scheme at its end, and copies
    the rest of the text to match the URL in it, so a line of them takes time growing with the square of its length. Here
    the search reads back no further than the longest scheme linked, and the URL is matched in place, in a text where no
    bracket is searched for its closing one in vain (`_url_text`).

    A link's text is first read to find the bracket that closes it. The pending text is then the one before the link, so no
    URL is found in the link's text unless the text before it ends with the same scheme, as in markdown-it-py up to 4.3.
    From 4.4 its rule finds one as soon as enough text precedes the link, and a URL that runs past the bracket then undoes
    the link: `[http://a.b/"](/c)"` is a link to `/c` after `a `, and is not after `abcd `. Here it is one after both.
    """
    linkify = state.md.linkify
    if linkify is None or state.linkLevel > 0 or state.pos + 3 > state.posMax or not state.src.startswith("://", state.pos):
        return False
    scheme_match = _LINKED_SCHEME.search(state.pending[-_SCHEME_LOOK_BACK:])
    if scheme_match is None:
        return False
    scheme = scheme_match.group(1)
    if not state.src.startswith(scheme, state.pos - len(scheme)):
        # Inside a link's text, which is first read without keeping it, the pending text is the one before the link.
        return False
    after_colon = state.pos + 1
    length = cast("int", linkify.test_schema_at(_url_text(state=state), f"{scheme}:", after_colon))  # pyright: ignore[reportUnknownMemberType]
    if not length:
        return False
    # A `*` at the end of a URL closes an emphasis.
    url = state.src[state.pos - len(scheme) : after_colon + length].rstrip("*")
    full_url = state.md.normalizeLink(url)
    if not state.md.validateLink(full_url):
        return False
    if not silent:
        state.pending = state.pending[: -len(scheme)]
        opening = state.push("link_open", "a", 1)
        opening.attrs = {"href": full_url}
        opening.markup = "linkify"
        opening.info = "auto"
        text = state.push("text", "", 0)
        text.content = state.md.normalizeLinkText(url)
        closing = state.push("link_close", "a", -1)
        closing.markup = "linkify"
        closing.info = "auto"
    state.pos += len(url) - len(scheme)
    return True


def link_remaining_addresses(state: StateCore) -> None:  # kw-only: ignore - markdown-it calls its rules by position
    """markdown-it's core `linkify`, linking in the parsed text the addresses its inline rule leaves, in time proportional to the text.

    They are those that start with `//` or `mailto:`, and a few with another scheme. For each text token holding one,
    markdown-it's rule copies the whole list of tokens to put the link in it. Here the new list is made once, from its end as
    markdown-it goes through it. With raw HTML disabled, no token is an HTML link, whose text would have to be left as it is.
    """
    linkify = state.md.linkify
    if linkify is None:
        return
    for inline_token in state.tokens:
        if inline_token.type != "inline" or not linkify.pretest(inline_token.content):  # pyright: ignore[reportUnknownMemberType]
            continue
        tokens = inline_token.children or []
        linked_from_end: list[Token] = []
        index = len(tokens)
        while index > 0:
            index -= 1
            token = tokens[index]
            if token.type == "link_close":
                # The text of a link holds no other.
                linked_from_end.append(token)
                index -= 1
                while tokens[index].level != token.level and tokens[index].type != "link_open":
                    linked_from_end.append(tokens[index])
                    index -= 1
                linked_from_end.append(tokens[index])
            elif token.type == "text":
                # After an escaped character, what starts the text is no address: `http\://a.b` is written not to be one.
                follows_escape = index > 0 and tokens[index - 1].type == "text_special"
                linked_from_end.extend(reversed(_with_addresses_linked(token=token, follows_escape=follows_escape, state=state, linkify=linkify)))
            else:
                linked_from_end.append(token)
        linked_from_end.reverse()
        inline_token.children = linked_from_end


def _with_addresses_linked(*, token: Token, follows_escape: bool, state: StateCore, linkify: Any) -> list[Token]:
    """The tokens a text token becomes once the addresses in it are linked: itself alone when it holds none."""
    text = token.content
    linked: list[Token] = []
    end_of_last = 0
    for start, end in _address_spans(text=text, linkify=linkify):
        if start == 0 and follows_escape:
            continue
        address = text[start:end]
        full_url = state.md.normalizeLink(address)
        if not state.md.validateLink(full_url):
            continue
        if start > end_of_last:
            linked.append(Token("text", "", 0, content=text[end_of_last:start], level=token.level))
        linked.append(Token("link_open", "a", 1, attrs={"href": full_url}, level=token.level, markup="linkify", info="auto"))
        linked.append(Token("text", "", 0, content=_address_text(address=address, state=state), level=token.level + 1))
        linked.append(Token("link_close", "a", -1, level=token.level, markup="linkify", info="auto"))
        end_of_last = end
    if not linked:
        return [token]
    if end_of_last < len(text):
        linked.append(Token("text", "", 0, content=text[end_of_last:], level=token.level))
    return linked


def _address_text(*, address: str, state: StateCore) -> str:
    """An address as a link shows it: an email's is normalized after one more `mailto:`, as markdown-it does it."""
    if address[: len(_EMAIL_SCHEME)].lower() == _EMAIL_SCHEME:
        return state.md.normalizeLinkText(_EMAIL_SCHEME + address).removeprefix(_EMAIL_SCHEME)
    return state.md.normalizeLinkText(address)


def _address_spans(*, text: str, linkify: Any) -> Generator[tuple[int, int], None, None]:
    """Where each address of a text starts and ends, the ones `LinkifyIt.match` finds when it looks for those with a scheme alone.

    linkify-it-py matches an address at each scheme it finds, those within an address already found included, up to the next
    space each time, and only then drops the ones it has no use for. Here one is matched only where it can be kept.
    `linkify` is a `LinkifyIt`, which has no types.
    """
    url_text = _without_unclosed_brackets(text=text)
    end_of_last = 0
    schemes = re.finditer(linkify.re["schema_search"], text, flags=re.IGNORECASE)
    for found in schemes:
        scheme = found.group(2)
        start, after_scheme = found.span(2)
        # What starts within the last address, or at the `//` of a scheme linkify-it does not know, is no address.
        if start < end_of_last or (scheme == "//" and text[max(start - 1, 0) : start] in {":", "/"}):
            continue
        length = cast("int", linkify.test_schema_at(url_text, scheme, after_scheme))
        if length:
            end_of_last = after_scheme + length
            yield start, end_of_last


def _url_text(*, state: "StateInline") -> str:
    """The inline text as its URLs are matched in it, made once for all of them and kept with the state of the parse."""
    url_text: str | None = getattr(state, _URL_TEXT_ATTRIBUTE, None)
    if url_text is None:
        url_text = _without_unclosed_brackets(text=state.src)
        setattr(state, _URL_TEXT_ATTRIBUTE, url_text)
    return url_text


def _without_unclosed_brackets(*, text: str) -> str:
    """A text of the same length in which linkify-it-py matches the same URLs, each bracket nothing closes written as its closing one.

    A URL holds a bracket when its closing one comes before the next space, and ends at one that nothing closes, which
    linkify-it-py finds out by reading on to that space, from each such bracket. A closing bracket ends a URL in the same
    place at once, and its pattern tells the two apart nowhere else.
    """
    return _TEXT_FROM_BRACKET.sub(_with_its_brackets_closed, text)


def _with_its_brackets_closed(found: re.Match[str]) -> str:  # kw-only: ignore - re.sub passes the match by position
    text = found.group()
    for opening, closing in _BRACKET_PAIRS:
        # Nothing closes the brackets opened after the last closing one.
        after_last = text.rfind(closing) + 1
        if text.find(opening, after_last) != -1:
            text = text[:after_last] + text[after_last:].replace(opening, closing)
    return text


def join_text_fragments(state: "StateInline") -> None:
    """markdown-it's `fragments_join`, joining each run of adjacent text tokens once instead of pair by pair.

    Emphasis and strikethrough leave each unmatched delimiter as a text token of its own, which this joins
    with the text around it, and it recalculates every token's level, since emphasis turned some text tokens
    into tags. The last token of each run keeps the run's text, as with markdown-it's rule, which joins a run
    pair by pair and leaves every token of it holding the text joined so far until the run is dropped.
    """
    tokens = state.tokens
    count = len(tokens)
    kept: list[Token] = []
    run: list[str] = []
    level = 0
    for index, token in enumerate(tokens):
        if token.nesting < 0:
            level -= 1
        token.level = level
        if token.nesting > 0:
            level += 1
        if token.type == "text" and index + 1 < count and tokens[index + 1].type == "text":
            run.append(token.content)
            continue
        if run:
            run.append(token.content)
            token.content = "".join(run)
            run.clear()
        kept.append(token)
    tokens[:] = kept


def render_markdown_as_html(markdown_text: str) -> str:
    """Markdown as an HTML fragment, with any raw HTML in the source escaped.

    Inside a template render, the conversion is charged to the render's budget, which refuses it with
    `RenderBudgetExceededError` before it parses a source, or renders an output, larger than what is left. Outside
    one, it spends from the allowance shared at the time (`sharing_markdown_allowance`), or from one of its own.

    Raises:
        RenderBudgetExceededError: inside a template render, the conversion would overdraw the render's budget.
        MarkdownTooLargeError: outside any render, the conversion would pass its allowance.
    """
    parser = get_markdown_parser()
    budget = active_render_budget()
    if budget is None:
        allowed = current_markdown_allowance().parse(markdown_text=markdown_text, operation=_CONVERTING)
        html: str = parser.renderer.render(allowed.tokens, parser.options, allowed.env)
        return html
    parsed = charged_parse(markdown_text=markdown_text, budget=budget, operation=_CONVERTING, output_bound=html_length_bound)
    rendered: str = parser.renderer.render(parsed.tokens, parser.options, parsed.env)
    budget.charge(units=len(rendered), operation=_CONVERTING, kind=BudgetKind.OUTPUT)
    return rendered


class TokensBound(Protocol):
    """At most the work units of what a conversion builds out of parsed tokens, taken without building it."""

    def __call__(self, *, tokens: Sequence[Token]) -> int: ...


class ParsedMarkdown(NamedTuple):
    """A Markdown text's tokens, the environment the parser filled, holding its reference definitions, and what it was charged.

    `source_units` is what its characters and its tables' cells were charged before the parse, and `output_units` the
    bound of what the conversion builds out of its tokens.
    """

    tokens: list[Token]
    env: dict[str, Any]
    source_units: int
    output_units: int


def charged_parse(
    *,
    markdown_text: str,
    budget: RenderBudget,
    operation: str,
    output_bound: TokensBound,
    cell_units: int = MARKDOWN_UNITS_PER_CHARACTER,
    parser: MarkdownIt | None = None,
) -> ParsedMarkdown:
    """Parse a Markdown text for a conversion charged to `budget`, refusing it at the first step the budget cannot afford.

    In this order: its length, before anything reads it, since the table scan reads every line; then the cells of its
    tables, before the parser pads them (`table_cells_bound`), at `cell_units` each; then the parse; and then what the conversion builds out
    of the tokens, bounded from them by `output_bound`, must fit what is left. The caller builds its output and
    charges what it built. The parser is Pipelex's own (`get_markdown_parser`) unless another is given.

    Raises:
        RenderBudgetExceededError: a step would overdraw the budget, `operation` naming the conversion.
    """
    text_units = MARKDOWN_UNITS_PER_CHARACTER * len(markdown_text)
    budget.charge(units=text_units, operation=operation, kind=BudgetKind.OUTPUT)
    parser = parser or get_markdown_parser()
    max_cells = budget.remaining // cell_units
    table_units = cell_units * table_cells_bound(markdown_text=markdown_text, max_cells=max_cells, parser=parser)
    budget.charge(units=table_units, operation=operation, kind=BudgetKind.OUTPUT)
    env: dict[str, Any] = {}
    tokens = parser.parse(markdown_text, env)
    output_units = output_bound(tokens=tokens)
    budget.afford(units=output_units, operation=operation, kind=BudgetKind.OUTPUT)
    return ParsedMarkdown(tokens=tokens, env=env, source_units=text_units + table_units, output_units=output_units)


class MarkdownAllowance:
    """How much Markdown may be converted outside a template render, by every conversion that shares it.

    It is `max_characters` characters of source, each table cell counting as `ALLOWANCE_CHARACTERS_PER_CELL` of them, and
    what the conversions make counting too, as HTML (`html_length_bound`), so what they make is bounded with what they
    read. `setting` names the configuration `max_characters` comes from, for the refusal to say.
    """

    __slots__ = ("_budget", "_setting", "max_characters")

    def __init__(self, *, max_characters: int, setting: str) -> None:
        self.max_characters = max_characters
        self._setting = setting
        self._budget = RenderBudget(total=MARKDOWN_UNITS_PER_CHARACTER * max_characters)

    def parse(self, *, markdown_text: str, operation: str, parser: MarkdownIt | None = None) -> ParsedMarkdown:
        """Parse a Markdown text and charge it, with the bound of its output, refusing it before the step that would pass the allowance.

        The parser is Pipelex's own unless another is given, as the pretty view gives Rich's.

        Raises:
            MarkdownTooLargeError: the text, its tables or what they convert into come to more than what is left.
        """
        try:
            parsed = charged_parse(
                markdown_text=markdown_text,
                budget=self._budget,
                operation=operation,
                output_bound=_allowance_output_units,
                cell_units=ALLOWANCE_CHARACTERS_PER_CELL * MARKDOWN_UNITS_PER_CHARACTER,
                parser=parser,
            )
        except RenderBudgetExceededError as exc:
            raise self._too_large_error(markdown_text=markdown_text) from exc
        self._budget.charge(units=parsed.output_units, operation=operation, kind=BudgetKind.OUTPUT)
        return parsed

    def charge_again(self, *, markdown_text: str, parsed: ParsedMarkdown, operation: str) -> None:
        """Charge a text already parsed for one more place it is converted at, as if it were another text of the same size.

        Raises:
            MarkdownTooLargeError: the text, its tables and what they convert into come to more than what is left.
        """
        try:
            self._budget.charge(units=parsed.source_units + parsed.output_units, operation=operation, kind=BudgetKind.OUTPUT)
        except RenderBudgetExceededError as exc:
            raise self._too_large_error(markdown_text=markdown_text) from exc

    def _too_large_error(self, *, markdown_text: str) -> MarkdownTooLargeError:
        msg = (
            f"A Markdown text of {len(markdown_text):,} characters is too large to convert: with the Markdown converted "
            f"beside it, its text, its tables and what they convert into come to more than about {self.max_characters:,} "
            f"characters of Markdown ({self._setting})."
        )
        return MarkdownTooLargeError(msg, limit=self.max_characters)


def _allowance_output_units(*, tokens: Sequence[Token]) -> int:
    return _ALLOWANCE_UNITS_PER_OUTPUT_CHARACTER * html_length_bound(tokens=tokens)


def _configured_allowance() -> MarkdownAllowance:
    limits = markdown_conversion_limits_slot.resolve()
    return MarkdownAllowance(max_characters=limits.max_characters, setting="[runtime.markdown_conversion] max_characters")


def current_markdown_allowance() -> MarkdownAllowance:
    """The allowance shared at the time (`sharing_markdown_allowance`), or a new one sized by `[runtime.markdown_conversion]`."""
    return _SHARED_ALLOWANCE.get() or _configured_allowance()


_SHARED_ALLOWANCE: Final[ContextVar[MarkdownAllowance | None]] = ContextVar("pipelex_shared_markdown_allowance", default=None)


@contextmanager
def sharing_markdown_allowance(*, allowance: MarkdownAllowance | None = None) -> Generator[None, None, None]:
    """Make the HTML conversions of this block, outside any template render, spend from one allowance together.

    It is `allowance`, or else one sized by `[runtime.markdown_conversion]`. A template rendered in the block still
    charges its own budget.
    """
    token = _SHARED_ALLOWANCE.set(allowance or _configured_allowance())
    try:
        yield
    finally:
        _SHARED_ALLOWANCE.reset(token)


def markdown_syntax_tree(*, tokens: Sequence[Token]) -> SyntaxTreeNode:
    """The syntax tree of parsed tokens, their inline nesting capped first (`cap_inline_nesting`)."""
    cap_inline_nesting(tokens=tokens)
    return SyntaxTreeNode(tokens)


def cap_inline_nesting(*, tokens: Sequence[Token]) -> None:
    """Drop the inline markup of `tokens` that nests deeper than `MAX_INLINE_NESTING`, keeping its text.

    markdown-it caps the nesting of blocks at twenty, but emphasis is paired up after its delimiters are read, so it
    nests as deep as the text asks: four hundred `*a ` before a word and four hundred ` c*` after it nest four hundred
    deep. The cap walks the flat tokens, each inline token's children and each image's, the alt text, one level below
    the image; past it, an opening token is dropped with its closing one, and an image keeps no children, printing its
    alt text as written. The tokens are changed in place.
    """
    pending: list[tuple[Token, int]] = [(token, 0) for token in tokens if token.children]
    while pending:
        parent, depth = pending.pop()
        kept: list[Token] = []
        # For each opening token not yet closed, whether it was dropped, so its closing token is dropped with it.
        open_dropped: list[bool] = []
        for child in parent.children or []:
            if child.nesting > 0:
                is_dropped = depth >= MAX_INLINE_NESTING
                open_dropped.append(is_dropped)
                if is_dropped:
                    continue
                depth += 1
            elif child.nesting < 0 and open_dropped:
                if open_dropped.pop():
                    continue
                depth -= 1
            if child.children:
                if depth + 1 > MAX_INLINE_NESTING:
                    child.children = None
                else:
                    pending.append((child, depth + 1))
            kept.append(child)
        parent.children = kept


class _TooManyCellsError(Exception):
    """A text's tables have more cells than its caller affords."""


class _CellCountingState(StateBlock):
    """markdown-it's state of a block parse, counting the cells of the tables instead of building their tokens."""

    cell_count = 0
    max_cells: int | None = None

    @override
    def push(self, ttype: str, tag: str, nesting: Literal[-1, 0, 1]) -> Token:
        if ttype in {"th_open", "td_open"}:
            self.cell_count += 1
            if self.max_cells is not None and self.cell_count > self.max_cells:
                raise _TooManyCellsError
        if self.parentType == "table":
            return Token(ttype, tag, nesting)
        return super().push(ttype, tag, nesting)


def table_cells_bound(*, markdown_text: str, max_cells: int | None = None, parser: MarkdownIt | None = None) -> int:
    """At most the number of cells the tables of `markdown_text` parse into, taken without building them.

    The table rule gives every row as many cells as its header, padding a short row with empty ones, so a
    table costs the parser its cells rather than its characters: a header of two hundred columns over three
    hundred one-character rows makes sixty thousand cells, about sixty megabytes of tokens, out of two
    kilobytes of text.

    A text with no line like a table's delimiter row has none (`table_lines_bound`). In any other, the parser's own
    block rules count the cells, so the lines of a code block, which often look like a table's, count for nothing
    wherever the block is. The count stops past `max_cells`, what the caller affords, and the bound is then the one taken
    from the lines, larger still. The parser is Pipelex's own (`get_markdown_parser`) unless another is given: the count
    is that of the parser the text is then parsed with.
    It takes about as long as the parse, so a caller bounds the text's length first.
    """
    lines_bound = table_lines_bound(markdown_text=markdown_text)
    if lines_bound == 0:
        return 0
    parser = parser or get_markdown_parser()
    state = _CellCountingState(LINE_ENDING.sub("\n", markdown_text), parser, {}, [])
    state.max_cells = max_cells
    try:
        parser.block.tokenize(state, state.line, state.lineMax)
    except _TooManyCellsError:
        return lines_bound
    return state.cell_count


def table_lines_bound(*, markdown_text: str) -> int:
    """At most the number of cells the tables of `markdown_text` parse into, taken from its lines alone.

    It takes far less time than a parse, and counts the lines of a code block that look like a table's as one. A table
    needs a delimiter row, a line of `|`, `-`, `:`, spaces and tabs under its header once its container's indentation
    and `>` markers are left out, under a header line holding a `|`; it has as many columns as its delimiter row has
    cells between its `|`, the outer ones left out, since the parser refuses a header of another width; and its rows
    end at the latest at the next blank line.
    """
    lines = LINE_ENDING.split(markdown_text)
    total = 0
    # Read from the bottom: the lines under the current one, down to the next blank line.
    lines_below = 0
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        if not line.strip():
            lines_below = 0
            continue
        content = line.lstrip(" \t>")
        is_delimiter_row = content[:1] in {"|", "-", ":"} and "-" in content and _DELIMITER_ROW_CHARACTERS.issuperset(content)
        if is_delimiter_row and index > 0 and "|" in lines[index - 1]:
            # The header row, and every row down to the next blank line.
            column_count = max(1, sum(1 for cell in content.split("|") if cell.strip()))
            total += column_count * (lines_below + 1)
        lines_below += 1
    return total


def html_length_bound(*, tokens: Sequence[Token]) -> int:
    """At most the length of the HTML the renderer makes of `tokens`, taken without rendering them.

    Every token counts its tag, its attributes and its content as if all were escaped, and an image counts
    once more the text of the tokens it holds, which becomes its `alt`. A token holds a reference link's
    destination and title as it prints them, so a reference used ten thousand times is counted ten thousand
    times, while the parsed tokens share one copy of it.
    """
    total = 0
    pending: list[Sequence[Token]] = [tokens]
    while pending:
        for token in pending.pop():
            total += _TOKEN_MARKUP_UNITS + 2 * len(token.tag) + _ESCAPE_FACTOR * (len(token.content) + len(token.info))
            for key, value in token.attrItems():
                total += len(key) + 4 + _ESCAPE_FACTOR * len(str(value))
            if token.children:
                pending.append(token.children)
                if token.type == "image":
                    total += _ESCAPE_FACTOR * _inline_text_length(tokens=token.children)
    return total


def _inline_text_length(*, tokens: Sequence[Token]) -> int:
    """The length of the text an image's `alt` is made of: its text, and that of the images inside it."""
    total = 0
    pending: list[Sequence[Token]] = [tokens]
    while pending:
        for token in pending.pop():
            if token.type == "text":
                total += len(token.content)
            elif token.type == "softbreak":
                total += 1
            elif token.type == "image" and token.children:
                pending.append(token.children)
    return total
