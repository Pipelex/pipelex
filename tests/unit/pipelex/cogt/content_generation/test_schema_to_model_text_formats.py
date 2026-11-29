"""A text field stating a format or a pattern crosses the worker boundary as text, its facts asserted as the projection asserts them.

Each case projects a concept as a method declares it, rebuilds its structure class from the schema the way a worker does,
validates a value with the rebuilt class and brings it back into the caller's class through the boundary's JSON dump.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Optional, get_origin
from uuid import UUID

import pytest
from pydantic import BaseModel, Field, HttpUrl, ValidationError, create_model

from pipelex.cogt.content_generation.dry_mock import build_mock_object
from pipelex.cogt.content_generation.object_revalidation import revalidate_leaf_object
from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.language.contract_facts import ValueFormat, format_sample, text_matches_format
from pipelex.system.registries.class_registry_access import get_class_registry

_DOMAIN = "text_format_rebuild"

# Containers whose items rebuild as formatted or patterned texts, at any depth.
_CONTAINERS: list[Any] = [
    list[datetime],
    list[UUID],
    list[HttpUrl],
    set[Annotated[str, Field(pattern=r"^[A-Z]{3}$")]],
    dict[str, UUID],
    tuple[datetime, datetime],
    tuple[UUID, ...],
    Annotated[list[datetime], Field(min_length=2)],
    Annotated[list[datetime], Field(max_length=0)],
    list[datetime] | None,
    list[list[datetime]],
    list[dict[str, UUID | None]],
    dict[Literal["start", "end"], datetime],
    list[datetime | None],
    dict[str, list[datetime]],
    tuple[UUID, int],
    Optional[Annotated[list[datetime], Field(min_length=2)]],  # ruff: ignore[non-pep604-annotation-optional] - an Annotated alias takes no `|`
]


def _structure_class(*, structure: dict[str, dict[str, Any]]) -> type[BaseModel]:
    """The structure class the concept factory builds for these fields, under a concept code no other test uses."""
    blueprint = ConceptBlueprint(
        description="A concept whose fields state contract facts",
        structure={name: ConceptStructureBlueprint.model_validate({"description": "A field", **field}) for name, field in structure.items()},
    )
    concept_code = f"Facts{uuid.uuid4().hex}"
    concept = ConceptFactory.make_from_blueprint(domain_code=_DOMAIN, concept_code=concept_code, blueprint_or_string_description=blueprint)
    return get_class_registry().get_required_subclass(name=concept.structure_class_name, base_class=BaseModel)


def _rebuilt(*, original: type[BaseModel]) -> type[BaseModel]:
    rebuilt = SchemaToModelFactory.make_from_json_schema(original.model_json_schema(), class_name=original.__name__)
    assert rebuilt.model_json_schema() == original.model_json_schema()
    return rebuilt


def _across_the_boundary(*, original: type[BaseModel], values: dict[str, Any]) -> BaseModel:
    """Validate the values with the rebuilt class, then bring them back into the caller's class as a worker's result comes."""
    raw_obj = _rebuilt(original=original).model_validate(values)
    return revalidate_leaf_object(raw_obj, object_class=original, is_mock_built=False, dump_mode="json")


class TestSchemaToModelTextFormats:
    @pytest.mark.parametrize("text_format", list(ValueFormat), ids=str)
    def test_a_text_field_of_each_format_round_trips_as_text(self, text_format: ValueFormat) -> None:
        """A text field stating a format rebuilds as text, accepts a well-formed value and keeps it as written."""
        original = _structure_class(structure={"value": {"type": "text", "format": text_format.value, "required": True}})
        rebuilt = _rebuilt(original=original)
        sample = format_sample(text_format=text_format)

        raw_obj = rebuilt.model_validate({"value": sample})

        assert raw_obj.model_dump(mode="json") == {"value": sample}
        result = revalidate_leaf_object(raw_obj, object_class=original, is_mock_built=False, dump_mode="json")
        assert result.model_dump() == {"value": sample}

    @pytest.mark.parametrize("text_format", list(ValueFormat), ids=str)
    def test_a_malformed_value_of_each_format_is_refused(self, text_format: ValueFormat) -> None:
        """The rebuilt class asserts the format as the projection does, whether or not `email-validator` is installed."""
        rebuilt = _rebuilt(original=_structure_class(structure={"value": {"type": "text", "format": text_format.value, "required": True}}))

        with pytest.raises(ValidationError, match=f"is not well-formed as {text_format}"):
            rebuilt.model_validate({"value": "not a well-formed value"})

    @pytest.mark.parametrize("text_format", list(ValueFormat), ids=str)
    def test_the_dry_run_mock_of_a_rebuilt_format_is_well_formed(self, text_format: ValueFormat) -> None:
        """The facts ride the rebuilt field's metadata, so the dry run's mock of the rebuilt class honours the format."""
        rebuilt = _rebuilt(original=_structure_class(structure={"value": {"type": "text", "format": text_format.value, "required": True}}))

        mock_value = build_mock_object(rebuilt).model_dump()["value"]

        assert isinstance(mock_value, str)
        assert text_matches_format(text=mock_value, text_format=text_format)

    def test_a_timestamp_in_a_text_field_is_kept_exactly_as_written(self) -> None:
        """A date-time and a UUID stated as text formats come back as the text they were, never a `datetime` or a `UUID`."""
        original = _structure_class(
            structure={"seen_at": {"type": "text", "format": "date-time"}, "identifier": {"type": "text", "format": "uuid"}},
        )
        values = {"seen_at": "2026-01-01T09:00:00.5+02:00", "identifier": "123E4567-E89B-42D3-A456-426614174000"}

        result = _across_the_boundary(original=original, values=values)

        assert result.model_dump() == values

    def test_a_datetime_field_still_takes_a_date_time_without_an_offset(self) -> None:
        """A `datetime` field writes the schema of a date-time text, and its rebuilt text still takes what `datetime` takes."""
        original = _structure_class(structure={"sent_at": {"type": "datetime", "required": True}})

        result = _across_the_boundary(original=original, values={"sent_at": "2026-01-01T09:00:00"})

        assert result.model_dump() == {"sent_at": datetime(2026, 1, 1, 9, 0)}

    def test_a_format_keeps_its_lengths_and_its_pattern(self) -> None:
        """Lengths, a pattern and a format on one text field all survive the rebuild and are all asserted."""
        original = _structure_class(
            structure={"site": {"type": "text", "format": "uri", "min_length": 16, "max_length": 30, "pattern": r"\.org/", "required": True}},
        )
        rebuilt = _rebuilt(original=original)

        assert rebuilt.model_validate({"site": "https://mthds.org/"}).model_dump() == {"site": "https://mthds.org/"}
        for refused in ("https://a.org/", "https://mthds.org/" + "a" * 20, "https://mthds.com/", "not a uri .org/ at all"):
            with pytest.raises(ValidationError):
                rebuilt.model_validate({"site": refused})

    def test_a_pattern_pydantic_cannot_read_rebuilds_and_is_asserted(self) -> None:
        """A look-ahead and a back-reference, which pydantic's own `pattern` refuses to compile, are searched as the projection searches them."""
        original = _structure_class(
            structure={"code": {"type": "text", "pattern": r"^(?!x)[a-z]+$", "required": True}, "pair": {"type": "text", "pattern": r"^(\w)\1$"}},
        )

        result = _across_the_boundary(original=original, values={"code": "abc", "pair": "zz"})

        assert result.model_dump() == {"code": "abc", "pair": "zz"}
        rebuilt = _rebuilt(original=original)
        for refused in ({"code": "xabc"}, {"code": "abc", "pair": "zy"}):
            with pytest.raises(ValidationError, match="does not match the pattern"):
                rebuilt.model_validate(refused)

    def test_a_number_beside_a_patterned_text_is_a_union_not_a_decimal(self) -> None:
        """A number beside a string whose pattern is no `Decimal`'s rebuilds as the union of a number and a patterned text."""
        schema = {
            "title": f"NumberOrCode_{uuid.uuid4().hex}",
            "type": "object",
            "properties": {"x": {"anyOf": [{"type": "number"}, {"type": "string", "pattern": "^(?!x)[0-9]+$"}], "title": "X"}},
            "required": ["x"],
        }

        rebuilt = SchemaToModelFactory.make_from_json_schema(schema, class_name="NumberOrCode")

        assert rebuilt.model_json_schema() == schema
        assert rebuilt.model_validate({"x": "12"}).model_dump() == {"x": "12"}
        assert rebuilt.model_validate({"x": 1.5}).model_dump() == {"x": 1.5}
        with pytest.raises(ValidationError):
            rebuilt.model_validate({"x": "x1"})

    def test_a_field_that_may_hold_nothing_keeps_its_examples(self) -> None:
        """A field with examples that may hold nothing writes them on its arm that holds a value, and they survive the rebuild."""
        original = _structure_class(
            structure={
                "label": {"type": "text", "examples": ["Market day"]},
                "site": {"type": "text", "format": "uri", "examples": ["https://mthds.org/"]},
            },
        )

        result = _across_the_boundary(original=original, values={"label": "Fair", "site": "https://mthds.org/fair"})

        assert result.model_dump() == {"label": "Fair", "site": "https://mthds.org/fair"}
        assert _across_the_boundary(original=original, values={}).model_dump() == {"label": None, "site": None}

    @pytest.mark.parametrize("annotation", _CONTAINERS, ids=str)
    def test_the_dry_run_mock_of_a_rebuilt_container_of_formatted_text_is_valid(self, annotation: Any) -> None:
        """Items rebuilt as formatted or patterned texts are mocked with values their facts accept, inside any container."""
        original = create_model(f"Container{uuid.uuid4().hex}", value=(annotation, ...))
        rebuilt = _rebuilt(original=original)

        raw_obj = build_mock_object(rebuilt)

        assert revalidate_leaf_object(raw_obj, object_class=original, is_mock_built=True, dump_mode="json").model_dump()["value"] is not None
        assert original.model_validate(raw_obj.model_dump(mode="json")) is not None
        if get_origin(annotation) is not Literal and "min_length=2" in str(annotation):
            assert len(raw_obj.model_dump()["value"]) == 2

    @pytest.mark.parametrize("pattern", [r"^\p{L}+$", r"^(?<code>[A-Z]{3})$"], ids=["unicode class", "named group"])
    def test_a_pattern_only_pydantic_reads_still_rebuilds(self, pattern: str) -> None:
        """A Python class's pattern that the standard's engines refuse is searched by pydantic's engine, as in the original class."""
        original = create_model(f"Patterned{uuid.uuid4().hex}", value=(Annotated[str, Field(pattern=pattern)], ...))
        rebuilt = _rebuilt(original=original)

        assert rebuilt.model_validate({"value": "ABC"}).model_dump() == {"value": "ABC"}
        with pytest.raises(ValidationError):
            rebuilt.model_validate({"value": "12"})

    def test_the_dry_run_mock_of_a_rebuilt_patterned_text_keeps_its_authored_examples(self) -> None:
        """A rebuilt patterned text carries no examples in its facts, so its authored examples still feed the mock."""
        original = create_model(
            f"Exampled{uuid.uuid4().hex}",
            code=(Annotated[str, Field(pattern=r"^[A-Z]{3}-\d{2}$", examples=["ABC-12"])], ...),
        )
        rebuilt = _rebuilt(original=original)

        assert build_mock_object(rebuilt).model_dump() == {"code": "ABC-12"}
