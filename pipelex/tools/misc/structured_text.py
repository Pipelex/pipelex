"""Writing a value out as indented text, measured as it is written.

Indentation repeats at every line, so a value nested deeply writes out many times larger than it is held: a list of
numbers a hundred lists deep takes a few hundred characters a number. `StructuredText` counts the text as it grows and
asks the work policy about it before it grows much further, and `indented_json` writes JSON through it.

A reader of JSON does not read its indentation: `writing_json_compactly` has what is written inside it hold none, for a
result that must reach its reader although its indented form was refused.
"""

import json
import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable

# How much text is written between two questions, so that asking costs nothing beside writing.
_CHARACTERS_BETWEEN_QUESTIONS = 65_536

# A string of a JSON text, whose characters are never layout, or what indentation is written around: an empty list or
# object, which stays on its line, and each bracket, comma and colon.
_JSON_LAYOUT_PATTERN = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"|\[\]|\{\}|[\[{\]},:]')

_is_json_compact: ContextVar[bool] = ContextVar("_is_json_compact", default=False)


class _TextTotal:
    """How many characters the parts of one text written apart hold so far."""

    def __init__(self) -> None:
        self.characters = 0


_text_total: ContextVar[_TextTotal | None] = ContextVar("_text_total", default=None)


@contextmanager
def writing_parts_of_one_text() -> Generator[None, None, None]:
    """Have the texts written inside the block counted as one, such as the items of a list, each written by itself."""
    if _text_total.get() is not None:
        yield
        return
    token = _text_total.set(_TextTotal())
    try:
        yield
    finally:
        _text_total.reset(token)


class StructuredText:
    """The parts of one text being written, the work policy asked about its length each time it has grown enough, and at its end."""

    def __init__(self, *, separator: str = "") -> None:
        self._separator = separator
        self._parts: list[str] = []
        self._characters = 0
        self._announced_characters = 0
        self._is_askable = is_work_policy_askable()
        self._total = _text_total.get()
        self._asked_up_to = 0

    @property
    def is_askable(self) -> bool:
        return self._is_askable

    def announce(self, *, characters: int) -> None:
        """Count characters the text is certain to hold, before any of it is written, while its parts are prepared.

        Raises:
            WorkRefusedError: The work policy refuses a text this long.
        """
        self._announced_characters += characters
        if self._is_askable and self._announced_characters - self._asked_up_to >= _CHARACTERS_BETWEEN_QUESTIONS:
            self._ask(characters=self._announced_characters)

    def write(self, *, part: str) -> None:
        """Add a part to the text.

        Raises:
            WorkRefusedError: The work policy refuses a text this long.
        """
        self._characters += len(part) + (len(self._separator) if self._parts else 0)
        if self._is_askable and self._characters - self._asked_up_to >= _CHARACTERS_BETWEEN_QUESTIONS:
            self._ask(characters=self._characters)
        self._parts.append(part)

    def text(self) -> str:
        """The whole text, asked about once more before it is joined.

        Raises:
            WorkRefusedError: The work policy refuses a text this long.
        """
        if self._is_askable and self._characters > self._asked_up_to:
            self._ask(characters=self._characters)
        if self._total is not None:
            self._total.characters += self._characters
        return self._separator.join(self._parts)

    def _ask(self, *, characters: int) -> None:
        written_before = self._total.characters if self._total is not None else 0
        check_work(place=WorkPlace.STRUCTURED_TEXT, amounts={WorkMeasure.CHARACTERS: written_before + characters})
        self._asked_up_to = characters


@contextmanager
def writing_json_compactly() -> Generator[None, None, None]:
    """Have `indented_json` write no indentation inside the block, so what it writes is about as long as the value it reads."""
    token = _is_json_compact.set(True)
    try:
        yield
    finally:
        _is_json_compact.reset(token)


def indented_json(data: Any, *, indent: int, encoder_class: type[json.JSONEncoder] = json.JSONEncoder, ensure_ascii: bool = True) -> str:
    """The text `json.dumps(data, indent=indent, cls=encoder_class, ensure_ascii=ensure_ascii)` writes.

    Raises:
        WorkRefusedError: The work policy refuses a text this long.
    """
    if _is_json_compact.get():
        return json.dumps(data, cls=encoder_class, ensure_ascii=ensure_ascii)
    if not is_work_policy_askable():
        return json.dumps(data, indent=indent, cls=encoder_class, ensure_ascii=ensure_ascii)
    written = StructuredText()
    for chunk in encoder_class(indent=indent, ensure_ascii=ensure_ascii).iterencode(data):
        written.write(part=chunk)
    return written.text()


def ask_about_indenting(*, compact_json: str, indent: int) -> None:
    """Ask the work policy about the text `compact_json` becomes once indented, before any of it is written.

    The length is counted over the compact text, so neither the values nor the indented text is built to know it.

    Args:
        compact_json: A JSON text holding no space between its parts, as `model_dump_json()` writes it.
        indent: How many spaces each level is indented by, as `model_dump_json(indent=indent)` takes it.

    Raises:
        WorkRefusedError: The work policy refuses a text this long.
    """
    characters = len(compact_json)
    depth = 0
    for layout in _JSON_LAYOUT_PATTERN.finditer(compact_json):
        match layout.group() if layout.end() - layout.start() == 1 else "":
            case "[" | "{":
                depth += 1
                characters += 1 + depth * indent
            case "]" | "}":
                depth -= 1
                characters += 1 + depth * indent
            case ",":
                characters += 1 + depth * indent
            case ":":
                characters += 1
            case _:
                pass
    check_work(place=WorkPlace.STRUCTURED_TEXT, amounts={WorkMeasure.CHARACTERS: characters})


def indented_json_or_compact(data: Any, *, indent: int) -> str:
    """The JSON of `data`, indented unless the work policy refuses a text that long, for a file a run must deliver."""
    try:
        return indented_json(data, indent=indent)
    except WorkRefusedError:
        return json.dumps(data)
