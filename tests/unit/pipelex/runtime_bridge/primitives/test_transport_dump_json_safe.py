"""The transport dump is JSON-safe, and a structure holding temporal or numeric fields hydrates back equal.

`WorkingMemory.dump_for_transport` is what crosses every process boundary: a run's `PipelexPipeRunOutput.output_dict`,
a job's `working_memory_raw`, a leaf's transported memory. `serialize_pipe_output` promises a JSON-safe dict, which a
plain JSON encoder carries with no fallback, so the dump writes temporal values as ISO 8601 strings, and the hydrator
reads them back through the content class the concept names. A non-finite float crosses as a float, never as a null.
"""

import datetime
import json
import math
from collections.abc import Callable, Generator
from typing import Any, cast

import pytest
from pydantic import Field

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_concept_library
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from pipelex.runtime_hub import get_class_registry

_DOMAIN = "transport_json_safe"
_CONCEPT_CODE = "Appointment"
_CONCEPT_REF = f"{_DOMAIN}.{_CONCEPT_CODE}"
_STRICT_CONCEPT_CODE = "StrictAppointment"
_STRICT_CONCEPT_REF = f"{_DOMAIN}.{_STRICT_CONCEPT_CODE}"
_MEASURE_CONCEPT_CODE = "Measure"
_MEASURE_CONCEPT_REF = f"{_DOMAIN}.{_MEASURE_CONCEPT_CODE}"

_OFFSET = datetime.timezone(datetime.timedelta(hours=2))
_FIELD_VALUES: dict[str, Any] = {
    "title": "Dentist",
    "day": datetime.date(2026, 12, 11),
    "starts_at": datetime.datetime(2026, 12, 11, 9, 30, tzinfo=_OFFSET),
    "reminder_time": datetime.time(8, 45),
}
_ISO_VALUES: dict[str, str] = {
    "day": "2026-12-11",
    "starts_at": "2026-12-11T09:30:00+02:00",
    "reminder_time": "08:45:00",
}


def _appointment_blueprint() -> ConceptBlueprint:
    return ConceptBlueprint(
        description="An appointment, with a date, a datetime and a time of day",
        structure={
            "title": ConceptStructureBlueprint(description="What it is", type=ConceptStructureBlueprintFieldType.TEXT, required=True),
            "day": ConceptStructureBlueprint(description="The day", type=ConceptStructureBlueprintFieldType.DATE, required=True),
            "starts_at": ConceptStructureBlueprint(description="When it starts", type=ConceptStructureBlueprintFieldType.DATETIME, required=True),
            "reminder_time": ConceptStructureBlueprint(description="When to remind", type=ConceptStructureBlueprintFieldType.TIME, required=True),
        },
    )


def _measure_blueprint() -> ConceptBlueprint:
    return ConceptBlueprint(
        description="A measure, whose generated number fields accept any float",
        structure={
            "ratio": ConceptStructureBlueprint(description="The ratio", type=ConceptStructureBlueprintFieldType.NUMBER, required=True),
            "mean": ConceptStructureBlueprint(description="The mean", type=ConceptStructureBlueprintFieldType.NUMBER),
        },
    )


class StrictAppointmentContent(StructuredContent):
    """A user-written class whose temporal fields are strict: in Python mode, such a field refuses its ISO string."""

    title: str
    day: datetime.date = Field(strict=True)
    starts_at: datetime.datetime = Field(strict=True)
    reminder_time: datetime.time = Field(strict=True)


