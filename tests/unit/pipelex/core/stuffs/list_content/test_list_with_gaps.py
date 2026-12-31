"""A list whose items may be missing: how a gap prints, tests, is written, is read back and is refused where it cannot be read."""

from typing import Any, cast

import pytest
from pydantic import ValidationError

from pipelex.cogt.doc_gen.plain_data import plain_data
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.exceptions import StuffContentTypeError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.runtime_bridge.primitives.hydration import hydrate_content, hydrate_working_memory
from pipelex.runtime_hub import get_class_registry
from pipelex.tools.jinja2.exceptions import Jinja2TemplateRenderError
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_sync
from pipelex.tools.jinja2.template_category import TemplateCategory

_ORIGIN = AbsenceRecord(variable_name="kept", kind=AbsenceKind.DECLARED_ABSENT, reason="Nothing to keep.", producing_pipe="keep")
_GAP = GapContent(
    record=AbsenceRecord(
        variable_name="captions", kind=AbsenceKind.SKIPPED, reason="Skipped: 'kept' is absent.", producing_pipe="caption", upstream=_ORIGIN
    )
)


class _Basket(ListContent[TextContent]):
    """A structure class that is itself a list, with a field of its own."""

    label: str


def _stuff(content: StuffContent, *, name: str = "captions", concept_code: NativeConceptCode = NativeConceptCode.TEXT) -> Stuff:
    return StuffFactory.make_stuff(concept=ConceptFactory.make_native_concept(native_concept_code=concept_code), content=content, name=name)


def _list_with_a_gap() -> ListContent[StuffContent]:
    return ListContent[StuffContent](items=[TextContent(text="one"), _GAP, TextContent(text="three")])


def _render(template: str) -> str:  # kw-only: ignore
    return render_jinja2_sync(
        template, template_category=TemplateCategory.BASIC, templating_context={"captions": StuffArtefact(_stuff(_list_with_a_gap()))}
    )


