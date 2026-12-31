"""Which fields of a structure class its descriptions state, and that a class marking none is described as before."""

import json
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel
from pydantic.json_schema import GenerateJsonSchema

from pipelex.core.concepts.caller_input_json_schema import CallerInputJsonSchema
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.published_shape import PublishedJsonSchema, published_fields, requires_an_excluded_field
from pipelex.core.stuffs.yes_no_content import YesNoContent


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


class _Lynx(BaseModel):
    species: Literal["lynx"] = Field(default="lynx", exclude=True)
    gait: Literal["stalks"] = "stalks"


class _Wolf(BaseModel):
    species: Literal["wolf"] = Field(default="wolf", exclude=True)
    gait: Literal["trots"] = "trots"


class _Fish(BaseModel):
    species: Literal["fish"] = "fish"


class _MarkedUnion(BaseModel):
    pet: _Cat | _Dog = Field(discriminator="species")


class _MarkedInnerUnion(BaseModel):
    """A union nested in another, whose outer discriminator only the inner variants leave out."""

    pet: Annotated[Annotated[_Lynx | _Wolf, Field(discriminator="gait")] | _Fish, Field(discriminator="species")]


class _MarkedGait(BaseModel):
    species: Literal["cat"] = "cat"
    gait: Literal["stalks"] = Field(default="stalks", exclude=True)


class _OtherMarkedGait(BaseModel):
    species: Literal["cat"] = "cat"
    gait: Literal["trots"] = Field(default="trots", exclude=True)


class _MarkedInnerDiscriminator(BaseModel):
    """A union nested in another, whose own discriminator is the one left out."""

    pet: Annotated[Annotated[_MarkedGait | _OtherMarkedGait, Field(discriminator="gait")] | _Fish, Field(discriminator="species")]


class _WithMetadata(BaseModel):
    """A class whose author adds metadata that is no schema, though it is spelled with the keywords of one."""

    model_config = ConfigDict(
        json_schema_extra={
            "x-display": {"properties": ["house", "flat"]},
            "x-doc": {"discriminator": {"propertyName": "kind"}, "oneOf": [{"properties": {"size": {}}}, "other"]},
        }
    )

    size: int = Field(default=1, json_schema_extra={"example": {"properties": ["one", "two"]}})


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


class _Leaf(BaseModel):
    kind: Literal["leaf"] = "leaf"


class _Branch(BaseModel):
    kind: Literal["branch"] = "branch"
    children: list[Annotated["_Leaf | _Branch", Field(discriminator="kind")]]


class _Tree(BaseModel):
    root: Annotated[_Leaf | _Branch, Field(discriminator="kind")]


class _RootOfRequiresMarked(RootModel[_RequiresMarked]):
    """A root model, which is described as the class it holds."""


class _VerdictAlone(YesNoContent):
    probability: float | None = Field(default=None, exclude=True)


class TestPublishedShape:
    def test_marked_fields_are_left_out_however_the_mark_is_carried(self) -> None:
        assert list(published_fields(model_class=_Marked)) == ["shown", "unmarked"]
        assert list(_Marked.model_json_schema(schema_generator=PublishedJsonSchema)["properties"]) == ["shown", "unmarked"]

    def test_a_subclass_declaring_the_field_again_without_the_mark_publishes_it(self) -> None:
        assert list(published_fields(model_class=_Republished)) == ["shown", "by_value", "unmarked"]
        assert list(_Republished.model_json_schema(schema_generator=PublishedJsonSchema)["properties"]) == ["shown", "by_value", "unmarked"]

    def test_a_required_marked_field_is_told_from_a_defaulted_one(self) -> None:
        assert requires_an_excluded_field(model_class=_RequiresMarked)
        assert requires_an_excluded_field(model_class=_RootOfRequiresMarked)
        assert not requires_an_excluded_field(model_class=_Marked)
        assert "required" not in _RequiresMarked.model_json_schema(schema_generator=PublishedJsonSchema)

    def test_the_default_of_a_field_holding_the_class_leaves_them_out(self) -> None:
        json_schema = _Holder.model_json_schema(schema_generator=PublishedJsonSchema)

        assert json_schema["properties"]["held"]["default"] == {"shown": "here", "unmarked": "shown"}

    def test_a_marked_discriminator_is_not_named(self) -> None:
        json_schema = _MarkedUnion.model_json_schema(schema_generator=PublishedJsonSchema)

        assert "species" not in json.dumps(json_schema)
        assert len(json_schema["properties"]["pet"]["anyOf"]) == 2

    def test_a_discriminator_marked_on_nested_variants_is_not_named(self) -> None:
        pet = _MarkedInnerUnion.model_json_schema(schema_generator=PublishedJsonSchema)["properties"]["pet"]

        assert "discriminator" not in pet
        assert len(pet["anyOf"]) == 2
        inner_union = next(variant for variant in pet["anyOf"] if "oneOf" in variant)
        assert inner_union["discriminator"]["propertyName"] == "gait"

    def test_a_marked_discriminator_of_an_inner_union_is_named_nowhere(self) -> None:
        json_schema = _MarkedInnerDiscriminator.model_json_schema(schema_generator=PublishedJsonSchema)

        assert "gait" not in json.dumps(json_schema["properties"])
        assert json_schema["properties"]["pet"]["discriminator"]["propertyName"] == "species"

    def test_a_yes_no_class_marking_its_probability_keeps_its_verdict_alone(self) -> None:
        json_schema = _VerdictAlone.model_json_schema(schema_generator=CallerInputJsonSchema)

        assert list(json_schema["properties"]) == ["yes_no"]

    @pytest.mark.parametrize(
        "model_class",
        [
            _PlainUnion,
            _Tree,
            _WithMetadata,
            *[native_code.structure_class for native_code in NativeConceptCode if native_code.structure_class is not None],
        ],
    )
    def test_a_class_marking_no_field_is_described_as_pydantic_describes_it(self, model_class: type[BaseModel]) -> None:
        published = model_class.model_json_schema(schema_generator=PublishedJsonSchema)

        assert json.dumps(published) == json.dumps(model_class.model_json_schema(schema_generator=GenerateJsonSchema))
        assert published_fields(model_class=model_class) == model_class.model_fields
