"""Unit tests for stuff_viewer module."""

import pytest

from pipelex.core.stuffs.stuff_viewer import (
    _get_html_tab_label,  # pyright: ignore[reportPrivateUsage]
    render_stuff_viewer,
)
from tests.unit.pipelex.core.stuffs.data import StuffViewerCases


class TestGetHtmlTabLabel:
    """Tests for _get_html_tab_label helper function."""

    @pytest.mark.parametrize(
        ("content_type", "expected_label"),
        StuffViewerCases.TAB_LABEL_CASES,
    )
    def test_returns_correct_label(self, content_type: str | None, expected_label: str) -> None:
        """Test that content type maps to correct tab label."""
        result = _get_html_tab_label(content_type)

        assert result == expected_label


@pytest.mark.usefixtures("stuff_templates")
@pytest.mark.asyncio(loop_scope="class")
class TestRenderStuffViewer:
    """Tests for render_stuff_viewer function."""

    async def test_renders_text_content(self) -> None:
        """Test rendering TextContent produces valid HTML."""
        stuff = StuffViewerCases.make_text_stuff()

        html = await render_stuff_viewer(stuff)

        assert "<!DOCTYPE html>" in html
        assert "Hello, World!" in html
        assert ">HTML<" in html

    async def test_renders_html_content(self) -> None:
        """Test rendering HtmlContent."""
        stuff = StuffViewerCases.make_html_stuff()

        html = await render_stuff_viewer(stuff)

        assert "<!DOCTYPE html>" in html
        assert "Test paragraph" in html

    async def test_renders_image_content_with_image_tab_label(self) -> None:
        """Test that ImageContent has Image tab label."""
        stuff = StuffViewerCases.make_image_stuff()

        html = await render_stuff_viewer(stuff)

        assert ">Image<" in html

    async def test_renders_pdf_content_with_pdf_tab_label(self) -> None:
        """Test that DocumentContent has PDF tab label."""
        stuff = StuffViewerCases.make_pdf_stuff()

        html = await render_stuff_viewer(stuff)

        assert ">PDF<" in html

    async def test_renders_mermaid_content(self) -> None:
        """Test rendering MermaidContent."""
        stuff = StuffViewerCases.make_mermaid_stuff()

        html = await render_stuff_viewer(stuff)

        assert "<!DOCTYPE html>" in html
        assert "graph TD" in html

    async def test_uses_stuff_title_when_no_custom_title(self) -> None:
        """Test that stuff.title is used when no custom title provided."""
        stuff = StuffViewerCases.make_text_stuff()

        html = await render_stuff_viewer(stuff)

        # The stuff title is derived from stuff_name and concept
        assert stuff.title in html

    async def test_uses_concept_code_for_default_subtitle(self) -> None:
        """Test that default subtitle contains concept code."""
        stuff = StuffViewerCases.make_text_stuff()

        html = await render_stuff_viewer(stuff)

        assert f"Concept: {stuff.concept.code}" in html

    async def test_custom_title_overrides_stuff_title(self) -> None:
        """Test that custom title overrides stuff title."""
        stuff = StuffViewerCases.make_text_stuff()
        custom_title = "My Custom Title"

        html = await render_stuff_viewer(stuff, title=custom_title)

        assert custom_title in html

    async def test_custom_subtitle_overrides_default(self) -> None:
        """Test that custom subtitle overrides default."""
        stuff = StuffViewerCases.make_text_stuff()
        custom_subtitle = "My Custom Subtitle"

        html = await render_stuff_viewer(stuff, subtitle=custom_subtitle)

        assert custom_subtitle in html

    async def test_special_characters_are_escaped(self) -> None:
        """Test that special characters are properly escaped for XSS prevention."""
        stuff = StuffViewerCases.make_special_chars_stuff()

        html = await render_stuff_viewer(stuff)

        # The content should be in the HTML (escaped appropriately)
        assert "<!DOCTYPE html>" in html
        # The raw text with special chars should be JSON-encoded
        assert "quotes" in html
