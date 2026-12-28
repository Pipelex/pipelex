import json
import re
from typing import Any

import pytest
from pytest import CaptureFixture

from pipelex.core.stuffs.json_content import JSONContent
from pipelex.tools.misc.pretty import pretty_print


def remove_ansi_escape_codes(text: str) -> str:
    """Remove ANSI color codes from terminal output."""
    ansi_escape = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
    return ansi_escape.sub("", text)


@pytest.mark.asyncio(loop_scope="class")
class TestJSONContentRendering:
    """Test JSONContent rendering methods."""

    # rendered_plain() tests

    async def test_rendered_plain_nested(self):
        """Test plain rendering of nested JSON."""
        json_obj = {
            "user": {"name": "John", "age": 30},
            "active": True,
        }
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_plain_async()

        parsed = json.loads(output)
        assert parsed == json_obj
        assert "John" in output
        assert "30" in output

    async def test_rendered_plain_empty(self):
        """Test plain rendering of empty JSON."""
        json_obj: dict[str, Any] = {}
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_plain_async()

        assert output.strip() == "{}"

    # rendered_json() tests

    async def test_rendered_json_matches_plain(self):
        """Test that rendered_json produces same output as rendered_plain."""
        json_obj = {"name": "test", "value": 42, "nested": {"key": "value"}}
        content = JSONContent(json_obj=json_obj)

        json_output = await content.rendered_json_async()
        plain_output = await content.rendered_plain_async()

        assert json_output == plain_output

    async def test_rendered_json_valid_format(self):
        """Test that rendered_json produces valid JSON."""
        json_obj = {"items": [1, 2, 3], "metadata": {"count": 3}}
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_json_async()

        # Should be parseable
        parsed = json.loads(output)
        assert parsed == json_obj

    # rendered_markdown() tests

    async def test_rendered_markdown_with_level(self):
        """Test markdown rendering with custom heading level."""
        json_obj = {"title": "Test"}
        content = JSONContent(json_obj=json_obj)

        output_level1 = await content.rendered_markdown_async(level=1)
        output_level2 = await content.rendered_markdown_async(level=2)
        output_level3 = await content.rendered_markdown_async(level=3)

        # Different levels should produce different output
        # (exact format depends on convert_to_markdown implementation)
        assert output_level1 != output_level2
        assert output_level2 != output_level3

    async def test_rendered_markdown_nested(self):
        """Test markdown rendering of nested JSON."""
        json_obj = {
            "user": {"name": "John", "age": 30},
            "settings": {"theme": "dark"},
        }
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_markdown_async()

        # Should contain nested structure
        assert "user" in output
        assert "John" in output
        assert "settings" in output
        assert "dark" in output

    async def test_rendered_markdown_pretty_mode(self):
        """Test markdown rendering with pretty mode."""
        json_obj = {"name": "test", "value": 42}
        content = JSONContent(json_obj=json_obj)

        output_normal = await content.rendered_markdown_async(is_pretty=False)
        output_pretty = await content.rendered_markdown_async(is_pretty=True)

        # Both should contain the data (pretty mode may capitalize)
        assert "name" in output_normal.lower()
        assert "name" in output_pretty.lower()
        assert "test" in output_normal.lower()
        assert "test" in output_pretty.lower()

    # rendered_html() tests

    async def test_rendered_html_simple(self):
        """Test HTML rendering of simple JSON."""
        json_obj = {"name": "test", "value": 42}
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_html_async()

        # Should contain HTML table structure
        assert "<" in output  # HTML tags
        assert ">" in output
        # Should contain the data
        assert "name" in output or "test" in output

    async def test_rendered_html_nested(self):
        """Test HTML rendering of nested JSON."""
        json_obj = {
            "user": {"name": "John", "age": 30},
            "items": ["apple", "banana"],
        }
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_html_async()

        # Should contain HTML markup
        assert "<" in output
        assert ">" in output
        # Should contain the data
        assert "John" in output or "apple" in output

    async def test_rendered_html_writes_a_key_the_same_way_as_a_field_and_as_a_column(self):
        """A key holding `&`, `<` or `>` renders as written, whether it names an object's field or a column of a table of objects."""
        output = await JSONContent(json_obj={"R&D <2025>": [{"cost > 10": 1, "n": "a"}, {"cost > 10": 2, "n": "b"}]}).rendered_html_async()

        assert output == (
            "<table ><tr><th>R&amp;D &lt;2025&gt;</th><td>"
            "<table ><thead><tr><th>cost &gt; 10</th><th>n</th></tr></thead>"
            "<tbody><tr><td>1</td><td>a</td></tr><tr><td>2</td><td>b</td></tr></tbody></table>"
            "</td></tr></table>"
        )

    async def test_rendered_html_empty(self):
        """Test HTML rendering of empty JSON."""
        json_obj: dict[str, Any] = {}
        content = JSONContent(json_obj=json_obj)
        output = await content.rendered_html_async()

        # Should still produce some HTML output
        # (exact format depends on json2html implementation)
        assert isinstance(output, str)

    # rendered_pretty() tests

    @pytest.mark.parametrize(
        ("json_obj", "title", "expected_fragments"),
        [
            pytest.param({"name": "test", "value": 42, "active": True}, "Simple JSON", ["test", "42", "true"], id="simple"),
            pytest.param(
                {
                    "user": {"name": "Alice", "age": 25},
                    "settings": {"theme": "light", "notifications": True},
                },
                "Nested JSON",
                ["Alice", "theme", "light"],
                id="nested",
            ),
            pytest.param(
                {
                    "items": ["apple", "banana", "cherry"],
                    "numbers": [1, 2, 3],
                },
                "JSON with Arrays",
                ["apple", "banana", "cherry"],
                id="arrays",
            ),
            pytest.param(
                {
                    "id": "abc123",
                    "metadata": {
                        "created": "2024-01-01",
                        "tags": ["important", "urgent"],
                    },
                    "data": [
                        {"name": "item1", "count": 10},
                        {"name": "item2", "count": 20},
                    ],
                    "score": 95.5,
                },
                "Complex JSON",
                ["abc123", "important", "item1"],
                id="complex",
            ),
            pytest.param({"name": "test", "value": 42}, None, ["test", "42"], id="without-title"),
            pytest.param({}, "Empty JSON", ["{", "}"], id="empty"),
        ],
    )
    async def test_rendered_pretty(self, capsys: CaptureFixture[str], json_obj: dict[str, Any], title: str | None, expected_fragments: list[str]):
        """Pretty rendering prints the JSON data (Rich JSON does not use the title parameter)."""
        content = JSONContent(json_obj=json_obj)

        pretty_print(content.rendered_pretty(title=title))

        captured = capsys.readouterr()
        output = remove_ansi_escape_codes(captured.out)

        for fragment in expected_fragments:
            assert fragment in output
