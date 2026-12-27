"""The description of a field holding another structure or an enum, kept in the schema a structured call sends to Gemini.

pydantic writes such a field as a `$ref` with the field's description beside it. A Gemini request states its schema in a
type with no `$ref`, so the Google SDK, in the JSON mode, and instructor, in the tools mode, put the definition in its
place and drop what stood beside it. The schema then states the description nowhere, with no error, and a prompt that
does not state it either lets the model give the field the wrong value. An optional field, written as a choice between
the `$ref` and null, lost one of two descriptions when its class has a docstring: its own in the JSON mode, the class's
in the tools mode.

Each described `$ref` is therefore pointed at a copy of its definition, whose description is the field's followed by the
definition's own. The copy goes through both conversions, and nothing else in the request changes. Definitions are
copied, rather than written in place of each `$ref`, so that this walk ends on a class that refers to itself. Such a class
still generates nothing: instructor, which replaces every `$ref` by what it names, fails on it before any request.

A class holding a mapping is sent as a standard JSON Schema instead, where `google_json_schema` keeps these descriptions.
"""

import copy
from typing import Any, NamedTuple, cast

from pipelex.cogt.llm.provider_schema_keywords import direct_subschemas
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

_DEFINITION_PREFIX = "#/$defs/"


class _DescribedCopy(NamedTuple):
    # The definitions met from the `$ref` on, each but the last a `$ref` itself, or a choice between a `$ref` and null
    definition_names: list[str]
    # Whether one of them is such a choice
    is_nullable: bool
    description: str


