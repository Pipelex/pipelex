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

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema
from typing_extensions import override

# What pydantic asks `field_is_present` about: its own alias, `CoreSchemaField`, is private.
PublishableField = core_schema.ModelField | core_schema.DataclassField | core_schema.TypedDictField | core_schema.ComputedField


def published_fields(*, model_class: type[BaseModel]) -> dict[str, FieldInfo]:
    """The fields of a structure class that its descriptions state, in declared order: those not marked `exclude=True`."""
    return {field_name: field_info for field_name, field_info in model_class.model_fields.items() if not field_info.exclude}


def requires_an_excluded_field(*, model_class: type[BaseModel]) -> bool:
    """Whether the class demands a field that its descriptions leave out, one marked `exclude=True` with no default."""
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
    def tagged_union_schema(self, schema: core_schema.TaggedUnionSchema) -> JsonSchemaValue:
        """A discriminated union, naming its discriminator only when its variants state that field.

        Pydantic names the discriminating field from the union itself, so a variant that leaves the field out is the one
        sign that it is marked: a model is never a variant of the union without holding it.
        """
        json_schema = super().tagged_union_schema(schema)
        discriminator = json_schema.get("discriminator")
        if discriminator is None:
            return json_schema
        for variant in json_schema["oneOf"]:
            properties = self.resolve_ref_schema(variant).get("properties")
            if properties is not None and discriminator["propertyName"] not in properties:
                del json_schema["discriminator"]
                break
        return json_schema