class TestTransportDumpJsonSafe:
    @pytest.fixture(scope="class", autouse=True)
    def _open_library(self, load_empty_library: Callable[[], str]) -> None:
        load_empty_library()

    @pytest.fixture
    def appointment_concept(self) -> Generator[Concept, None, None]:
        """The concept and its generated class, as a loaded library holds them."""
        concept = ConceptFactory.make_from_blueprint(
            domain_code=_DOMAIN, concept_code=_CONCEPT_CODE, blueprint_or_string_description=_appointment_blueprint()
        )
        get_concept_library().add_new_concept(concept)
        yield concept
        get_concept_library().remove_concepts_by_concept_refs([_CONCEPT_REF])

    @pytest.fixture
    def strict_appointment_concept(self) -> Generator[Concept, None, None]:
        """A concept whose content class is the user-written strict one."""
        get_class_registry().register_class(StrictAppointmentContent)
        concept = Concept(
            code=_STRICT_CONCEPT_CODE,
            domain_code=_DOMAIN,
            description="An appointment whose temporal fields are strict",
            structure_class_name=StrictAppointmentContent.__name__,
        )
        get_concept_library().add_new_concept(concept)
        yield concept
        get_concept_library().remove_concepts_by_concept_refs([_STRICT_CONCEPT_REF])
        get_class_registry().unregister_class(StrictAppointmentContent)

    @pytest.fixture
    def measure_concept(self) -> Generator[Concept, None, None]:
        """A concept with a required and an optional number field, and its generated class."""
        concept = ConceptFactory.make_from_blueprint(
            domain_code=_DOMAIN, concept_code=_MEASURE_CONCEPT_CODE, blueprint_or_string_description=_measure_blueprint()
        )
        get_concept_library().add_new_concept(concept)
        yield concept
        get_concept_library().remove_concepts_by_concept_refs([_MEASURE_CONCEPT_REF])

    def _make_appointment(self, concept: Concept) -> StuffContent:
        content_class = get_class_registry().get_required_subclass(name=concept.structure_class_name, base_class=StuffContent)
        appointment: StuffContent = content_class.model_validate(_FIELD_VALUES)
        return appointment

    def test_a_single_structure_dumps_iso_strings_and_hydrates_back_equal(self, appointment_concept: Concept) -> None:
        appointment = self._make_appointment(appointment_concept)
        working_memory = WorkingMemory()
        working_memory.root["appointment"] = Stuff(stuff_code="a1", stuff_name="appointment", concept=appointment_concept, content=appointment)

        raw = working_memory.dump_for_transport()

        # A plain JSON encoder carries it, with no `default=` fallback.
        wire = json.loads(json.dumps(raw))
        assert wire == raw
        content_raw = raw["root"]["appointment"]["content"]
        for field_name, iso_value in _ISO_VALUES.items():
            assert content_raw[field_name] == iso_value

        hydrated = hydrate_working_memory(wire)
        hydrated_content = hydrated.root["appointment"].content
        assert type(hydrated_content) is type(appointment)
        assert hydrated_content == appointment
        assert hydrated_content.model_dump() == _FIELD_VALUES

    def test_a_list_of_structures_dumps_json_safe_and_hydrates_back_equal(self, appointment_concept: Concept) -> None:
        appointment = self._make_appointment(appointment_concept)
        working_memory = WorkingMemory()
        working_memory.root["appointments"] = Stuff(
            stuff_code="a2",
            stuff_name="appointments",
            concept=appointment_concept,
            content=ListContent(items=[appointment, appointment.model_copy(update={"title": "Barber"})]),
        )

        wire = json.loads(json.dumps(working_memory.dump_for_transport()))

        hydrated_content = hydrate_working_memory(wire).root["appointments"].content
        assert isinstance(hydrated_content, ListContent)
        hydrated_items = cast("ListContent[StuffContent]", hydrated_content).items
        assert [item.model_dump() for item in hydrated_items] == [_FIELD_VALUES, {**_FIELD_VALUES, "title": "Barber"}]

    def test_a_composite_component_dumps_json_safe_and_hydrates_back_equal(self, appointment_concept: Concept) -> None:
        appointment = self._make_appointment(appointment_concept)
        composite = CompositeContent.model_validate({"appointment": appointment, "noted_on": datetime.date(2026, 12, 1)})
        working_memory = WorkingMemory()
        working_memory.root["bundle"] = Stuff(
            stuff_code="c1",
            stuff_name="bundle",
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE),
            content=composite,
        )

        raw = working_memory.dump_for_transport()
        wire = json.loads(json.dumps(raw))
        # A plain component has no class to read it back through, so it stays its JSON form.
        assert raw["root"]["bundle"]["content"]["noted_on"] == "2026-12-01"

        hydrated_content = hydrate_working_memory(wire).root["bundle"].content
        assert isinstance(hydrated_content, CompositeContent)
        assert hydrated_content.components["appointment"] == appointment

    def test_strict_temporal_fields_hydrate_back_equal(self, strict_appointment_concept: Concept) -> None:
        appointment = StrictAppointmentContent.model_validate(_FIELD_VALUES)
        working_memory = WorkingMemory()
        working_memory.root["single"] = Stuff(stuff_code="s1", stuff_name="single", concept=strict_appointment_concept, content=appointment)
        working_memory.root["several"] = Stuff(
            stuff_code="s2", stuff_name="several", concept=strict_appointment_concept, content=ListContent(items=[appointment])
        )
        working_memory.root["bundle"] = Stuff(
            stuff_code="s3",
            stuff_name="bundle",
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.COMPOSITE),
            content=CompositeContent.model_validate({"appointment": appointment}),
        )

        hydrated = hydrate_working_memory(json.loads(json.dumps(working_memory.dump_for_transport())))

        assert hydrated.root["single"].content == appointment
        hydrated_list = hydrated.root["several"].content
        assert isinstance(hydrated_list, ListContent)
        assert cast("ListContent[StuffContent]", hydrated_list).items == [appointment]
        hydrated_composite = hydrated.root["bundle"].content
        assert isinstance(hydrated_composite, CompositeContent)
        assert hydrated_composite.components["appointment"] == appointment

    @pytest.mark.parametrize(("topic", "value"), [("nan", math.nan), ("infinity", math.inf), ("minus infinity", -math.inf)])
    def test_non_finite_floats_hydrate_back_as_they_were(self, measure_concept: Concept, topic: str, value: float) -> None:
        """A PipeFunc's ratio can be a NaN: written as a null, it would fail a required field and silently empty an optional one."""
        content_class = get_class_registry().get_required_subclass(name=measure_concept.structure_class_name, base_class=StuffContent)
        measure: StuffContent = content_class.model_validate({"ratio": value, "mean": value})
        working_memory = WorkingMemory()
        working_memory.root["single"] = Stuff(stuff_code="m1", stuff_name="single", concept=measure_concept, content=measure)
        working_memory.root["several"] = Stuff(stuff_code="m2", stuff_name="several", concept=measure_concept, content=ListContent(items=[measure]))

        hydrated = hydrate_working_memory(json.loads(json.dumps(working_memory.dump_for_transport())))

        hydrated_list = hydrated.root["several"].content
        assert isinstance(hydrated_list, ListContent)
        for hydrated_measure in [hydrated.root["single"].content, *cast("ListContent[StuffContent]", hydrated_list).items]:
            # A NaN equals nothing, itself included, so the spellings are compared.
            assert repr(hydrated_measure.model_dump()) == repr({"ratio": value, "mean": value}), topic

    def test_a_text_no_json_parser_accepts_still_hydrates(self) -> None:
        """A lone surrogate, which text extracted from a document can hold, crosses the dump and the hydrator unchanged."""
        working_memory = WorkingMemory()
        working_memory.root["text"] = Stuff(
            stuff_code="t1",
            stuff_name="text",
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
            content=TextContent(text="broken \ud800 text"),
        )

        hydrated = hydrate_working_memory(json.loads(json.dumps(working_memory.dump_for_transport())))

        assert hydrated.root["text"].content == TextContent(text="broken \ud800 text")
