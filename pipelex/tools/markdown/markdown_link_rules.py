"""markdown-it's inline rules for `[a link](/u)` and `![an image](/i.png)`, reading a line in time proportional to its length.

markdown-it searches for the bracket closing a text from each opening one, then reads the target after it, or looks the text
up among the references. When many opening brackets share one closing bracket, or have none, it goes through the same
characters again for each of them. Here, what a search or a target has come to is noted with the state of the parse, and a
text longer than any label it could match is not looked up, so the tokens are the same and no part of the line is read once
more for each bracket.
"""

from array import array
from collections.abc import Generator
from typing import TYPE_CHECKING, Any, Final, NamedTuple, cast

from markdown_it.common.utils import normalizeReference
from markdown_it.helpers import parseLinkDestination, parseLinkTitle

if TYPE_CHECKING:
    from markdown_it.rules_inline import StateInline
    from markdown_it.token import Token

# Where the state of an inline parse keeps what its links have been found to be, and the parse of a document the lengths of its labels.
_FOUND_LINKS_ATTRIBUTE: Final = "pipelex_found_links"
_LABEL_LENGTHS_KEY: Final = "pipelex_label_lengths"

# What stands for the closing bracket of a text that has none.
_NOT_CLOSED: Final = -1

# A text up to this long is looked up among the references at once; the length of a longer one is compared with their labels' first.
_MAX_LENGTH_LOOKED_UP: Final = 100

_SPACES: Final = frozenset(" \t\n")


class _Target(NamedTuple):
    """What a link or an image points to."""

    href: str
    title: str


class _Ending(NamedTuple):
    """What follows the bracket closing the text of a link or an image, up to `end`: the same whichever bracket opens the text.

    `target` is None where the text itself names the reference, as in `[text]` and `[text][]`.
    """

    target: _Target | None
    end: int


class _FoundLinks:
    """What the brackets of an inline parse have been found to be so far."""

    def __init__(self) -> None:
        # For the searches up to one position, stopping at links or not, the closing bracket noted for each token gone through.
        self.closing_brackets: dict[tuple[int, bool], dict[int, int]] = {}
        # By closing bracket, end of the text read and kind of link, None where nothing after the bracket can make one.
        self.endings: dict[tuple[int, int, bool], _Ending | None] = {}
        # The length, as a label is compared, of the text up to each position, measured as far as a long text has been looked up.
        self.label_lengths: array[int] = array("Q", [0])


def link_text(state: "StateInline", silent: bool) -> bool:  # kw-only: ignore
    """markdown-it's inline `link`."""
    if state.src[state.pos] != "[":
        return False
    text_start, end_of_all = state.pos + 1, state.posMax
    text_end = closing_bracket_of(state=state, opening_bracket=state.pos, stops_at_links=True)
    found = _target_and_end(state=state, text_start=text_start, text_end=text_end, is_image=False)
    if found is None:
        return False
    target, end = found
    if not silent:
        state.pos, state.posMax = text_start, text_end
        opening = state.push("link_open", "a", 1)
        opening.attrs = {"href": target.href}
        if target.title:
            opening.attrSet("title", target.title)
        state.linkLevel += 1
        state.md.inline.tokenize(state)
        state.linkLevel -= 1
        state.push("link_close", "a", -1)
    state.pos, state.posMax = end, end_of_all
    return True


def show_image(state: "StateInline", silent: bool) -> bool:  # kw-only: ignore
    """markdown-it's inline `image`."""
    if not state.src.startswith("![", state.pos, state.posMax):
        return False
    text_start = state.pos + 2
    text_end = closing_bracket_of(state=state, opening_bracket=state.pos + 1, stops_at_links=False)
    found = _target_and_end(state=state, text_start=text_start, text_end=text_end, is_image=True)
    if found is None:
        return False
    target, end = found
    if not silent:
        text = state.src[text_start:text_end]
        children: list[Token] = []
        state.md.inline.parse(text, state.md, state.env, children)
        token = state.push("image", "img", 0)
        token.attrs = {"src": target.href, "alt": ""}
        if target.title:
            token.attrSet("title", target.title)
        token.children = children or None
        token.content = text
    state.pos = end
    return True


def closing_bracket_of(*, state: "StateInline", opening_bracket: int, stops_at_links: bool) -> int:
    """Where the bracket closing the one at `opening_bracket` is, or -1, as markdown-it's `parseLinkLabel` finds it.

    markdown-it goes from token to token up to the closing bracket, or to the end of the text when there is none. A token
    always ends where it was first found to, so from any one of them the way on, and the bracket that closes what is open
    there, are the same for every search. Each search therefore notes that bracket for all the tokens it goes through, and
    one that reaches a token already noted goes straight to its bracket, or ends there when it has none. A search for the end
    of a link's text ends at another link, which it cannot hold, so the two kinds of search are noted apart, as are those of
    a text and of a link's text inside it, which ends sooner.
    """
    position_before, end = state.pos, state.posMax
    closing_brackets = _found_links_of(state=state).closing_brackets.setdefault((end, stops_at_links), {})
    # For each bracket open at this point of the search, the first being `opening_bracket`, the tokens gone through directly in it.
    open_levels: list[list[int]] = [[]]
    found = _NOT_CLOSED
    state.pos = opening_bracket + 1
    while state.pos < end:
        position = state.pos
        closing_bracket = closing_brackets.get(position)
        if closing_bracket is None:
            open_levels[-1].append(position)
            if state.src[position] == "]":
                closing_bracket = position
        if closing_bracket == _NOT_CLOSED:
            break
        if closing_bracket is not None:
            closing_brackets.update(dict.fromkeys(open_levels.pop(), closing_bracket))
            if not open_levels:
                found = closing_bracket
                break
            state.pos = closing_bracket
            state.md.inline.skipToken(state)
            continue
        state.md.inline.skipToken(state)
        if state.src[position] == "[":
            if state.pos == position + 1:
                # The bracket is text, which another one closes.
                open_levels.append([])
            elif stops_at_links:
                break
    for tokens in open_levels:
        closing_brackets.update(dict.fromkeys(tokens, _NOT_CLOSED))
    state.pos = position_before
    return found


