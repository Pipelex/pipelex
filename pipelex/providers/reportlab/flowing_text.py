"""Paragraphs and preformatted text that print over many pages in time proportional to their length.

ReportLab breaks a paragraph into lines each time it wraps it. A paragraph longer than a page is split at the foot of each
page into the part that fits and a new paragraph of all the rest, which is broken into lines again, so its time grows with
the square of its length. Breaking the lines once does too, as the words are taken one by one from the front of a list.

`FlowingParagraph` prints the same pages with less work:

- it breaks a long text a run of words at a time, the last line of a run starting the next one;
- it keeps the lines it broke for as long as its width stays the same, which is the case of a page's frame, of a table's
  cell and of a list's item;
- what is left of it after a page is a view of the same lines, so a page costs what it prints.

`FlowingPreformatted` does the same for the lines of a code block. Both rely on what the engine's styles have in common
(`build_pdf_styles`): no first-line indent, bullet, end dots, leading that follows the fonts, nor word wrap by script.
"""

# ReportLab's stubs leave out most of what a paragraph holds once it is broken into lines, which this module works on.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false

from collections.abc import Sequence
from typing import Any, overload

from reportlab.lib.styles import ParagraphStyle  # type: ignore[import-untyped]
from reportlab.platypus import Flowable, Paragraph, Preformatted  # type: ignore[import-untyped]
from reportlab.platypus.flowables import SPLIT_CHARS  # type: ignore[import-untyped]
from reportlab.platypus.paragraph import _getFragWords  # type: ignore[import-untyped] # ruff: ignore[import-private-name]
from reportlab.platypus.paragraph import split as split_words  # type: ignore[import-untyped]
from typing_extensions import override

# A text of at most this many characters is broken in one go, and a longer one this many words at a time.
_ONE_GO_CHARACTERS = 10_000
_RUN_WORDS = 2_000
# How many lines past the ones that fit ReportLab looks at to decide where a paragraph is split.
_LINES_LOOKED_AHEAD = 3


class _LinesLeft(Sequence[Any]):
    """The lines of a text from one of them on, without copying them, after a line of its own when it has one."""

    __slots__ = ("_first_line", "_start", "original_lines")

    def __init__(self, *, lines: Sequence[Any], start: int, first_line: Any | None = None):
        if isinstance(lines, _LinesLeft):
            # A view of the original lines rather than a view of a view, however many pages the text prints on.
            start = lines.original_index(index=start)
            lines = lines.original_lines
        self.original_lines: Sequence[Any] = lines
        self._start = start
        self._first_line = first_line

    def original_index(self, *, index: int) -> int:
        return self._start + index - (0 if self._first_line is None else 1)

    @override
    def __len__(self) -> int:
        return len(self.original_lines) - self.original_index(index=0)

    @overload
    def __getitem__(self, index: int) -> Any: ...

    @overload
    def __getitem__(self, index: slice) -> list[Any]: ...

    @override
    def __getitem__(self, index: int | slice) -> Any:
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(len(self)))]
        position = index + len(self) if index < 0 else index
        if not 0 <= position < len(self):
            msg = "No such line"
            raise IndexError(msg)
        if position == 0 and self._first_line is not None:
            return self._first_line
        return self.original_lines[self.original_index(index=position)]


