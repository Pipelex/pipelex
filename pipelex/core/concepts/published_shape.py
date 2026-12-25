"""The shape of a structure class as it is described outside the process: every field but the excluded ones.

An author marks a field `Field(exclude=True)` on a hand-written structure class to say it is never serialized. Every
description of the class handed to a caller follows the mark, so the field is absent whole, its name, description,
default and constraints: the input-form and output-form descriptors, the JSON Schemas of the I/O contracts, of the
graph's concept registry and of an output rendering, and the examples of an inputs template and of an output
rendering. The two readings of the rule live here, one for a reflection that walks a class's fields and one for a JSON
Schema that pydantic generates, so the descriptions of a class cannot disagree about which fields it has.

The mark is pydantic's own reading, `FieldInfo.exclude`, which already accounts for `Annotated`, for inheritance and for
a subclass that declares the field again. `exclude_if` depends on a value, so a field carrying it is described.

It is a rule about descriptions only. The class still validates and holds the field, a caller who sends it is still
read, and what a model is asked to generate is still the whole class.
"""

from collections.abc import Mapping
from typing import Any, cast

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode, JsonSchemaValue
from pydantic_core import core_schema
from typing_extensions import override

from pipelex.core.concepts.annotation_shapes import root_annotation_of

# What pydantic asks `field_is_present` about: its own alias, `CoreSchemaField`, is private.
PublishableField = core_schema.ModelField | core_schema.DataclassField | core_schema.TypedDictField | core_schema.ComputedField


def published_fields(*, model_class: type[BaseModel]) -> dict[str, FieldInfo]:
    """The fields of a structure class that its descriptions state, in declared order: those not marked `exclude=True`."""
    return {field_name: field_info for field_name, field_info in model_class.model_fields.items() if not field_info.exclude}


def requires_an_excluded_field(*, model_class: type[BaseModel]) -> bool:
    """Whether the class demands a field that its descriptions leave out, one marked `exclude=True` with no default.

    A `RootModel` is its root value, so the question is asked of the class its root holds.
    """
    if model_class.__pydantic_root_model__:
        root_annotation = root_annotation_of(root_model_class=model_class)
        return (
            isinstance(root_annotation, type) and issubclass(root_annotation, BaseModel) and requires_an_excluded_field(model_class=root_annotation)
        )
    return any(field_info.exclude and field_info.is_required() for field_info in model_class.model_fields.values())


class PublishedJsonSchema(GenerateJsonSchema):
    """Pydantic's JSON Schema generator, leaving out the fields marked `exclude=True` at every depth.

    Pydantic leaves them out of a schema generated in serialization mode only. A published schema is generated in
    validation mode, which states what a value may be written as rather than how it is dumped, and leaves them out too.
    """

    @override
    def field_is_present(self, field: PublishableField) -> bool:
        return super().field_is_present(field) and not field.get("serialization_exclude")

    @override
    def generate(self, schema: core_schema.CoreSchema, mode: JsonSchemaMode = "validation") -> JsonSchemaValue:
        """The schema, whose discriminated unions name their discriminator only when their variants state that field.

        Pydantic names the discriminating field from the union itself, so a variant leaving it out is the sign that the
        field is marked. The unions are read once the schema is whole, since a recursive union refers to a definition
        that does not exist yet while it is being written.
        """
        json_schema = super().generate(schema, mode=mode)
        definitions = {self.ref_template.format(model=name): definition for name, definition in json_schema.get("$defs", {}).items()}
        _drop_unstated_discriminators(node=json_schema, definitions=definitions)
        return json_schema


# The keywords pydantic writes schemas under, by what they hold: one schema, a list of them, or a mapping of names to them.
# Every other keyword holds a value, or metadata an author wrote (`json_schema_extra`), which is published as written.
_SCHEMA_KEYWORDS = frozenset({"items", "additionalProperties", "propertyNames", "contentSchema"})
_SCHEMA_LIST_KEYWORDS = frozenset({"anyOf", "oneOf", "prefixItems"})
_SCHEMA_MAPPING_KEYWORDS = frozenset({"properties", "patternProperties", "$defs"})


def _drop_unstated_discriminators(*, node: Any, definitions: Mapping[str, JsonSchemaValue]) -> None:
    """Drop, in place and at every depth, the discriminator of each union one of whose variants leaves that field out.

    The variants of such a union become plain alternatives, `anyOf`: without the field that told them apart, one value
    may fit several of them, which `oneOf` refuses.
    """
    if not isinstance(node, dict):
        return
    json_schema = cast("JsonSchemaValue", node)
    for sub_schema in _sub_schemas(json_schema=json_schema):
        _drop_unstated_discriminators(node=sub_schema, definitions=definitions)
    discriminator = json_schema.get("discriminator")
    variants = json_schema.get("oneOf")
    if not isinstance(discriminator, dict) or not isinstance(variants, list):
        return
    property_name = cast("dict[str, Any]", discriminator).get("propertyName")
    if isinstance(property_name, str) and any(
        _leaves_property_out(node=variant, property_name=property_name, definitions=definitions, visited=frozenset())
        for variant in cast("list[Any]", variants)
    ):
        del json_schema["discriminator"]
        json_schema["anyOf"] = json_schema.pop("oneOf")


def _sub_schemas(*, json_schema: JsonSchemaValue) -> list[Any]:
    """The schemas directly inside a schema, the inline ones of a discriminator's mapping included."""
    sub_schemas: list[Any] = []
    for keyword, value in json_schema.items():
        if keyword in _SCHEMA_KEYWORDS:
            sub_schemas.append(value)
        elif keyword in _SCHEMA_LIST_KEYWORDS and isinstance(value, list):
            sub_schemas.extend(cast("list[Any]", value))
        elif keyword in _SCHEMA_MAPPING_KEYWORDS and isinstance(value, dict):
            sub_schemas.extend(cast("dict[str, Any]", value).values())
        elif keyword == "discriminator" and isinstance(value, dict):
            variant_by_tag = cast("dict[str, Any]", value).get("mapping")
            if isinstance(variant_by_tag, dict):
                # A plain reference is a string here; a variant that is itself a union is written out.
                sub_schemas.extend(cast("dict[str, Any]", variant_by_tag).values())
    return sub_schemas


def _leaves_property_out(*, node: Any, property_name: str, definitions: Mapping[str, JsonSchemaValue], visited: frozenset[str]) -> bool:
    """Whether an object schema, or one of the objects a reference or a nested union leads to, does not state a property."""
    if not isinstance(node, dict):
        return False
    json_schema = cast("JsonSchemaValue", node)
    ref: str | None = json_schema.get("$ref")
    if ref is not None:
        if ref in visited or ref not in definitions:
            return False
        return _leaves_property_out(node=definitions[ref], property_name=property_name, definitions=definitions, visited=visited | {ref})
    properties: dict[str, Any] | None = json_schema.get("properties")
    if properties is not None:
        return property_name not in properties
    alternatives: list[JsonSchemaValue] = [*json_schema.get("oneOf", []), *json_schema.get("anyOf", [])]
    return any(
        _leaves_property_out(node=alternative, property_name=property_name, definitions=definitions, visited=visited) for alternative in alternatives
    )
