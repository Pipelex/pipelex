"""Shared TOML string formatting utilities.

Provides a pure function for building tomlkit string nodes with multi-line
support, used by MthdsFactory.
"""

from __future__ import annotations

from typing import Any

from tomlkit import string as tomlkit_string
from tomlkit import value as tomlkit_value


def format_toml_string(
    text: str,
    *,
    force_multiline: bool = False,
    length_limit_to_multiline: int = 100,
    ensure_trailing_newline: bool = True,
    ensure_leading_blank_line: bool = True,
    prefer_literal: bool = False,
) -> Any:  # Can't type this because of tomlkit
    r"""Build a tomlkit string node.

    - If `force_multiline` or the text contains '\n' or exceeds `length_limit_to_multiline`,
      we emit a triple-quoted multiline string.
    - When multiline, `ensure_trailing_newline` puts the closing quotes on their own line.
    - When multiline, `ensure_leading_blank_line` starts the text on the line after the opening quotes. TOML drops that
      newline on reading, so it is layout and never part of the text.

    Default parameter values match pipelex.toml defaults so callers without
    config access get consistent behavior.
    """
    needs_multiline = force_multiline or ("\n" in text) or len(text) > length_limit_to_multiline
    if not needs_multiline:
        return tomlkit_string(text, literal=prefer_literal and ("'''" not in text))

    normalized = text
    if ensure_trailing_newline and not normalized.endswith("\n"):
        normalized += "\n"
    use_literal = prefer_literal and ("'''" not in normalized)
    if not ensure_leading_blank_line and not normalized.startswith("\n"):
        return tomlkit_string(normalized, multiline=True, literal=use_literal)

    # The newline after the opening quotes is placed in the rendered text rather than in the value given to tomlkit, which
    # up to 0.15.0 wrote a value's own leading newline where a reader drops it, and from 0.15.1 keeps it in the text. A
    # stand-in first character keeps tomlkit from treating the text's own leading newline either way.
    rendered: str = tomlkit_string(f"x{normalized}", multiline=True, literal=use_literal).as_string()
    quotes, rest = rendered[:3], rendered[4:]
    return tomlkit_value(f"{quotes}\n{rest}")
