"""Unit tests for template content rendering.

Tests that StuffArtefact and StuffContent render properly in Jinja2 templates
using the __str__ method, ensuring users see actual content rather than
object representations like 'StuffArtefact(name)'.
"""

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_async
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle
from pipelex.tools.templating.text_format import TextFormat


def _make_text_stuff(text: str, name: str = "test_text") -> Stuff:
    """Create a Stuff with TextContent."""
    return Stuff(
        stuff_code=f"{name}_code",
        stuff_name=name,
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
        content=TextContent(text=text),
    )


@pytest.mark.asyncio(loop_scope="class")
class TestTemplateContentRendering:
    """Tests that template rendering produces actual content, not object representations."""

    async def test_stuff_artefact_str_returns_content(self) -> None:
        """Test that str(StuffArtefact) returns the actual content, not repr."""
        stuff = _make_text_stuff("Hello, World!")
        artefact = StuffArtefact(stuff)

        result = str(artefact)

        assert result == "Hello, World!"
        assert "StuffArtefact" not in result

    async def test_stuff_content_str_returns_content(self) -> None:
        """Test that str(StuffContent) returns the actual content, not repr."""
        content = TextContent(text="Hello, World!")

        result = str(content)

        assert result == "Hello, World!"
        assert "TextContent" not in result

    @pytest.mark.parametrize(
        ("template", "text", "expected_substrings"),
        [
            pytest.param("Message: {{ my_content }}", "Hello from template!", ["Hello from template!"], id="direct-interpolation"),
            pytest.param("Formatted: {{ my_content | format }}", "Formatted content here", ["Formatted content here"], id="format-filter"),
            pytest.param("Content:\n{{ my_content }}", "Line 1\nLine 2\nLine 3", ["Line 1", "Line 2", "Line 3"], id="multiline"),
            pytest.param(
                "{{ my_content }}",
                "Special chars: <>&\"' and unicode: \u00e9\u00e8\u00e0",
                ["\u00e9\u00e8\u00e0"],
                id="special-characters",
            ),
            # TextContent.rendered_json returns {"text": "..."}
            pytest.param("{{ my_content | format('json') }}", "JSON test content", ["JSON test content", "text"], id="format-json"),
            pytest.param("{{ my_content | format('markdown') }}", "Markdown **bold** content", ["Markdown **bold** content"], id="format-markdown"),
        ],
    )
    async def test_single_artefact_renders_content(self, template: str, text: str, expected_substrings: list[str]) -> None:
        """A StuffArtefact of a text renders its content, not its object representation, under every interpolation and format."""
        artefact = StuffArtefact(_make_text_stuff(text))

        result: str = await render_jinja2_async(
            template_category=TemplateCategory.LLM_PROMPT,
            templating_context={"my_content": artefact},
            template_source=template,
            templating_style=TemplatingStyle(tag_style=TagStyle.NO_TAG, text_format=TextFormat.PLAIN),
        )

        for expected_substring in expected_substrings:
            assert expected_substring in result
        assert "StuffArtefact" not in result

    async def test_template_tag_filter_renders_content(self) -> None:
        """Test that {{ variable | tag }} renders actual content with tags."""
        stuff = _make_text_stuff("Tagged content", name="my_stuff")
        artefact = StuffArtefact(stuff)

        template = "{{ my_content | tag }}"
        templating_style = TemplatingStyle(
            tag_style=TagStyle.TICKS,
            text_format=TextFormat.PLAIN,
        )

        result: str = await render_jinja2_async(
            template_category=TemplateCategory.LLM_PROMPT,
            templating_context={"my_content": artefact},
            template_source=template,
            templating_style=templating_style,
        )

        assert "Tagged content" in result
        assert "my_stuff" in result  # Tag name from stuff_name
        assert "```" in result  # TICKS style
        assert "StuffArtefact" not in result

    async def test_template_tag_filter_with_custom_name(self) -> None:
        """Test that {{ variable | tag("custom") }} uses custom tag name."""
        stuff = _make_text_stuff("Custom tagged content")
        artefact = StuffArtefact(stuff)

        template = "{{ my_content | tag('custom_tag') }}"
        templating_style = TemplatingStyle(
            tag_style=TagStyle.XML,
            text_format=TextFormat.PLAIN,
        )

        result: str = await render_jinja2_async(
            template_category=TemplateCategory.LLM_PROMPT,
            templating_context={"my_content": artefact},
            template_source=template,
            templating_style=templating_style,
        )

        assert "Custom tagged content" in result
        assert "<custom_tag>" in result
        assert "</custom_tag>" in result
        assert "StuffArtefact" not in result

    async def test_template_format_then_tag(self) -> None:
        """Test chained filters: {{ variable | format | tag }}."""
        stuff = _make_text_stuff("Chained filter content", name="chained")
        artefact = StuffArtefact(stuff)

        template = "{{ my_content | format | tag }}"
        templating_style = TemplatingStyle(
            tag_style=TagStyle.TICKS,
            text_format=TextFormat.PLAIN,
        )

        result: str = await render_jinja2_async(
            template_category=TemplateCategory.LLM_PROMPT,
            templating_context={"my_content": artefact},
            template_source=template,
            templating_style=templating_style,
        )

        assert "Chained filter content" in result
        assert "```" in result
        assert "StuffArtefact" not in result

    async def test_multiple_artefacts_in_template(self) -> None:
        """Test multiple StuffArtefacts in a single template."""
        stuff1 = _make_text_stuff("First content", name="first")
        stuff2 = _make_text_stuff("Second content", name="second")
        artefact1 = StuffArtefact(stuff1)
        artefact2 = StuffArtefact(stuff2)

        template = "A: {{ first }}\nB: {{ second }}"
        templating_style = TemplatingStyle(
            tag_style=TagStyle.NO_TAG,
            text_format=TextFormat.PLAIN,
        )

        result: str = await render_jinja2_async(
            template_category=TemplateCategory.LLM_PROMPT,
            templating_context={"first": artefact1, "second": artefact2},
            template_source=template,
            templating_style=templating_style,
        )

        assert "First content" in result
        assert "Second content" in result
        assert "StuffArtefact" not in result
