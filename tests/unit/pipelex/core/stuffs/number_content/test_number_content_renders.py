from collections.abc import Callable

import pytest

from pipelex.core.stuffs.number_content import NumberContent
from tests.unit.pipelex.core.stuffs.number_content.cases import NumberContentCases

INT = NumberContentCases.SAMPLE_INT
FLOAT = NumberContentCases.SAMPLE_FLOAT


class TestNumberContentRenders:
    """Tests for NumberContent render methods."""

    @pytest.mark.parametrize(
        ("render", "number", "expected"),
        [
            pytest.param(NumberContent.rendered_plain, INT, NumberContentCases.EXPECTED_RENDERED_PLAIN_INT, id="plain-int"),
            pytest.param(NumberContent.rendered_plain, FLOAT, NumberContentCases.EXPECTED_RENDERED_PLAIN_FLOAT, id="plain-float"),
            pytest.param(NumberContent.rendered_markdown, INT, NumberContentCases.EXPECTED_RENDERED_MARKDOWN_INT, id="markdown-int"),
            pytest.param(NumberContent.rendered_markdown, FLOAT, NumberContentCases.EXPECTED_RENDERED_MARKDOWN_FLOAT, id="markdown-float"),
            pytest.param(NumberContent.rendered_html, INT, NumberContentCases.EXPECTED_RENDERED_HTML_INT, id="html-int"),
            pytest.param(NumberContent.rendered_html, FLOAT, NumberContentCases.EXPECTED_RENDERED_HTML_FLOAT, id="html-float"),
            pytest.param(NumberContent.rendered_json, INT, NumberContentCases.EXPECTED_RENDERED_JSON_INT, id="json-int"),
            pytest.param(NumberContent.rendered_json, FLOAT, NumberContentCases.EXPECTED_RENDERED_JSON_FLOAT, id="json-float"),
            pytest.param(NumberContent.rendered_for_prompt, INT, NumberContentCases.EXPECTED_RENDERED_FOR_PROMPT_INT, id="for-prompt-int"),
            pytest.param(NumberContent.rendered_for_prompt, FLOAT, NumberContentCases.EXPECTED_RENDERED_FOR_PROMPT_FLOAT, id="for-prompt-float"),
        ],
    )
    def test_renders(self, render: Callable[[NumberContent], str], number: float, expected: str):
        """Each renderer states the number in its own format, for an integer and for a float."""
        content = NumberContent(number=number)
        assert render(content) == expected

    @pytest.mark.asyncio
    async def test_rendered_markdown_async_int(self):
        """Verify async rendered_markdown returns the same as sync version for integer."""
        content = NumberContent(number=NumberContentCases.SAMPLE_INT)
        result = await content.rendered_markdown_async()
        assert result == NumberContentCases.EXPECTED_RENDERED_MARKDOWN_INT

    @pytest.mark.asyncio
    async def test_rendered_html_async_int(self):
        """Verify async rendered_html returns the same as sync version for integer."""
        content = NumberContent(number=NumberContentCases.SAMPLE_INT)
        result = await content.rendered_html_async()
        assert result == NumberContentCases.EXPECTED_RENDERED_HTML_INT

    @pytest.mark.asyncio
    async def test_rendered_json_async_int(self):
        """Verify async rendered_json returns the same as sync version for integer."""
        content = NumberContent(number=NumberContentCases.SAMPLE_INT)
        result = await content.rendered_json_async()
        assert result == NumberContentCases.EXPECTED_RENDERED_JSON_INT
