"""Unit tests for format_toml_string — shared TOML string formatting utility."""

from __future__ import annotations

import pytest
import tomli
from tomlkit import document

from pipelex.language.toml_string_utils import format_toml_string


class TestFormatTomlString:
    """Verify format_toml_string produces correct tomlkit string nodes."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            pytest.param("", '""', id="empty"),
            pytest.param("hello world", '"hello world"', id="short"),
        ],
    )
    def test_string_without_newline_stays_basic(self, text: str, expected: str) -> None:
        """An empty string, or a short one without newlines, should remain a single-line basic string."""
        assert format_toml_string(text).as_string() == expected

    def test_newline_triggers_multiline(self) -> None:
        """A string containing newlines should become a multi-line basic string."""
        result = format_toml_string("line1\nline2")
        rendered = result.as_string()
        assert rendered.startswith('"""')
        assert "line1\nline2" in result.value

    def test_long_string_triggers_multiline(self) -> None:
        """A string exceeding length_limit_to_multiline should become multi-line."""
        long_text = "a" * 101
        result = format_toml_string(long_text)
        rendered = result.as_string()
        assert rendered.startswith('"""')

    def test_leading_blank_line_and_trailing_newline_added(self) -> None:
        """By default, a multi-line string gets a leading blank line and a trailing newline."""
        assert format_toml_string("line1\nline2").as_string() == '"""\nline1\nline2\n"""'

    def test_no_trailing_newline_when_disabled(self) -> None:
        result = format_toml_string("line1\nline2", ensure_trailing_newline=False)
        assert result.as_string() == '"""\nline1\nline2"""'

    def test_no_leading_blank_line_when_disabled(self) -> None:
        result = format_toml_string("line1\nline2", ensure_leading_blank_line=False)
        assert result.as_string() == '"""line1\nline2\n"""'

    def test_force_multiline(self) -> None:
        """A short string should become multi-line when force_multiline=True."""
        result = format_toml_string("short", force_multiline=True)
        rendered = result.as_string()
        assert rendered.startswith('"""')
        assert result.as_string() == '"""\nshort\n"""'

    def test_prefer_literal(self) -> None:
        """When prefer_literal=True, should use literal multi-line strings."""
        result = format_toml_string("line1\nline2", prefer_literal=True)
        rendered = result.as_string()
        assert rendered.startswith("'''")

    @pytest.mark.parametrize(
        "text",
        [
            "text with ''' inside",
            "'''leading triple quotes",
        ],
    )
    def test_literal_fallback_when_triple_quotes_present(self, text: str) -> None:
        """Falls back to basic multi-line when text contains triple single-quotes."""
        result = format_toml_string(text, prefer_literal=True, force_multiline=True)
        rendered = result.as_string()
        assert rendered.startswith('"""')

    @pytest.mark.parametrize("ensure_leading_blank_line", [True, False])
    @pytest.mark.parametrize("prefer_literal", [True, False])
    @pytest.mark.parametrize(
        "text",
        [
            "Extract $x\n",
            "\nA text starting with a newline\n",
            "\n\nand with two\n",
            'Quotes """ and a \\ backslash\n',
            "\"quoted\" from the first character to the 'last'\n",
            "'''triple''' single quotes\n",
            "\ttab and é\n",
            "a" * 101 + "\n",
            "\n",
        ],
    )
    def test_the_text_read_back_is_the_text_written(self, text: str, prefer_literal: bool, ensure_leading_blank_line: bool) -> None:
        toml_doc = document()
        toml_doc["prompt"] = format_toml_string(text, prefer_literal=prefer_literal, ensure_leading_blank_line=ensure_leading_blank_line)

        assert toml_doc["prompt"] == text
        assert tomli.loads(toml_doc.as_string())["prompt"] == text
