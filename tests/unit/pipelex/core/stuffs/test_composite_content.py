from collections.abc import Callable
from typing import Any, cast

import pytest
from kajson import kajson
from pydantic import Field, field_serializer

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from tests.unit.pipelex.core.stuffs.composite_content_cases import CompositeContentCases


class SignedText(TextContent):
    author: str


class QuoteWithNote(StructuredContent):
    price: float
    note: str = Field(exclude=True)
    report: MarkdownContent
    source: SignedText

    @field_serializer("price")
    def serialize_price(self, price: float) -> str:
        return f"{price:.2f} EUR"

    @field_serializer("source")
    def serialize_source(self, source: SignedText) -> str:
        return f"signed by {source.author}"


class ReportLink(StructuredContent):
    report: MarkdownContent

    @field_serializer("report")
    def serialize_report(self, report: MarkdownContent) -> dict[str, str | None]:
        return {"url": report.url}


class TestCompositeContent:
    @pytest.fixture(scope="class", autouse=True)
    def _open_library(self, load_empty_library: Callable[[], str]) -> None:
        """Hydration resolves each stuff's concept ref through the current library, so one must be open."""
        load_empty_library()

    def test_named_sub_contents_are_top_level_fields(self):
        """Branch names must surface as top-level serialized fields, with no wrapper key."""
        composite = CompositeContent.model_validate(
            {
                "short_summary": TextContent(text="short"),
                "detailed_summary": TextContent(text="long and detailed"),
            }
        )
        dump = composite.smart_dump()
        assert set(dump.keys()) == {"short_summary", "detailed_summary"}
        assert dump["short_summary"]["text"] == "short"
        assert dump["detailed_summary"]["text"] == "long and detailed"

    def test_model_validate_preserves_unknown_fields(self):
        """The whole point of Composite: unknown fields must NOT be silently dropped."""
        composite = CompositeContent.model_validate({"alpha": {"text": "a"}, "beta": {"text": "b"}})
        dump = composite.smart_dump()
        assert set(dump.keys()) == {"alpha", "beta"}

    def test_kajson_round_trip(self):
        composite = CompositeContent.model_validate(
            {
                "tone_result": TextContent(text="cheerful"),
                "length_result": TextContent(text="short"),
            }
        )
        serialized = kajson.dumps(composite)
        rehydrated = kajson.loads(serialized)
        assert isinstance(rehydrated, CompositeContent)
        assert rehydrated.smart_dump() == composite.smart_dump()

    @pytest.mark.parametrize(
        ("components"),
        [case[1] for case in CompositeContentCases.COMPONENTS_WITH_MARKER_NAMES],
        ids=[case[0] for case in CompositeContentCases.COMPONENTS_WITH_MARKER_NAMES],
    )
    def test_kajson_round_trip_keeps_components_named_like_kajson_keys(self, components: dict[str, Any]):
        """A component named `__class__`, `__module__` or `__kajson_escaped__` comes back as a component, typed as it was encoded."""
        composite = CompositeContent.model_validate(components)
        assert composite.components == components

        rehydrated = kajson.loads(kajson.dumps(composite))

        assert isinstance(rehydrated, CompositeContent)
        assert rehydrated.components == components
        for component_name, component in components.items():
            assert type(rehydrated.components[component_name]) is type(component)

    @pytest.mark.parametrize(
        ("components"),
        [case[1] for case in CompositeContentCases.COMPONENTS_WITH_MARKER_NAMES],
        ids=[case[0] for case in CompositeContentCases.COMPONENTS_WITH_MARKER_NAMES],
    )
    def test_transport_round_trip_through_kajson_keeps_components_named_like_kajson_keys(self, components: dict[str, Any]):
        """The working-memory transport dump, carried through kajson as a run's payload is, hydrates the same composite back."""
        composite = CompositeContent.model_validate(components)
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE)
        stuff = StuffFactory.make_stuff(concept=concept, content=composite, name="combo")
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff)

        raw = kajson.loads(kajson.dumps(working_memory.dump_for_transport()))
        hydrated_memory = hydrate_working_memory(raw)

        hydrated_content = hydrated_memory.get_stuff("combo").content
        assert isinstance(hydrated_content, CompositeContent)
        assert hydrated_content.components == components
        for component_name, component in components.items():
            assert type(hydrated_content.components[component_name]) is type(component)

    def test_transport_dump_and_hydrate_round_trip(self):
        """dump_for_transport → hydrate_working_memory must rebuild a CompositeContent main stuff."""
        composite = CompositeContent.model_validate(
            {
                "tone_result": TextContent(text="cheerful"),
                "length_result": TextContent(text="short"),
            }
        )
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE)
        stuff = StuffFactory.make_stuff(concept=concept, content=composite, name="combo")
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff)

        raw = working_memory.dump_for_transport()
        hydrated_memory = hydrate_working_memory(raw)

        hydrated_stuff = hydrated_memory.get_stuff("combo")
        assert isinstance(hydrated_stuff.content, CompositeContent)
        assert hydrated_stuff.content.smart_dump() == composite.smart_dump()

    def test_transport_round_trip_preserves_component_types(self):
        """Hydrated composite components must be typed StuffContent instances, not plain dicts."""
        composite = CompositeContent.model_validate(
            {
                "tone_result": TextContent(text="cheerful"),
                "score": NumberContent(number=42),
            }
        )
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE)
        stuff = StuffFactory.make_stuff(concept=concept, content=composite, name="combo")
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff)

        raw = working_memory.dump_for_transport()
        hydrated_memory = hydrate_working_memory(raw)

        hydrated_content = hydrated_memory.get_stuff("combo").content
        assert isinstance(hydrated_content, CompositeContent)
        components = hydrated_content.components
        tone_result = components["tone_result"]
        assert isinstance(tone_result, TextContent)
        assert tone_result.text == "cheerful"
        score = components["score"]
        assert isinstance(score, NumberContent)
        assert score.number == 42

    def test_transport_round_trip_preserves_list_component(self):
        """A ListContent component (list-producing branch) must survive transport with typed items."""
        composite = CompositeContent.model_validate(
            {
                "summary": TextContent(text="overall summary"),
                "highlights": ListContent[TextContent](items=[TextContent(text="first"), TextContent(text="second")]),
            }
        )
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE)
        stuff = StuffFactory.make_stuff(concept=concept, content=composite, name="combo")
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff)

        raw = working_memory.dump_for_transport()
        hydrated_memory = hydrate_working_memory(raw)

        hydrated_content = hydrated_memory.get_stuff("combo").content
        assert isinstance(hydrated_content, CompositeContent)
        highlights = hydrated_content.components["highlights"]
        assert isinstance(highlights, ListContent)
        typed_highlights = cast("ListContent[TextContent]", highlights)
        assert [type(item) for item in typed_highlights.items] == [TextContent, TextContent]
        assert [item.text for item in typed_highlights.items] == ["first", "second"]

    def test_rendered_markdown_surfaces_named_sub_contents(self):
        composite = CompositeContent.model_validate(
            {
                "tone_result": TextContent(text="cheerful tone"),
                "length_result": TextContent(text="rather short"),
            }
        )
        markdown = composite.rendered_markdown()
        assert "tone_result" in markdown
        assert "cheerful tone" in markdown
        assert "length_result" in markdown
        assert "rather short" in markdown

    def test_rendered_markdown_reads_a_stored_text_and_the_json_keeps_its_reference(self):
        """A text loaded from storage renders as its text, as it does in a structure, wherever the composite sits."""
        stored_report = MarkdownContent(url="pipelex-storage://runs/value.md", size=18, mime_type="text/markdown", preview="The whole")
        stored_report.accept_loaded_text(text="The whole report.")
        composite = CompositeContent.model_validate({"title": TextContent(text="Quarter"), "report": stored_report})
        assert "The whole report." in composite.rendered_markdown()
        for nested in (composite, [stored_report], {"q1": stored_report}, {"q1": [stored_report]}, (stored_report,)):
            assert "The whole report." in CompositeContent.model_validate({"inner": nested}).rendered_markdown()
        assert "pipelex-storage://runs/value.md" in composite.rendered_json()
        assert "The whole report." not in composite.rendered_json()

    def test_rendered_markdown_shows_what_a_component_serializes(self):
        """A field its model leaves out of the JSON, or writes in its own way, is the same in the Markdown, beside a stored text that is read."""
        stored_report = MarkdownContent(url="pipelex-storage://runs/value.md", size=18, mime_type="text/markdown", preview="The whole")
        stored_report.accept_loaded_text(text="The whole report.")
        quote = QuoteWithNote(price=12.5, note="Kept in the program", report=stored_report, source=SignedText(text="Kept as well", author="Ana"))
        for component in (quote, [quote], {"q1": quote}):
            markdown = CompositeContent.model_validate({"quote": component}).rendered_markdown()
            assert "12.50 EUR" in markdown
            assert "The whole report." in markdown
            assert "signed by Ana" in markdown
            assert "Kept" not in markdown

    def test_rendered_markdown_keeps_what_a_component_writes_of_a_stored_text(self):
        """A component that writes a stored text's address and not its value keeps doing so."""
        stored_report = MarkdownContent(url="pipelex-storage://runs/value.md", size=18, mime_type="text/markdown", preview="The whole")
        stored_report.accept_loaded_text(text="The whole report.")
        markdown = CompositeContent.model_validate({"link": ReportLink(report=stored_report)}).rendered_markdown()
        assert "pipelex-storage://runs/value.md" in markdown
        assert "The whole report." not in markdown

    def test_rendered_markdown_keeps_the_fields_a_text_class_adds(self):
        stored_text = SignedText(url="pipelex-storage://runs/value.txt", size=18, mime_type="text/plain", preview="The whole", author="Ben")
        stored_text.accept_loaded_text(text="The whole report.")
        inline_text = SignedText(text="A short note.", author="Ana")
        markdown = CompositeContent.model_validate({"stored": stored_text, "inline": inline_text}).rendered_markdown()
        for shown in ("The whole report.", "Ben", "A short note.", "Ana"):
            assert shown in markdown
        assert "pipelex-storage" not in markdown

    def test_rendered_html_surfaces_named_sub_contents(self):
        composite = CompositeContent.model_validate(
            {
                "tone_result": TextContent(text="cheerful tone"),
                "length_result": TextContent(text="rather short"),
            }
        )
        html = composite.rendered_html()
        assert "tone_result" in html
        assert "cheerful tone" in html
        assert "length_result" in html
        assert "rather short" in html
