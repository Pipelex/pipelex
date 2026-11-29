"""The schema a structured call sends to OpenAI's strict structured outputs, which accept only some string formats.

OpenAI's strict schemas accept a `format` from a fixed list (`OPENAI_STRICT_STRING_FORMATS`, from the "Supported schemas"
section of OpenAI's structured outputs guide) and refuse the whole request on any other with an HTTP 400
`invalid_json_schema`, such as the standard's `uri`. The Responses worker sends such a strict schema: instructor's
`RESPONSES_TOOLS` mode writes the class's schema into `text.format` with `strict` on. So the class handed to instructor
writes its schema without the formats OpenAI refuses, naming each in its node's description so the model still reads it,
while every validator stays the caller's: a text field stating `uri` keeps asserting it on the value the model writes,
and a value breaking it is re-asked or refused as any other validation failure.

The other structured-output providers pipelex drives keep every format of the standard: Anthropic's structured outputs
list `uri` among the formats they accept, Gemini's schema allows any format value, and the tool modes of the other
providers send no strict schema.
"""

from typing import Any, cast

from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

# The string formats OpenAI's strict structured outputs accept, as their guide lists them.
OPENAI_STRICT_STRING_FORMATS: frozenset[str] = frozenset({"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"})

# The keywords whose value is a map of names to subschemas, so a name there is never a keyword, a property named `format` included.
_SUBSCHEMA_MAP_KEYWORDS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
# The keywords whose value is one subschema.
_SUBSCHEMA_KEYWORDS = frozenset(
    {
        "items",
        "additionalProperties",
        "additionalItems",
        "contains",
        "propertyNames",
        "not",
        "if",
        "then",
        "else",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)
# The keywords whose value is a list of subschemas.
_SUBSCHEMA_LIST_KEYWORDS = frozenset({"anyOf", "allOf", "oneOf", "prefixItems"})


def drop_unsupported_formats(*, json_schema: dict[str, Any], supported_formats: frozenset[str]) -> dict[str, Any]:
    """Leave out, in place, every `format` the provider does not support, and name it in its node's description.

    Only schema nodes are read: the values of data keywords such as `default`, `examples`, `enum` and `const` are left as
    they are, and so is a property named `format`.

    Args:
        json_schema: A JSON schema, changed in place.
        supported_formats: The `format` values the provider accepts.

    Returns:
        The same schema, for chaining.
    """
    _drop_in_node(node=json_schema, supported_formats=supported_formats)
    return json_schema


def has_unsupported_format(*, json_schema: dict[str, Any], supported_formats: frozenset[str]) -> bool:
    """Whether a schema node states a `format` the provider does not support."""
    return _drop_in_node(node=json_schema, supported_formats=supported_formats, is_dry=True)


def _drop_in_node(*, node: Any, supported_formats: frozenset[str], is_dry: bool = False) -> bool:
    if not isinstance(node, dict):
        return False
    schema_node = cast("dict[str, Any]", node)
    is_found = False
    stated_format = schema_node.get("format")
    if isinstance(stated_format, str) and stated_format not in supported_formats:
        is_found = True
        if not is_dry:
            del schema_node["format"]
            description = schema_node.get("description")
            hint = f"format: {stated_format}"
            schema_node["description"] = f"{description} ({hint})" if isinstance(description, str) and description else hint
    for keyword, value in schema_node.items():
        subschemas: list[Any]
        if keyword in _SUBSCHEMA_MAP_KEYWORDS and isinstance(value, dict):
            subschemas = list(cast("dict[str, Any]", value).values())
        elif keyword in _SUBSCHEMA_KEYWORDS:
            subschemas = [value]
        elif keyword in _SUBSCHEMA_LIST_KEYWORDS and isinstance(value, list):
            subschemas = cast("list[Any]", value)
        else:
            continue
        for subschema in subschemas:
            is_found = _drop_in_node(node=subschema, supported_formats=supported_formats, is_dry=is_dry) or is_found
    return is_found


def openai_strict_schema_class(*, schema: type[BaseModelTypeVar]) -> type[BaseModelTypeVar]:
    """The class to hand instructor for a strict OpenAI schema: `schema` itself, or a subclass writing no refused format.

    A class whose schema states only formats OpenAI accepts is returned as it is. Otherwise the subclass keeps the class's
    name, title, docstring, fields and validators, and changes only the schema it writes, so what instructor validates
    the answer with is the caller's class, and the object it returns is an instance of it. The schema is written when
    this is called, under whatever scope the caller opened (`generation_schema`), as instructor writes it next.
    """
    if not has_unsupported_format(json_schema=schema.model_json_schema(), supported_formats=OPENAI_STRICT_STRING_FORMATS):
        return schema

    def model_json_schema(  # kw-only: ignore (pydantic's own classmethod, called positionally by its callers)
        cls: type[BaseModelTypeVar],
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # The schema the class itself writes, through its own `model_json_schema`, bound to the subclass being written.
        parent_schema_writer: Any = super(strict_class, cls)
        json_schema = cast("dict[str, Any]", parent_schema_writer.model_json_schema(*args, **kwargs))
        return drop_unsupported_formats(json_schema=json_schema, supported_formats=OPENAI_STRICT_STRING_FORMATS)

    namespace: dict[str, Any] = {
        "__module__": schema.__module__,
        "__qualname__": schema.__qualname__,
        "__doc__": schema.__doc__,
        "model_json_schema": classmethod(model_json_schema),
    }
    # Built through the class's own metaclass, so the subclass is named, and titled, as the class is from its creation.
    model_metaclass: Any = cast("Any", type(schema))
    strict_class = cast("type[BaseModelTypeVar]", model_metaclass(schema.__name__, (schema,), namespace))
    return strict_class
