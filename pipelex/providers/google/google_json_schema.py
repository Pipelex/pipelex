"""The schema a structured call sends to Gemini for a class holding a mapping, and the place in the request it goes to.

A Gemini request can state a schema in two fields. instructor fills the older one, `response_schema`, or a function
declaration's `parameters` in the tools mode, which holds Google's own schema type. On the Gemini Developer API that
type takes no mapping, such as a `dict[str, str]`. In the JSON mode the SDK refuses one that is required and the API one
that is optional. In the tools mode instructor drops what describes the mapping, and the model answers with an empty
one, with no error.

The newer field, `response_json_schema`, or `parameters_json_schema` for a function declaration, takes a standard JSON
Schema, and every Gemini model pipelex ships fills a mapping stated there. It ignores part of what pydantic writes, with no
error, so each such part is rewritten:

- `const` is sent as an `enum` of one value;
- `patternProperties` is sent as `additionalProperties`. The answer is still validated by the caller's class, so the
  pattern of a mapping's keys is checked all the same;
- `propertyNames` listing the only keys a mapping takes, as pydantic writes a `dict` keyed by an enum or by a `Literal`,
  is sent as one optional property per key, and no other, the schema of the values being stated once in `$defs`;
- what stands beside a `$ref`, such as the description of a field holding another class, is sent beside an `anyOf` whose
  one choice is that `$ref`.

Only a class holding a mapping is sent in the newer field. The request of any other class is the one instructor builds, with the
descriptions `google_field_descriptions` keeps in it.
"""

import copy
from typing import Any, cast

from pydantic import BaseModel

from pipelex.cogt.llm.provider_schema_keywords import direct_subschemas


def holds_mapping(*, json_schema: dict[str, Any]) -> bool:
    """Whether a schema node takes properties it does not name: a mapping, or a class that allows extra fields."""
    if "patternProperties" in json_schema or json_schema.get("additionalProperties", False) is not False:
        return True
    return any(holds_mapping(json_schema=subschema) for subschema in direct_subschemas(schema_node=json_schema))


def rewrite_ignored_keywords(*, json_schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of a JSON schema where each part Gemini ignores is written in a form it follows.

    Only schema nodes are read, so a property named `const`, or a `default` holding the word, is left as it is.
    """
    rewritten_schema = copy.deepcopy(json_schema)
    definitions = rewritten_schema.setdefault("$defs", {})
    _rewrite_node(schema_node=rewritten_schema, definitions=definitions)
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


def _listed_keys(*, schema_node: dict[str, Any], definitions: dict[str, Any]) -> list[str]:
    """The only keys a mapping takes, when its schema lists them, and otherwise none."""
    names_schema = schema_node.get("propertyNames")
    if not isinstance(names_schema, dict) or schema_node.get("additionalProperties", False) is False:
        return []
    names_node = cast("dict[str, Any]", names_schema)
    if isinstance(reference := names_node.get("$ref"), str):
        names_node = definitions.get(reference.removeprefix("#/$defs/"), {})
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


def mapping_json_schema(*, schema: type[BaseModel]) -> dict[str, Any] | None:
    """The JSON schema to send Gemini for a class holding a mapping, or None for a class instructor's own request suits.

    The schema is written when this is called, under whatever scope the caller opened (`generation_schema`).
    """
    json_schema = schema.model_json_schema()
    if not holds_mapping(json_schema=json_schema):
        return None
    return rewrite_ignored_keywords(json_schema=json_schema)


class JsonSchemaPlacement:
    """Moves the schema of one structured generation to the request field that takes a mapping, and records that it did.

    `place` is a `completion:kwargs` hook of instructor, called with the arguments of each request before it is sent.
    instructor only warns about what a hook raises, and sends the request as it was, so the worker reads `is_placed`
    once it has an answer: without it, an instructor that stopped calling the hook, or handed it something else, would
    bring back empty mappings with no error.

    Args:
        json_schema: The schema to send, from `mapping_json_schema`.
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
