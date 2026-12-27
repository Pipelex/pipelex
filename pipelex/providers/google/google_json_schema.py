"""The schema a structured call sends to Gemini for a class the usual field cannot state, and the place in the request it goes to.

A Gemini request can state a schema in two fields. instructor fills the older one, `response_schema`, or a function
declaration's `parameters` in the tools mode, which holds Google's own schema type. On the Gemini Developer API that
type takes no mapping, such as a `dict[str, str]`. In the JSON mode the SDK refuses one that is required and the API one
that is optional. In the tools mode instructor drops what describes the mapping, and the model answers with an empty
one, with no error.

Two other shapes do not reach a request at all in that field, because instructor's own conversion of the schema fails on
them in both modes: a class that refers to itself, since every `$ref` is replaced by what it names, and a choice that is
not a text, such as a `Literal` of integers or an `IntEnum`.

The newer field, `response_json_schema`, or `parameters_json_schema` for a function declaration, takes a standard JSON
Schema, and Gemini fills all three shapes stated there. It ignores part of what pydantic writes, with no error, so each
such part is rewritten:

- `const` is sent as an `enum` of one value;
- `patternProperties` is sent as `additionalProperties`. The answer is still validated by the caller's class, so the
  pattern of a mapping's keys is checked all the same;
- `propertyNames` listing the only keys a mapping takes, as pydantic writes a `dict` keyed by an enum or by a `Literal`,
  is sent as one optional property per key, and no other, the schema of the values being stated once in `$defs`;
- what stands beside a `$ref`, such as the description of a field holding another class, is sent beside an `anyOf` whose
  one choice is that `$ref`.

It refuses, with an HTTP 400, a class that refers to itself through required values alone, such as a linked list whose
`next` takes null but has no default. One property of each such loop is sent as optional, its description saying that it is
required.

Only a class with one of these shapes is sent in the newer field. instructor is then given a class whose own schema is a
placeholder, so that it has nothing to convert, and the hook of `JsonSchemaPlacement` puts the schema in the request. The
request of any other class is the one instructor builds, with the descriptions `google_field_descriptions` keeps in it.
"""

import copy
from typing import Any, cast

from pipelex.cogt.llm.provider_schema_keywords import direct_subschemas
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

_DEFINITION_PREFIX = "#/$defs/"
_RELAXED_HINT = "required, never left out"


def holds_mapping(*, json_schema: dict[str, Any]) -> bool:
    """Whether a schema node takes properties it does not name: a mapping, or a class that allows extra fields."""
    if "patternProperties" in json_schema or json_schema.get("additionalProperties", False) is not False:
        return True
    return any(holds_mapping(json_schema=subschema) for subschema in direct_subschemas(schema_node=json_schema))


def holds_non_text_choice(*, json_schema: dict[str, Any]) -> bool:
    """Whether a schema node lists choices that are not all texts, as an `IntEnum` or a `Literal` of integers does, of one value included."""
    choices = [*json_schema.get("enum", []), *([json_schema["const"]] if "const" in json_schema else [])]
    if any(not isinstance(choice, str) for choice in choices):
        return True
    return any(holds_non_text_choice(json_schema=subschema) for subschema in direct_subschemas(schema_node=json_schema))


def refers_to_itself(*, json_schema: dict[str, Any]) -> bool:
    """Whether a definition of the schema leads back to itself, directly or through others."""
    definitions: dict[str, Any] = json_schema.get("$defs", {})
    unresolved = {name: _referenced_definitions(schema_node=definition) for name, definition in definitions.items()}
    # A definition is resolved once all it refers to is, so what is left when none can be is a cycle, or leads to one
    while resolved := [name for name, references in unresolved.items() if not references & unresolved.keys()]:
        for name in resolved:
            del unresolved[name]
    return bool(unresolved)


def _referenced_definitions(*, schema_node: dict[str, Any]) -> set[str]:
    references: set[str] = set()
    if isinstance(reference := schema_node.get("$ref"), str):
        references.add(reference.removeprefix(_DEFINITION_PREFIX))
    for subschema in direct_subschemas(schema_node=schema_node):
        references |= _referenced_definitions(schema_node=subschema)
    return references


