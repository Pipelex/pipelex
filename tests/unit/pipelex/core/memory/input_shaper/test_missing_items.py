"""An absence document a caller sends: read in the list of an input declared `X?[]`, refused everywhere else."""

from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.exceptions import InputShapingError, MissingItemRefusedError
from pipelex.core.memory.input_shaper import InputShaper
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.stuffs.exceptions import StuffFactoryError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import DictStuff
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_concept_library

_CHAIN = {
    "_absent": True,
    "variable_name": "shouts",
    "kind": "skipped",
    "reason": "Skipped: 'readings' is absent.",
    "producing_pipe": "shout",
    "upstream": {"variable_name": "readings", "kind": "declared_absent", "reason": "Nothing to read.", "producing_pipe": "read"},
}
_OWN = {"_absent": True, "variable_name": "notes", "kind": "not_provided", "reason": "The page is blank."}


def _specs(declared: str) -> InputStuffSpecs:  # kw-only: ignore
    return InputStuffSpecsFactory.make_from_blueprint(
        concept_provider=get_concept_library(), domain_code="shaper_test", blueprint={"notes": declared}
    )


def _shape(declared: str, *, value: Any) -> Any:
    memory = InputShaper.shape({"notes": value}, concept_provider=get_concept_library(), input_specs=_specs(declared), read_scope=None)
    return memory.get_stuff("notes").content


def _gap(reason: str) -> GapContent:  # kw-only: ignore
    return GapContent(record=AbsenceRecord(variable_name="notes", kind=AbsenceKind.NOT_PROVIDED, reason=reason))


class TestMissingItems:
    @pytest.mark.parametrize(
        ("topic", "value"),
        [
            ("bare list", ["a", _OWN, "b"]),
            ("envelope", {"concept": "native.Text", "content": [{"text": "a"}, _OWN, {"text": "b"}]}),
            ("dict stuff", DictStuff(concept="native.Text", content=[{"text": "a"}, _OWN, {"text": "b"}])),
            ("prebuilt list", ListContent(items=[TextContent(text="a"), GapContent.model_validate(_OWN), TextContent(text="b")])),
            ("list of contents", [TextContent(text="a"), GapContent.model_validate(_OWN), TextContent(text="b")]),
        ],
    )
    def test_a_gap_keeps_its_place_in_every_form_of_a_list(self, topic: str, value: Any) -> None:
        content = _shape("Text?[]", value=value)

        assert content.items == [TextContent(text="a"), _gap("The page is blank."), TextContent(text="b")], topic

    def test_only_the_reason_the_item_is_really_missing_for_is_kept(self) -> None:
        assert _shape("Text?[]", value=[_CHAIN]).items == [_gap("Nothing to read.")]

    @pytest.mark.parametrize("declared", ["Text?[]", "Page?[]", "Anything?[]"])
    def test_a_list_missing_every_item_is_a_list_of_gaps(self, declared: str) -> None:
        assert _shape(declared, value=[_OWN, _OWN]).items == [_gap("The page is blank.")] * 2

    @pytest.mark.parametrize("concept", ["native.Image", "native.Number", "nowhere.Unknown"])
    def test_an_envelope_of_gaps_alone_is_refused_for_its_concept(self, concept: str) -> None:
        with pytest.raises((InputShapingError, StuffFactoryError)):
            _shape("Text?[]", value={"concept": concept, "content": [_OWN]})

    def test_an_envelope_of_gaps_alone_keeps_its_concept(self) -> None:
        memory = InputShaper.shape(
            {"notes": {"concept": "native.Text", "content": [_OWN, _OWN]}},
            concept_provider=get_concept_library(),
            input_specs=_specs("Anything?[]"),
            read_scope=None,
        )
        assert memory.get_stuff("notes").concept.concept_ref == "native.Text"

    @pytest.mark.parametrize(
        ("topic", "declared", "value"),
        [
            ("a plain list", "Text[]", ["a", _OWN]),
            ("a list of a fixed count", "Text[2]", ["a", _OWN]),
            ("a list of raw data", "JSON[]", [{"a": 1}, _OWN]),
            ("one value taking a list", "Dynamic", ["a", _OWN]),
            ("in place of a plain list", "Text[]", _OWN),
            ("in place of a list with gaps", "Text?[]", _OWN),
            ("in place of a list with gaps, in an envelope", "Text?[]", {"concept": "native.Text", "content": _OWN}),
            ("a document that says nothing", "Text?[]", ["a", {"_absent": True}]),
        ],
    )
    def test_an_absence_document_is_refused_anywhere_else(self, topic: str, declared: str, value: Any) -> None:
        with pytest.raises(MissingItemRefusedError) as exc_info:
            _shape(declared, value=value)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.INPUT_INVALID, topic
        assert "The page is blank." not in str(exc_info.value), topic

    def test_one_value_is_never_replaced_by_an_absence_document(self) -> None:
        with pytest.raises(InputShapingError):
            _shape("Text", value=_OWN)
