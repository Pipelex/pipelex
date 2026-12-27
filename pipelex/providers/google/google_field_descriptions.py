"""The description of a field holding another structure or an enum, kept in the schema a structured call sends to Gemini.

pydantic writes such a field as a `$ref` with the field's description beside it. A Gemini request states its schema in a
type with no `$ref`, so the Google SDK, in the JSON mode, and instructor, in the tools mode, put the definition in its
place and drop what stood beside it. The schema then states the description nowhere, with no error, and a prompt that
does not state it either lets the model give the field the wrong value. An optional field, written as a choice between
the `$ref` and null, lost one of two descriptions when its class has a docstring: its own in the JSON mode, the class's
in the tools mode.

Each described `$ref` is therefore pointed at a copy of its definition, whose description is the field's followed by the
definition's own. A definition can lead to another, as pydantic writes a root model of a class: each one met is copied,
and every copy states all the descriptions. A copy is written as its original in every other way, so that both
conversions read it as they read the original, and nothing else in the request changes.

Definitions are copied, rather than written in place of each `$ref`, so that this walk ends on a class that refers to
itself. Such a class still generates nothing: instructor, which replaces every `$ref` by what it names, fails on it
before any request.

A class holding a mapping is sent as a standard JSON Schema instead, where `google_json_schema` keeps these descriptions.
"""

import copy
from typing import Any, NamedTuple, cast

from pipelex.cogt.llm.provider_schema_keywords import direct_subschemas
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

_DEFINITION_PREFIX = "#/$defs/"


class _DescribedCopy(NamedTuple):
    definition_name: str
    description: str
    # The copy to point the definition's own `$ref` at, when it leads to another definition
    next_copy_name: str | None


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
    described: dict[str, Any] = {}
    for copy_name, (definition_name, description, next_copy_name) in copies.items():
        described[copy_name] = copy.deepcopy(definitions[definition_name])
        _describe(schema_node=described[copy_name], description=description, copy_name=next_copy_name)
    definitions.update(described)
    return merged_schema


def _describe_references(*, schema_node: dict[str, Any], definitions: dict[str, Any], copies: dict[str, _DescribedCopy]) -> None:
    if schema_node.get("description"):
        definition_names, description = _followed_definitions(schema_node=schema_node, definitions=definitions)
        copy_name: str | None = None
        # From the last definition met, so that each copy knows the name of the one it leads to
        for definition_name in reversed(definition_names):
            next_copy_name = copy_name
            copy_name = f"described_{len(definitions) + len(copies)}"
            while copy_name in definitions:
                copy_name = f"{copy_name}_copy"
            copies[copy_name] = _DescribedCopy(definition_name=definition_name, description=description, next_copy_name=next_copy_name)
        if copy_name is not None:
            _describe(schema_node=schema_node, description=description, copy_name=copy_name)
    for subschema in direct_subschemas(schema_node=schema_node):
        _describe_references(schema_node=subschema, definitions=definitions, copies=copies)


def _non_null_node(*, schema_node: dict[str, Any]) -> dict[str, Any]:
    """The choice that is not null of an optional node, or the node itself."""
    match schema_node.get("anyOf"):
        case [{"type": "null"}, {} as choice] | [{} as choice, {"type": "null"}]:
            return cast("dict[str, Any]", choice)
        case _:
            return schema_node


def _followed_definitions(*, schema_node: dict[str, Any], definitions: dict[str, Any]) -> tuple[list[str], str]:
    """The definitions a node leads to, one after the other, and the descriptions met from the node on, each written once.

    No definition when a `$ref` met on the way leads to none, as one a class states by hand can, or back to a definition
    already met: such a field is sent, or refused, as it is written.
    """
    definition_names: list[str] = []
    # A dict, for its keys: each description once, in order
    descriptions: dict[str, None] = {}
    while True:
        non_null_node = _non_null_node(schema_node=schema_node)
        for node in (schema_node, non_null_node):
            if description := node.get("description"):
                descriptions[description] = None
        reference = non_null_node.get("$ref")
        if reference is None:
            return definition_names, "\n".join(descriptions)
        definition_name = reference.removeprefix(_DEFINITION_PREFIX)
        if definition_name == reference or definition_name not in definitions or definition_name in definition_names:
            return [], ""
        definition_names.append(definition_name)
        schema_node = definitions[definition_name]


def _describe(*, schema_node: dict[str, Any], description: str, copy_name: str | None) -> None:
    """Write a description on a node, and point its `$ref`, when it leads to a definition, at a copy stating the same one."""
    non_null_node = _non_null_node(schema_node=schema_node)
    # The description given holds this one, which the SDK would send in its place. Without it, the walk does not come back
    # to a `$ref` already pointed at a copy either
    non_null_node.pop("description", None)
    if copy_name is not None:
        non_null_node["$ref"] = f"{_DEFINITION_PREFIX}{copy_name}"
    schema_node["description"] = description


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