def rewrite_ignored_keywords(*, json_schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of a JSON schema where each part Gemini ignores is written in a form it follows.

    Only schema nodes are read, so a property named `const`, or a `default` holding the word, is left as it is.
    """
    rewritten_schema = copy.deepcopy(json_schema)
    definitions = rewritten_schema.setdefault("$defs", {})
    _rewrite_node(schema_node=rewritten_schema, definitions=definitions)
    _relax_refused_loops(definitions=definitions)
    if not definitions:
        del rewritten_schema["$defs"]
    return rewritten_schema


def _rewrite_node(*, schema_node: dict[str, Any], definitions: dict[str, Any]) -> None:
    # A keyword opening with `$`, such as the `$defs` of a root node, is read beside a `$ref`
    if "$ref" in schema_node and "anyOf" not in schema_node and any(not keyword.startswith("$") for keyword in schema_node):
        schema_node["anyOf"] = [{"$ref": schema_node.pop("$ref")}]
    if "const" in schema_node:
        schema_node["enum"] = [schema_node.pop("const")]
    if "patternProperties" in schema_node:
        schema_node["additionalProperties"] = _merged_value_schema(
            pattern_properties=schema_node.pop("patternProperties"),
            additional_properties=schema_node.get("additionalProperties", False),
        )
    listed_keys = _listed_keys(schema_node=schema_node, definitions=definitions)
    if listed_keys and "properties" not in schema_node:
        # `{}` takes any value: a property is described by a schema, never by `True`
        value_schema: dict[str, Any] = {} if schema_node["additionalProperties"] is True else schema_node["additionalProperties"]
        if value_schema.keys() - {"type", "$ref"}:
            # Repeated under each key, the schema of a mapping of mappings would grow with the product of their keys
            value_name = f"mapping_value_{len(definitions)}"
            definitions[value_name] = value_schema
            _rewrite_node(schema_node=value_schema, definitions=definitions)
            value_schema = {"$ref": f"#/$defs/{value_name}"}
        schema_node["properties"] = {key: dict(value_schema) for key in listed_keys}
        schema_node["additionalProperties"] = False
        del schema_node["propertyNames"]
    for subschema in direct_subschemas(schema_node=schema_node):
        _rewrite_node(schema_node=subschema, definitions=definitions)


def _relax_refused_loops(*, definitions: dict[str, Any]) -> None:
    """Make a property optional in each loop Gemini refuses, saying in its description that it is required.

    A loop of required values alone is refused, even through a property that takes null, a choice or a mapping. One that
    goes through an optional property, or through a list that may be empty, is accepted. The caller's class still requires
    the property, so an answer leaving it out is asked again.

    A loop that goes through no property, such as a root model of a mapping of itself, stays, and Gemini refuses it by name.
    """
    for definition_name, definition in definitions.items():
        for property_name in list(definition.get("required", [])):
            property_schema = definition.get("properties", {}).get(property_name, {})
            if definition_name not in _demanded_definitions(schema_node=property_schema, definitions=definitions):
                continue
            definition["required"].remove(property_name)
            if property_schema.keys() == {"$ref"}:
                property_schema["anyOf"] = [{"$ref": property_schema.pop("$ref")}]
            description = property_schema.get("description")
            property_schema["description"] = f"{description} ({_RELAXED_HINT})" if description else _RELAXED_HINT


def _demanded_definitions(*, schema_node: dict[str, Any], definitions: dict[str, Any]) -> set[str]:
    """The definitions a node leads to, at any depth, through nothing but required properties and lists that cannot be empty."""
    demanded: set[str] = set()
    to_read = [schema_node]
    while to_read:
        node = to_read.pop()
        if isinstance(reference := node.get("$ref"), str):
            name = reference.removeprefix(_DEFINITION_PREFIX)
            if name in definitions and name not in demanded:
                demanded.add(name)
                to_read.append(definitions[name])
        left_out = {"$defs", "properties"} if node.get("minItems") else {"$defs", "properties", "items"}
        to_read.extend(direct_subschemas(schema_node={keyword: value for keyword, value in node.items() if keyword not in left_out}))
        properties: dict[str, Any] = node.get("properties", {})
        to_read.extend(properties[name] for name in node.get("required", []) if name in properties)
    return demanded


def _listed_keys(*, schema_node: dict[str, Any], definitions: dict[str, Any]) -> list[str]:
    """The only keys a mapping takes, when its schema lists them, and otherwise none."""
    names_schema = schema_node.get("propertyNames")
    if not isinstance(names_schema, dict) or schema_node.get("additionalProperties", False) is False:
        return []
    names_node = cast("dict[str, Any]", names_schema)
    if isinstance(reference := names_node.get("$ref"), str):
        names_node = definitions.get(reference.removeprefix(_DEFINITION_PREFIX), {})
    listed_names: list[Any] = [names_node["const"]] if "const" in names_node else names_node.get("enum", [])
    # A key is a text in JSON, whatever the type of the enum's values
    return [str(name) for name in listed_names]


def _merged_value_schema(*, pattern_properties: dict[str, Any], additional_properties: Any) -> Any:
    """The schema of a mapping's values whatever their key, from the schemas stated per pattern of the key."""
    value_schemas = list(pattern_properties.values())
    if additional_properties is not False:
        value_schemas.append(additional_properties)
    # An empty schema takes any value, as `True` does, which is how pydantic writes it for a mapping with no key pattern
    if any(value_schema in (True, {}) for value_schema in value_schemas):
        return True
    match value_schemas:
        case []:
            return False
        case [value_schema]:
            return value_schema
        case _:
            return {"anyOf": value_schemas}


def placed_json_schema(*, schema: type[BaseModelTypeVar]) -> dict[str, Any] | None:
    """The JSON schema to send Gemini in the newer field, or None for a class instructor's own request suits.

    The schema is written when this is called, under whatever scope the caller opened (`generation_schema`).
    """
    json_schema = schema.model_json_schema()
    if holds_mapping(json_schema=json_schema) or holds_non_text_choice(json_schema=json_schema) or refers_to_itself(json_schema=json_schema):
        return rewrite_ignored_keywords(json_schema=json_schema)
    return None


def placeholder_schema_class(*, schema: type[BaseModelTypeVar]) -> type[BaseModelTypeVar]:
    """The class to hand instructor when the schema is placed by `JsonSchemaPlacement`: a subclass whose own schema is empty.

    instructor converts the schema of the class it is given even though the placement replaces the result, and that
    conversion is what fails on some classes. The answer is still validated as an instance of the caller's class. The
    subclass must go through `restore_schema_class_name` before it leaves the worker.
    """

    def model_json_schema(  # kw-only: ignore (pydantic's own classmethod, called positionally by its callers)
        cls: type[BaseModelTypeVar],
        *_args: Any,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        return {"title": cls.__name__, "type": "object", "properties": {}}

    namespace: dict[str, Any] = {
        "__module__": schema.__module__,
        "__qualname__": schema.__qualname__,
        "__doc__": schema.__doc__,
        "model_json_schema": classmethod(model_json_schema),
    }
    # Built through the class's own metaclass, as any subclass of it is
    model_metaclass: Any = cast("Any", type(schema))
    return cast("type[BaseModelTypeVar]", model_metaclass(schema.__name__, (schema,), namespace))


class JsonSchemaPlacement:
    """Moves the schema of one structured generation to the request field that takes it, and records that it did.

    `place` is a `completion:kwargs` hook of instructor, called with the arguments of each request before it is sent.
    instructor only warns about what a hook raises, and sends the request as it was, so the worker reads `is_placed`
    once it has an answer: without it, an instructor that stopped calling the hook, or handed it something else, would
    have the model answer a placeholder with no error.

    Args:
        json_schema: The schema to send, from `placed_json_schema`.
    """

    def __init__(self, *, json_schema: dict[str, Any]) -> None:
        self._json_schema = json_schema
        self.is_placed = False

    def place(self, *_args: Any, **kwargs: Any) -> None:
        """Write the schema into the request's configuration, for the JSON mode or the tools mode, in place of the older field."""
        self.is_placed = False
        # A `GenerateContentConfig`, whose tools the SDK types only in part
        config: Any = kwargs["config"]
        if config.tools:
            # instructor declares one tool holding one function, the output class
            [tool] = config.tools
            declarations: list[Any] = tool.function_declarations or []
            [declaration] = declarations
            declaration.parameters = None
            declaration.parameters_json_schema = self._json_schema
        else:
            config.response_schema = None
            config.response_json_schema = self._json_schema
        self.is_placed = True