def _found_links_of(*, state: "StateInline") -> _FoundLinks:
    found_links: _FoundLinks | None = getattr(state, _FOUND_LINKS_ATTRIBUTE, None)
    if found_links is None:
        found_links = _FoundLinks()
        setattr(state, _FOUND_LINKS_ATTRIBUTE, found_links)
    return found_links


def _target_and_end(*, state: "StateInline", text_start: int, text_end: int, is_image: bool) -> tuple[_Target, int] | None:
    """What the link or the image of a text points to and where it ends, or None when the text makes none."""
    if text_end == _NOT_CLOSED:
        return None
    endings = _found_links_of(state=state).endings
    key = (text_end, state.posMax, is_image)
    if key not in endings:
        endings[key] = _ending_after(state=state, text_end=text_end, is_image=is_image)
    ending = endings[key]
    if ending is None:
        return None
    target = ending.target or _reference_named(state=state, start=text_start, end=text_end)
    return None if target is None else (target, ending.end)


def _ending_after(*, state: "StateInline", text_end: int, is_image: bool) -> _Ending | None:
    """What the bracket at `text_end` is followed by, read in markdown-it's order: a target in parentheses, a label, or neither."""
    position = text_end + 1
    if state.src.startswith("(", position, state.posMax):
        position = _after_spaces(state=state, position=position + 1)
        if position >= state.posMax:
            return None
        target, position = _target_in_parentheses(state=state, position=position)
        if state.src.startswith(")", position, state.posMax):
            return _Ending(target=target, end=position + 1)
        if is_image:
            return None
        # A link whose target cannot be read may still name a reference, by the label after the character it stops at if there is one.
        position += 1
    if "references" not in state.env:
        return None
    if state.src.startswith("[", position, state.posMax):
        label_end = closing_bracket_of(state=state, opening_bracket=position, stops_at_links=False)
        if label_end == position + 1:
            return _Ending(target=None, end=label_end + 1)
        if label_end != _NOT_CLOSED:
            target_named = _reference_named(state=state, start=position + 1, end=label_end)
            return None if target_named is None else _Ending(target=target_named, end=label_end + 1)
    return _Ending(target=None, end=text_end + 1)


def _target_in_parentheses(*, state: "StateInline", position: int) -> tuple[_Target, int]:
    """The destination and the title written from `position`, each empty where it cannot be read, and where they end."""
    href, title = "", ""
    destination = parseLinkDestination(state.src, position, state.posMax)
    if destination.ok:
        written_href = state.md.normalizeLink(destination.str)
        if state.md.validateLink(written_href):
            href, position = written_href, destination.pos
            title_start = _after_spaces(state=state, position=position)
            if title_start > position:
                position = title_start
                written_title = parseLinkTitle(state.src, position, state.posMax)
                if written_title.ok:
                    title, position = written_title.str, _after_spaces(state=state, position=written_title.pos)
    return _Target(href=href, title=title), position


def _after_spaces(*, state: "StateInline", position: int) -> int:
    while position < state.posMax and state.src[position] in _SPACES:
        position += 1
    return position


def _reference_named(*, state: "StateInline", start: int, end: int) -> _Target | None:
    """What the reference named by the text from `start` to `end` points to, or None when the document defines no such one."""
    if end - start > _MAX_LENGTH_LOOKED_UP and _label_length(state=state, start=start, end=end) not in _label_lengths_of(state=state):
        return None
    reference = state.env["references"].get(normalizeReference(state.src[start:end]))
    return _Target(href=reference["href"], title=reference["title"]) if reference else None


def _label_lengths_of(*, state: "StateInline") -> frozenset[int]:
    """The lengths of the labels the document defines, all known before its inline text is parsed, kept by how many there are."""
    references = cast("dict[str, Any]", state.env["references"])
    lengths_by_count = cast("dict[int, frozenset[int]]", state.env.setdefault(_LABEL_LENGTHS_KEY, {}))
    lengths = lengths_by_count.get(len(references))
    if lengths is None:
        lengths = lengths_by_count[len(references)] = frozenset(map(len, references))
    return lengths


def _label_length(*, state: "StateInline", start: int, end: int) -> int:
    """The length of the label the text from `start` to `end` is, as `normalizeReference` writes it, without writing it."""
    lengths = _found_links_of(state=state).label_lengths
    measured = len(lengths) - 1
    if measured < end:
        lengths.extend(_lengths_from(text=state.src, start=measured, end=end, length_before=lengths[measured]))
    # The spaces at each end of a label are left out of it. One that follows the opening bracket starts its own run.
    return lengths[end] - lengths[start] - state.src[start].isspace() - state.src[end - 1].isspace()


def _lengths_from(*, text: str, start: int, end: int, length_before: int) -> Generator[int, None, None]:
    """The length in a label of the text up to each position after `start`: a run of spaces counts as one character, and `ß` as the two of `SS`."""
    length = length_before
    follows_space = start > 0 and text[start - 1].isspace()
    for character in text[start:end]:
        is_space = character.isspace()
        if not is_space:
            length += len(character.lower().upper())
        elif not follows_space:
            length += 1
        follows_space = is_space
        yield length