def merge_reference_descriptions(*, json_schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of a JSON schema where the description beside each `$ref` is also in the definition the `$ref` points to.

    A `$ref` that leads to no definition, such as a URL, stays as it is, its description beside it. Only schema nodes are
    read, so a property named `description`, or a `default` holding the word, is left as it is.
    """
    merged_schema = copy.deepcopy(json_schema)
    definitions: dict[str, Any] = merged_schema.get("$defs", {})
    copies: dict[str, _DescribedCopy] = {}
    # The definitions are read from the schema given, since those of the copy are being rewritten
    _describe_references(schema_node=merged_schema, definitions=json_schema.get("$defs", {}), copies=copies)
    # Made once every definition is rewritten, so that a copy holds the rewritten fields of its original
    described = {
        copy_name: _merged_definition(described_copy=described_copy, definitions=definitions) for copy_name, described_copy in copies.items()
    }
    definitions.update(described)
    return merged_schema


def _describe_references(*, schema_node: dict[str, Any], definitions: dict[str, Any], copies: dict[str, _DescribedCopy]) -> None:
    if description := schema_node.get("description"):
        reference_node = _reference_node(schema_node=schema_node)
        described_copy: _DescribedCopy | None = None
        if reference_node is not None:
            described_copy = _described_copy(description=description, reference_node=reference_node, definitions=definitions)
        if reference_node is not None and described_copy is not None:
            copy_name = f"described_{len(definitions) + len(copies)}"
            while copy_name in definitions:
                copy_name = f"{copy_name}_copy"
            copies[copy_name] = described_copy
            reference_node["$ref"] = f"{_DEFINITION_PREFIX}{copy_name}"
            # An optional field can state a second description, beside the `$ref` itself. It is taken out of there, so that
            # the walk does not come back to a `$ref` already pointed at its copy
            reference_node.pop("description", None)
            # Read here by instructor for an optional field, and in the definition by the SDK
            schema_node["description"] = described_copy.description
    for subschema in direct_subschemas(schema_node=schema_node):
        _describe_references(schema_node=subschema, definitions=definitions, copies=copies)


def _reference_node(*, schema_node: dict[str, Any]) -> dict[str, Any] | None:
    """The node holding the `$ref` a field's description applies to: the field's own, or the one choice of an optional field."""
    if "$ref" in schema_node:
        return schema_node
    match schema_node.get("anyOf"):
        case [{"$ref": _} as reference_node, {"type": "null"}] | [{"type": "null"}, {"$ref": _} as reference_node]:
            return cast("dict[str, Any]", reference_node)
        case _:
            return None


def _described_copy(*, description: str, reference_node: dict[str, Any], definitions: dict[str, Any]) -> _DescribedCopy | None:
    """The definitions a `$ref` leads to, and the field's descriptions followed by those of the definitions, each written once.

    A definition may be a `$ref` itself, as pydantic writes a root model of another class, or a choice between a `$ref`
    and null, as it writes one of an optional class. None when a `$ref` met on the way leads to no definition, as one a
    class states by hand can, or back to a definition already met: such a field is sent, or refused, as it is written.
    """
    # A dict, for its keys: each description once, in order
    descriptions: dict[str, None] = {description: None}
    definition_names: list[str] = []
    is_nullable = False
    next_node: dict[str, Any] | None = reference_node
    while next_node is not None:
        if inner_description := next_node.get("description"):
            descriptions[inner_description] = None
        reference = next_node["$ref"]
        definition_name = reference.removeprefix(_DEFINITION_PREFIX)
        if definition_name == reference or definition_name not in definitions or definition_name in definition_names:
            return None
        definition_names.append(definition_name)
        definition = definitions[definition_name]
        if own_description := definition.get("description"):
            descriptions[own_description] = None
        next_node = _reference_node(schema_node=definition)
        is_nullable = is_nullable or (next_node is not None and next_node is not definition)
    return _DescribedCopy(definition_names=definition_names, is_nullable=is_nullable, description="\n".join(descriptions))


def _merged_definition(*, described_copy: _DescribedCopy, definitions: dict[str, Any]) -> dict[str, Any]:
    """The definition a copy states: the keywords of those met on the way, the last one's winning, as the SDK resolves them."""
    merged_definition: dict[str, Any] = {}
    for definition_name in described_copy.definition_names:
        definition = copy.deepcopy(definitions[definition_name])
        reference_node = _reference_node(schema_node=definition)
        if reference_node is not None and reference_node is not definition:
            del definition["anyOf"]
            definition.update(reference_node)
        merged_definition.update(definition)
    # Only the definitions met on the way state one: the last holds the schema itself
    merged_definition.pop("$ref", None)
    merged_definition["description"] = described_copy.description
    if described_copy.is_nullable:
        # Stated on both levels, as for an optional field
        return {"anyOf": [merged_definition, {"type": "null"}], "description": described_copy.description}
    return merged_definition


def described_fields_class(*, schema: type[BaseModelTypeVar]) -> type[BaseModelTypeVar]:
    """The class to hand instructor: `schema` itself, or a subclass whose schema keeps the description of every field.

    A class with no described field holding another structure or an enum is returned as it is. Otherwise the subclass
    changes only the schema it writes, so the answer is validated as an instance of the caller's class. It must go
    through `restore_schema_class_name` before it leaves the worker.
    """
    json_schema = schema.model_json_schema()
    if merge_reference_descriptions(json_schema=json_schema) == json_schema:
        return schema

    def model_json_schema(  # kw-only: ignore (pydantic's own classmethod, called positionally by its callers)
        cls: type[BaseModelTypeVar],
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        parent_schema_writer: Any = super(described_class, cls)
        return merge_reference_descriptions(json_schema=cast("dict[str, Any]", parent_schema_writer.model_json_schema(*args, **kwargs)))

    namespace: dict[str, Any] = {
        "__module__": schema.__module__,
        "__qualname__": schema.__qualname__,
        "__doc__": schema.__doc__,
        "model_json_schema": classmethod(model_json_schema),
    }
    # Built through the class's own metaclass, as any subclass of it is
    model_metaclass: Any = cast("Any", type(schema))
    described_class = cast("type[BaseModelTypeVar]", model_metaclass(schema.__name__, (schema,), namespace))
    return described_class
