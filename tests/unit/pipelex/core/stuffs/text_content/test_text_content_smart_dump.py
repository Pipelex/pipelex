from typing import Any

import pytest

from pipelex.core.stuffs.text_content import TextContent
from tests.unit.pipelex.core.stuffs.text_content.cases import TextContentCases


class TestTextContentSmartDump:
    """Tests for TextContent.smart_dump() method."""

    @pytest.mark.parametrize(
        ("text_input", "expected_output"),
        [
            (TextContentCases.SAMPLE_TEXT, TextContentCases.EXPECTED_SMART_DUMP),
            (TextContentCases.SAMPLE_TEXT_WITH_MARKDOWN, TextContentCases.EXPECTED_SMART_DUMP_WITH_MARKDOWN),
            ("", {"text": ""}),
            ("   ", {"text": "   "}),
            ("line1\nline2", {"text": "line1\nline2"}),
            ("<html>test</html>", {"text": "<html>test</html>"}),
        ],
    )
    def test_smart_dump_various_inputs(self, text_input: str, expected_output: dict[str, Any]):
        """Verify smart_dump always returns a dict holding the text as written, never a string."""
        content = TextContent(text=text_input)
        result = content.smart_dump()
        assert result == expected_output
        assert isinstance(result, dict)
