import json
from typing import Any

import pytest

from pipelex.core.stuffs.json_content import JSONContent


@pytest.mark.asyncio(loop_scope="class")
class TestJSONContentEdgeCases:
    """Test edge cases for JSONContent."""

    async def test_json_with_unicode(self):
        """Test JSONContent with Unicode characters."""
        json_obj = {"message": "Hello 世界", "emoji": "🎉", "symbol": "€"}
        content = JSONContent(json_obj=json_obj)

        # Should handle Unicode in all rendering methods
        plain = await content.rendered_plain_async()
        assert "世界" in plain or "\\u" in plain  # Either literal or escaped

        markdown = await content.rendered_markdown_async()
        assert "message" in markdown

        html = await content.rendered_html_async()
        assert isinstance(html, str)

    @pytest.mark.parametrize(
        "json_obj",
        [
            {
                "quote": 'He said "hello"',
                "newline": "line1\nline2",
                "tab": "col1\tcol2",
            },
            {
                "integer": 42,
                "float": 3.14159,
                "negative": -10,
                "zero": 0,
                "scientific": 1.23e-4,
            },
            {
                "is_active": True,
                "is_deleted": False,
                "data": None,
            },
            {
                "level1": {
                    "level2": {
                        "level3": {
                            "level4": {
                                "level5": {"value": "deep"},
                            },
                        },
                    },
                },
            },
            {"numbers": list(range(100))},
            {"user": {"name": "John", "age": 30}, "active": True},
            {},
        ],
        ids=["special characters", "numbers", "booleans and null", "deep nesting", "large array", "nested object", "empty object"],
    )
    async def test_json_roundtrips_through_rendered_plain(self, json_obj: dict[str, Any]):
        """The plain rendering parses back to the same JSON, types included (`true` is never `1`)."""
        content = JSONContent(json_obj=json_obj)

        plain = await content.rendered_plain_async()
        parsed = json.loads(plain)
        assert parsed == json_obj
        assert json.dumps(parsed, sort_keys=True) == json.dumps(json_obj, sort_keys=True)