class FlowingParagraph(Paragraph):  # type: ignore[misc]
    """A ReportLab paragraph that breaks its lines once, whatever number of pages it prints on.

    ReportLab gives a paragraph its text as fragments, one for each change of style or line break. A paragraph of one
    fragment is broken into lines of words (`kind` 0); any other is broken into lines of styled fragments (`kind` 1),
    and its `frags` then become its words, `sFW` being the index of the word each line starts at.
    """

    _broken: Any = None
    _broken_width: float | None = None

    @override
    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:  # pyright: ignore[reportIncompatibleMethodOverride]
        if self._broken is None or self._broken_width != availWidth:
            if self._broken is not None and isinstance(self._broken.lines, _LinesLeft):
                # What is left of a paragraph, asked for at another width: its fragments are made from its lines.
                self.blPara = self._broken
                self.frags = self._get_split_blParaFunc()(self._broken, 0, len(self._broken.lines))
            self.__dict__.pop("blPara", None)
            size: tuple[float, float] = super().wrap(availWidth, availHeight)
            if not hasattr(self, "blPara"):
                # The width is too small for any text, which ReportLab answers with a height no page has.
                return size
            self._broken = self.blPara
            self._broken_width = availWidth
        # ReportLab drops the lines of a paragraph it could not split.
        self.blPara = self._broken
        self.width = availWidth
        self.height = len(self._broken.lines) * self.style.leading
        return self.width, self.height

    @override
    def split(self, availWidth: float, availHeight: float) -> list[Flowable]:
        # The lines are those of the last wrap, whatever this width is: a table asks to split a cell at a width that counts
        # the cell's padding, and ReportLab's own paragraph ignores it too.
        self.wrap(self._broken_width or availWidth, availHeight)
        if self._broken is None:
            return []
        lines = self._broken.lines
        looked_at = max(int(availHeight / float(self.style.leading)), 0) + _LINES_LOOKED_AHEAD
        if len(lines) <= looked_at:
            short_parts: list[Flowable] = super().split(availWidth, availHeight)
            return short_parts
        # ReportLab splits the lines at the foot of the page, and what is left is taken from the lines already broken.
        parts: list[Flowable] = self._page_of(lines=lines[: looked_at + 1]).split(availWidth, availHeight)
        if not parts:
            return []
        page: Any = parts[0]
        return [page, self._rest(nb_printed=len(page.blPara.lines))]

    def _page_of(self, *, lines: list[Any]) -> Paragraph:
        """A paragraph of these lines but the last, already broken."""
        frags = self.frags
        kept_lines = lines[:-1]
        if self._broken.kind == 1:
            first_word = lines[0].sFW
            frags = frags[first_word : lines[-1].sFW]
            kept_lines = [line.clone(sFW=line.sFW - first_word) for line in kept_lines]
        page: Any = Paragraph(None, self.style, frags=frags)  # pyright: ignore[reportArgumentType]
        page.blPara = self._broken.clone(lines=kept_lines)
        return page

    def _rest(self, *, nb_printed: int) -> "FlowingParagraph":
        lines = self._broken.lines
        first_line: Any | None = None
        if self._broken.kind == 1 and lines[nb_printed - 1].lineBreak:
            # The word a line starts at is the line break before it, when there is one, so ReportLab begins what is left
            # with that line break, as an empty line.
            line_break: Any = Paragraph(None, self.style, frags=[self.frags[lines[nb_printed].sFW]])  # pyright: ignore[reportArgumentType]
            line_break.wrap(self.width, self.height)
            first_line = line_break.blPara.lines[0].clone(sFW=lines[nb_printed].sFW)
        rest = FlowingParagraph(None, self.style, frags=self.frags)  # pyright: ignore[reportArgumentType]
        rest._broken = self._broken.clone(lines=_LinesLeft(lines=lines, start=nb_printed, first_line=first_line))
        rest._broken_width = self._broken_width
        rest._wrapWidths = self._wrapWidths
        rest.wrap(self.width, self.height)
        return rest

    @override
    def breakLines(self, width: float | list[float]) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
        frags = self.frags
        # ReportLab replaces the fragments of a paragraph it broke by words, each a list.
        is_words = bool(frags) and isinstance(frags[0], list)
        if is_words or not all(hasattr(frag, "text") for frag in frags):
            is_short = sum(1 if is_words else len(frag.words) for frag in frags) <= _RUN_WORDS
        else:
            is_short = sum(len(frag.text) for frag in frags) <= _ONE_GO_CHARACTERS
        if is_short:
            return super().breakLines(width)
        widths: list[float] = width if isinstance(width, list) else [width]
        if len(frags) == 1 and not is_words:
            return self._break_plain(widths=widths)
        return self._break_styled(widths=widths)

    def _break_plain(self, *, widths: list[float]) -> Any:
        """The lines of a paragraph of one fragment, each a list of words."""
        frags = self.frags
        [frag] = frags
        words: list[str] = frag.words if hasattr(frag, "words") else split_words(frag.text)
        lines: list[Any] = []
        next_word = 0
        run: list[str] = []
        while True:
            run += words[next_word : next_word + _RUN_WORDS]
            next_word += _RUN_WORDS
            run_frag = frag.clone(words=run)
            if hasattr(run_frag, "text"):
                del run_frag.text
            self.frags = [run_frag]
            broken = super().breakLines(widths)
            if next_word >= len(words):
                break
            if broken.lines:
                lines += broken.lines[:-1]
                _, run = broken.lines[-1]
            widths = widths[-1:]
        self.frags = frags
        broken.lines = lines + broken.lines
        return broken

    def _break_styled(self, *, widths: list[float]) -> Any:
        """The lines of a paragraph of several fragments, each a list of styled fragments."""
        words: list[Any] = _getFragWords(self.frags, widths[0])
        if not words:
            return super().breakLines(widths)
        lines: list[Any] = []
        broken_words: list[Any] = []
        next_word = 0
        run: list[Any] = []
        run_first_word: int | None = None
        while True:
            carried_word = run[0] if run else None
            self.frags = run + words[next_word : next_word + _RUN_WORDS]
            next_word += _RUN_WORDS
            broken = super().breakLines(widths)
            run_words: list[Any] = self.frags
            if carried_word is not None:
                # The end of a word split over lines stays one, for ReportLab to join it again when it splits the lines.
                run_words[0] = carried_word
            for index_line, line in enumerate(broken.lines):
                line.sFW = run_first_word if index_line == 0 and run_first_word is not None else line.sFW + len(broken_words)
            if next_word >= len(words):
                break
            last_line = broken.lines.pop()
            lines += broken.lines
            run_first_word = last_line.sFW
            run_start = 0
            if broken.lines:
                run_start = last_line.sFW - len(broken_words)
                if _is_line_break(word=run_words[run_start]):
                    # A line's first word is the line break before it, which the line before has already taken.
                    run_start += 1
            run = run_words[run_start:]
            broken_words += run_words[:run_start]
            widths = widths[-1:]
        self.frags = broken_words + run_words
        broken.lines = lines + broken.lines
        return broken


