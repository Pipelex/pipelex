import json
from collections.abc import Callable
from typing import Any, cast

import pytest
from kajson import kajson

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from tests.unit.pipelex.core.stuffs.composite_content_cases import CompositeContentCases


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

    def test_transport_round_trip_of_a_list_of_composites(self):
        """A list of composites, which a PipeBatch over a PipeParallel produces, hydrates to composites with typed components."""
        first = CompositeContent.model_validate({"tone": TextContent(text="cheerful"), "score": NumberContent(number=42)})
        second = CompositeContent.model_validate({"tone": TextContent(text="gloomy"), "score": NumberContent(number=7)})
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE)
        stuff = StuffFactory.make_stuff(concept=concept, content=ListContent[CompositeContent](items=[first, second]), name="combos")
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff)

        hydrated_memory = hydrate_working_memory(json.loads(json.dumps(working_memory.dump_for_transport())))

        hydrated_content = hydrated_memory.get_stuff("combos").content
        assert isinstance(hydrated_content, ListContent)
        hydrated_items = cast("ListContent[CompositeContent]", hydrated_content).items
        assert [type(item) for item in hydrated_items] == [CompositeContent, CompositeContent]
        assert [item.components for item in hydrated_items] == [first.components, second.components]

    @pytest.mark.parametrize(
        ("topic", "plain_value", "expected_value"),
        [
            ("list of numbers", [1, 2], [1, 2]),
            ("tuple of numbers", (1, 2), [1, 2]),
            ("list of plain mappings", [{"latitude": 48.8}], [{"latitude": 48.8}]),
            (
                "list of contents",
                [NumberContent(number=1), NumberContent(number=2)],
                ListContent(items=[NumberContent(number=1), NumberContent(number=2)]),
            ),
            ("tuple of contents", (TextContent(text="a"),), ListContent(items=[TextContent(text="a")])),
        ],
    )
    def test_transport_round_trip_of_a_plain_list_component(self, topic: str, plain_value: Any, expected_value: Any):
        """A plain list of contents hydrates as the typed list, and a list of anything else stays a list rather than failing."""
        composite = CompositeContent.model_validate({"component": plain_value})
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE)
        stuff = StuffFactory.make_stuff(concept=concept, content=composite, name="combo")
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff)

        hydrated_memory = hydrate_working_memory(json.loads(json.dumps(working_memory.dump_for_transport())))

        hydrated_content = hydrated_memory.get_stuff("combo").content
        assert isinstance(hydrated_content, CompositeContent)
        assert hydrated_content.components == {"component": expected_value}, topic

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
