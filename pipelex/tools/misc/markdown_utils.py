"""Write JSON-compatible data as Markdown: a mapping's keys as headings, a list as bullets.

A bullet's text goes on under its first line, indented once for each list around it. The data is therefore converted in
two passes, each in time proportional to what it reads or writes: the first decides what each value is, a text or a
group of texts, and the second writes the lines, each with the whole of its indentation at once. The first announces the
characters each value is certain to write, so the work policy is asked about a large value before all of it is converted.
"""

from typing import Any, NamedTuple, TypeAlias, cast

from pipelex.tools.misc.json_utils import purify_json_dict
from pipelex.tools.misc.string_utils import snake_to_capitalize_first_letter
from pipelex.tools.misc.structured_text import StructuredText

_BULLET = "- "


class _Bullets(NamedTuple):
    """The items of a list, written one bullet each, over several lines."""

    items: "list[_Converted]"


class _Sections(NamedTuple):
    """The headings and values of a mapping, a blank line between two of them."""

    blocks: "list[_Converted]"


# A value once converted: a text, which may hold several lines, or a group that always writes several.
_Converted: TypeAlias = str | _Bullets | _Sections


def convert_to_markdown(data: Any, *, level: int = 1, is_pretty: bool = False) -> str:
    """Convert arbitrary JSON-compatible Python data to a Markdown string
    without needing to specify the markdown type explicitly.

    Raises:
        WorkRefusedError: The work policy refuses a text this long.
    """
    written = StructuredText(separator="\n")
    converted = _convert(data=data, level=level, is_pretty=is_pretty, written=written)
    _write(converted=converted, first_prefix="", rest_prefix="", is_in_list=False, is_first_line_kept=True, written=written)
    return written.text()


def _convert(*, data: Any, level: int, is_pretty: bool = False, written: StructuredText) -> _Converted:
    if isinstance(data, dict):
        the_dict = cast("dict[str, Any]", data)
        # Treat keys as headings and values as their content
        blocks: list[_Converted] = []
        for dict_key, dict_value in the_dict.items():
            heading_prefix = "#" * min(level, 6)  # Limit heading levels to 6
            heading = f"{heading_prefix} {snake_to_capitalize_first_letter(dict_key)}" if is_pretty else f"{heading_prefix} {dict_key}"
            _announce_text(text=heading, written=written)
            # Convert the value recursively, increasing the heading level
            converted_value = _convert(data=dict_value, level=level + 1, written=written)
            if isinstance(converted_value, str) and "\n" not in converted_value:
                blocks.append(f"{heading}: {converted_value}")
                continue
            blocks.append(heading)
            if not isinstance(converted_value, str) or converted_value.strip():
                blocks.append(converted_value)
        if not blocks:
            return ""
        return blocks[0] if len(blocks) == 1 else _Sections(blocks=blocks)

    elif isinstance(data, (list, tuple)):
        # Treat lists as bullet lists. If list items are complex,
        # they get recursively converted. If they are simple strings,
        # they become list items.
        the_list = cast("list[Any] | tuple[Any, ...]", data)
        items: list[_Converted] = []
        for item in the_list:
            written.announce(characters=len(_BULLET))
            items.append(_convert(data=item, level=level, written=written))
        if not items:
            return ""
        if len(items) == 1 and isinstance(items[0], str):
            first_line, *more_lines = items[0].split("\n")
            if not any(line.strip() for line in more_lines):
                return f"{_BULLET}{first_line}"
        return _Bullets(items=items)

    elif isinstance(data, (str, int, float, bool)):
        # Simple scalar types become paragraphs (strings) or inline text
        # If it's a string with multiple lines, just output them as-is.
        # No truncation - markdown output should preserve full content
        # TODO: Detect if its an image and truncate the base64
        text = str(data)
        _announce_text(text=text, written=written)
        return text

    elif data is None:
        # No value
        return "None"

    else:
        pure_dict, _ = purify_json_dict(data, is_warning_enabled=False)
        return _convert(data=pure_dict, level=level, written=written)


def _announce_text(*, text: str, written: StructuredText) -> None:
    """Announce what a text is certain to write: the whole of a single line, and of several, those that are not blank."""
    if not written.is_askable:
        return
    if "\n" not in text:
        written.announce(characters=len(text))
        return
    written.announce(characters=sum(len(line) for line in text.split("\n") if line.strip()))


def _write(
    *, converted: _Converted, first_prefix: str, rest_prefix: str, is_in_list: bool, is_first_line_kept: bool, written: StructuredText
) -> None:
    """Write a converted value's lines, the first after `first_prefix` and the others after `rest_prefix`.

    Inside a list, a blank line would end the bullet, so none is written but the bullet's own first line.
    """
    match converted:
        case str():
            for line_index, line in enumerate(converted.split("\n")):
                is_kept = is_first_line_kept if line_index == 0 else not is_in_list
                if is_kept or line.strip():
                    written.write(part=f"{first_prefix if line_index == 0 else rest_prefix}{line}")
        case _Bullets():
            for item_index, item in enumerate(converted.items):
                _write(
                    converted=item,
                    first_prefix=f"{first_prefix if item_index == 0 else rest_prefix}{_BULLET}",
                    rest_prefix=f"{rest_prefix}  ",
                    is_in_list=True,
                    is_first_line_kept=True,
                    written=written,
                )
        case _Sections():
            for block_index, block in enumerate(converted.blocks):
                if block_index > 0 and not is_in_list:
                    written.write(part="")
                _write(
                    converted=block,
                    first_prefix=first_prefix if block_index == 0 else rest_prefix,
                    rest_prefix=rest_prefix,
                    is_in_list=is_in_list,
                    is_first_line_kept=is_first_line_kept if block_index == 0 else not is_in_list,
                    written=written,
                )