def _is_line_break(*, word: Any) -> bool:
    """Whether a word, its width followed by its styled parts, is a line break, which is the one word with no text."""
    return not any(text for _, text in word[1:])


class FlowingPreformatted(Preformatted):  # type: ignore[misc]
    """A ReportLab preformatted text whose lines are cut once, whatever number of pages it prints on."""

    def __init__(self, text: str, style: ParagraphStyle, *, max_line_length: int | None = None):
        lines: Sequence[str] = text.split("\n")
        first, last = _trimmed(lines=lines, start=0, end=len(lines))
        lines = lines[first:last]
        if max_line_length:
            lines = [piece for line in lines for piece in _line_pieces(line=line, max_length=max_line_length)]
        super().__init__("", style)
        self.lines = lines

    @override
    def split(self, availWidth: float, availHeight: float) -> list[Flowable]:
        leading = self.style.leading
        if availHeight < leading:
            return []
        lines: Sequence[str] = self.lines
        nb_fitting = min(int(availHeight / leading), len(lines))
        # As ReportLab does, neither part starts nor ends with a blank line.
        page_start, page_end = _trimmed(lines=lines, start=0, end=nb_fitting)
        rest_start, rest_end = _trimmed(lines=lines, start=nb_fitting, end=len(lines))
        if rest_end < len(lines):
            # Only the first split finds blank lines at the end, so the lines are copied once at most.
            lines = lines[:rest_end]
        page = FlowingPreformatted("", self.style)
        page.lines = lines[page_start:page_end]
        rest = FlowingPreformatted("", self.style)
        rest.lines = _LinesLeft(lines=lines, start=rest_start)
        return [page, rest]


def _line_pieces(*, line: str, max_length: int) -> list[str]:
    """A line cut where ReportLab cuts one longer than `max_length`: after the last character it may be cut at, or at the length."""
    pieces: list[str] = []
    start = 0
    while len(line) - start > max_length:
        piece = line[start : start + max_length]
        cut = max(piece.rfind(character) for character in SPLIT_CHARS) + 1
        if cut > 0:
            piece = piece[:cut]
        pieces.append(piece)
        start += len(piece)
    if start < len(line) or not pieces:
        pieces.append(line[start:])
    return pieces


def _trimmed(*, lines: Sequence[str], start: int, end: int) -> tuple[int, int]:
    """Where the lines from `start` to `end` start and end once the blank ones at both ends are left out."""
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return start, end
