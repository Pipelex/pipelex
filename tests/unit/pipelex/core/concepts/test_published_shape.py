"""Which fields of a structure class its descriptions state, and that a class marking none is described as before."""

import json
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field, RootModel
from pydantic.json_schema import GenerateJsonSchema

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.published_shape import PublishedJsonSchema, published_fields, requires_an_excluded_field


class _Marked(BaseModel):
    shown: str
    by_value: int = Field(default=1, exclude=True)
    by_annotation: Annotated[str, Field(exclude=True)] = "kept"
    unmarked: str = Field(default="shown", exclude=False)


class _Republished(_Marked):
    by_value: int = Field(default=2)


class _RequiresMarked(BaseModel):
    shown: str | None = None
    needed: str = Field(exclude=True)


class _Holder(BaseModel):
    held: _Marked = Field(default=_Marked(shown="here"))


class _Cat(BaseModel):
    species: Literal["cat"] = Field(default="cat", exclude=True)
    lives: int


class _Dog(BaseModel):
    species: Literal["dog"] = Field(default="dog", exclude=True)
    tricks: int


class _MarkedUnion(BaseModel):
    pet: _Cat | _Dog = Field(discriminator="species")


class _Circle(BaseModel):
    shape: Literal["circle"] = "circle"
    radius: float


class _Square(BaseModel):
    shape: Literal["square"] = "square"
    side: float


class _ShapeRoot(RootModel[_Square]):
    """A variant that has no field of its own to state."""


class _PlainUnion(BaseModel):
    drawing: _Circle | _Square = Field(discriminator="shape")
    maybe: _ShapeRoot | None = None


class TestPublishedShape:
    def test_marked_fields_are_left_out_however_the_mark_is_carried(self) -> None:
        assert list(published_fields(model_class=_Marked)) == ["shown", "unmarked"]
        assert list(_Marked.model_json_schema(schema_generator=PublishedJsonSchema)["properties"]) == ["shown", "unmarked"]

    def test_a_subclass_declaring_the_field_again_without_the_mark_publishes_it(self) -> None:
        assert list(published_fields(model_class=_Republished)) == ["shown", "by_value", "unmarked"]
        assert list(_Republished.model_json_schema(schema_generator=PublishedJsonSchema)["properties"]) == ["shown", "by_value", "unmarked"]

    def test_a_required_marked_field_is_told_from_a_defaulted_one(self) -> None:
        assert requires_an_excluded_field(model_class=_RequiresMarked)
        assert not requires_an_excluded_field(model_class=_Marked)
        assert "required" not in _RequiresMarked.model_json_schema(schema_generator=PublishedJsonSchema)

    def test_the_default_of_a_field_holding_the_class_leaves_them_out(self) -> None:
        json_schema = _Holder.model_json_schema(schema_generator=PublishedJsonSchema)

        assert json_schema["properties"]["held"]["default"] == {"shown": "here", "unmarked": "shown"}

    def test_a_marked_discriminator_is_not_named(self) -> None:
        json_schema = _MarkedUnion.model_json_schema(schema_generator=PublishedJsonSchema)

        assert "species" not in json.dumps(json_schema)
        assert len(json_schema["properties"]["pet"]["oneOf"]) == 2

    @pytest.mark.parametrize(
        "model_class",
        [
            _PlainUnion,
            *[native_code.structure_class for native_code in NativeConceptCode if native_code.structure_class is not None],
        ],
    )
    def test_a_class_marking_no_field_is_described_as_pydantic_describes_it(self, model_class: type[BaseModel]) -> None:
        published = model_class.model_json_schema(schema_generator=PublishedJsonSchema)

        assert json.dumps(published) == json.dumps(model_class.model_json_schema(schema_generator=GenerateJsonSchema))
        assert published_fields(model_class=model_class) == model_class.model_fields