class TestListWithGaps:
    def test_a_gap_is_false_and_prints_why_the_item_is_really_missing(self) -> None:
        assert not _GAP
        assert _GAP.reason == "Nothing to keep."
        assert _GAP.rendered_plain() == "Nothing to keep."

    def test_the_length_counts_the_gaps_and_the_values_leave_them_out(self) -> None:
        content = _list_with_a_gap()

        assert len(content) == 3
        assert [item.rendered_plain() for item in content.values] == ["one", "three"]
        assert content.gaps == [_GAP]
        without_gaps = content.without_gaps()
        assert len(without_gaps) == 2
        assert len(content) == 3

    @pytest.mark.parametrize("concept_code", [NativeConceptCode.TEXT, NativeConceptCode.IMAGE, NativeConceptCode.NUMBER, NativeConceptCode.JSON])
    def test_a_list_of_any_concept_reads_its_gaps_back(self, concept_code: NativeConceptCode) -> None:
        concept = ConceptFactory.make_native_concept(native_concept_code=concept_code)

        content = hydrate_content([_GAP.model_dump()], concept=concept)

        assert isinstance(content, ListContent)
        assert cast("ListContent[StuffContent]", content).items == [_GAP]

    def test_a_memory_crosses_a_transport_with_its_gaps_and_nothing_added_to_them(self) -> None:
        memory = WorkingMemory()
        memory.add_new_stuff(name="captions", stuff=_stuff(_list_with_a_gap()))
        memory.add_new_stuff(
            name="images", stuff=_stuff(ListContent[StuffContent](items=[_GAP]), name="images", concept_code=NativeConceptCode.IMAGE)
        )
        composite = CompositeContent.model_validate({"captions": _list_with_a_gap()})
        memory.add_new_stuff(name="both", stuff=_stuff(composite, name="both", concept_code=NativeConceptCode.COMPOSITE))

        raw = memory.dump_for_transport()
        hydrated = hydrate_working_memory(raw)

        assert raw["root"]["captions"]["content"][1] == _GAP.record.as_document()
        for name in ("captions", "images"):
            original = cast("ListContent[StuffContent]", memory.get_stuff(name).content)
            assert cast("ListContent[StuffContent]", hydrated.get_stuff(name).content).items == original.items
        held = cast("ListContent[StuffContent]", cast("Any", hydrated.get_stuff("both").content).captions)
        assert held.gaps == [_GAP]

    def test_a_list_held_in_a_list_crosses_a_transport_with_the_class_of_its_items(self) -> None:
        memory = WorkingMemory()
        nested = ListContent[StuffContent](items=[_list_with_a_gap(), _GAP])
        memory.add_new_stuff(name="nested", stuff=_stuff(nested, name="nested", concept_code=NativeConceptCode.ANYTHING))

        hydrated = cast("ListContent[StuffContent]", hydrate_working_memory(memory.dump_for_transport()).get_stuff("nested").content)

        assert hydrated.items[1] == _GAP
        assert cast("ListContent[StuffContent]", hydrated.items[0]).items == _list_with_a_gap().items

    def test_a_structure_class_that_is_a_list_reaches_a_worker_as_itself(self) -> None:
        get_class_registry().register_class(_Basket)
        basket = _Basket(items=[TextContent(text="one")], label="first pick")
        memory = WorkingMemory()
        memory.add_new_stuff(
            name="baskets", stuff=_stuff(ListContent[StuffContent](items=[basket]), name="baskets", concept_code=NativeConceptCode.ANYTHING)
        )
        try:
            hydrated = cast("ListContent[StuffContent]", hydrate_working_memory(memory.dump_for_transport()).get_stuff("baskets").content)
        finally:
            get_class_registry().unregister_class_by_name(_Basket.__name__)

        assert hydrated.items == [basket]

    def test_a_document_breaking_the_standard_is_no_gap(self) -> None:
        with pytest.raises(ValidationError):
            GapContent.model_validate({"_absent": True, "variable_name": "x", "kind": "failed", "reason": "no problem stated"})

    def test_a_template_tells_a_gap_from_a_value_and_prints_its_reason(self) -> None:
        template = "{% for caption in captions %}{% if caption %}[{{ caption.text }}]{% else %}<{{ caption }}>{% endif %}{% endfor %}"
        assert _render(template) == "[one]<Nothing to keep.>[three]"
        assert _render("{{ captions | length }}/{{ captions | select | list | length }}") == "3/2"

    @pytest.mark.parametrize(
        "template",
        [
            "{% for caption in captions %}{{ caption.text }}{% endfor %}",
            "{{ captions[1].text }}",
            "{{ captions[1]['text'] }}",
            "{{ captions | map(attribute='text') | join }}",
            "{{ captions[1].reason }}",
            "{{ captions[1].text | default('nothing') }}",
        ],
    )
    def test_a_template_reading_a_field_of_a_gap_fails_the_render(self, template: str) -> None:
        with pytest.raises(Jinja2TemplateRenderError, match="missing from its list"):
            _render(template)

    def test_a_list_read_as_values_alone_is_refused_and_says_how_to_read_it(self) -> None:
        stuff = _stuff(_list_with_a_gap())

        with pytest.raises(StuffContentTypeError, match="get_stuff_as_list_with_gaps"):
            stuff.as_list_of_fixed_content_type(TextContent)
        assert stuff.as_list_with_gaps(item_type=TextContent).items[1] == _GAP
        with pytest.raises(StuffContentTypeError):
            stuff.as_list_with_gaps(item_type=ImageContent)

    def test_a_path_going_past_a_list_leaves_its_gaps_out(self) -> None:
        memory = WorkingMemory()
        memory.add_new_stuff(name="captions", stuff=_stuff(_list_with_a_gap()))

        assert memory.get_typed_object_or_attribute(name="captions.text", wanted_type=str, accept_list=True) == ["one", "three"]

    def test_a_document_prints_the_reason_in_the_place_of_the_item(self) -> None:
        assert plain_data(_list_with_a_gap()) == ["one", "Nothing to keep.", "three"]
