"""The schema a structured call sends to OpenAI's strict structured outputs, which accept only part of JSON Schema.

A schema sent as strict and holding a keyword OpenAI does not take is refused with the whole request, an HTTP 400
`invalid_json_schema`. A function tool sent to the Responses API with no `strict` of its own is not refused: OpenAI makes
it strict when it takes the whole schema, and otherwise generates the answer without that constraint, saying so only in
the response. Two keywords a pipelex class can write are concerned:

- a `format` outside a fixed list (`OPENAI_STRICT_STRING_FORMATS`, from the "Supported schemas" section of OpenAI's
  structured outputs guide), such as the standard's `uri`;
- a `pattern` holding a lookahead or a lookbehind, `regex lookaround is not supported`. Up to 2.13 pydantic writes one
  for the text form of every `Decimal`, and the author of a method may state one.

The Responses worker sends such a tool, through instructor's `RESPONSES_TOOLS` mode. The class handed to instructor there
writes its schema without what OpenAI refuses, so that the tool stays strict, naming each in its node's description so the
model still reads it, while every validator stays the caller's: a text field stating `uri` keeps asserting it on the value
the model writes, a `Decimal` its digits and its bounds, and a value breaking one is re-asked or refused as any other
validation failure. That mode also writes the schema into `text.format`, which the worker sends as not strict, since a
strict one takes no mapping field, such as a `dict[str, str]` (`make_responses_instructor`).

The Chat Completions worker sends the schema as the response format for a model whose structure method names
instructor's `JSON_SCHEMA` mode. It asks for one that is not strict, for the same reason. OpenAI then takes a
lookaround, but Claude, behind a gateway, refuses it all the same, so the class sent in that mode leaves out the same
keywords.

The other structured-output providers pipelex drives keep every format and every pattern in the modes their models are
configured with: Gemini's schema allows any format value and any pattern, and the tool and JSON modes of the others send
no strict schema. A JSON-schema response format is another matter: Anthropic's and Mistral's accept `uri` and refuse a
lookaround as OpenAI's strict one does. No model pipelex ships asks the Mistral or the Anthropic worker for that format.
"""

import re
from typing import Any, cast

from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

# The string formats OpenAI's strict structured outputs accept, as their guide lists them.
OPENAI_STRICT_STRING_FORMATS: frozenset[str] = frozenset({"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"})

# A lookahead or a lookbehind, found by reading over the escaped characters and the character classes, where `(?=` is text.
_LOOKAROUND_SCANNER = re.compile(r"\\.|\[\^?\]?(?:\\.|[^\]\\])*\]|(?P<lookaround>\(\?<?[=!])", re.DOTALL)
# What opens a lookahead or a lookbehind, wherever it is written.
_LOOKAROUND_OPENING = re.compile(r"\(\?<?[=!]")
# A comment, or an inline `x` flag, under which `#` opens one: a comment may hold a `[` that closes no class.
_COMMENT_SYNTAX = re.compile(r"\(\?(?:#|[a-zA-Z-]*x)")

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


def has_lookaround(*, pattern: str) -> bool:
    """Whether a regular expression holds a lookahead or a lookbehind, positive or negative.

    In a pattern that can hold a comment, the same characters written as text count as one too: such a pattern is left
    out of the schema for nothing, while the value is still validated.
    """
    if _COMMENT_SYNTAX.search(pattern):
        return bool(_LOOKAROUND_OPENING.search(pattern))
    return any(match.group("lookaround") for match in _LOOKAROUND_SCANNER.finditer(pattern))


def drop_refused_keywords(*, json_schema: dict[str, Any]) -> dict[str, Any]:
    """Leave out, in place, every `format` and `pattern` a strict OpenAI schema refuses, and name it in its node's description.

    Only schema nodes are read: the values of data keywords such as `default`, `examples`, `enum` and `const` are left as
    they are, and so is a property named `format` or `pattern`.

    Args:
        json_schema: A JSON schema, changed in place.

    Returns:
        The same schema, for chaining.
    """
    _drop_in_node(node=json_schema)
    return json_schema


def has_refused_keyword(*, json_schema: dict[str, Any]) -> bool:
    """Whether a schema node states a `format` or a `pattern` a strict OpenAI schema refuses."""
    return _drop_in_node(node=json_schema, is_dry=True)


def _refused_keywords(*, schema_node: dict[str, Any]) -> list[str]:
    """The keywords of one schema node whose value a strict OpenAI schema refuses."""
    refused_keywords: list[str] = []
    stated_format = schema_node.get("format")
    if isinstance(stated_format, str) and stated_format not in OPENAI_STRICT_STRING_FORMATS:
        refused_keywords.append("format")
    stated_pattern = schema_node.get("pattern")
    if isinstance(stated_pattern, str) and has_lookaround(pattern=stated_pattern):
        refused_keywords.append("pattern")
    return refused_keywords


def _drop_in_node(*, node: Any, is_dry: bool = False) -> bool:
    if not isinstance(node, dict):
        return False
    schema_node = cast("dict[str, Any]", node)
    refused_keywords = _refused_keywords(schema_node=schema_node)
    is_found = bool(refused_keywords)
    if refused_keywords and not is_dry:
        hint = ", ".join(f"{keyword}: {schema_node.pop(keyword)}" for keyword in refused_keywords)
        description = schema_node.get("description")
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
            is_found = _drop_in_node(node=subschema, is_dry=is_dry) or is_found
    return is_found


def openai_strict_schema_class(*, schema: type[BaseModelTypeVar]) -> type[BaseModelTypeVar]:
    """The class to hand instructor for a strict OpenAI schema: `schema` itself, or a subclass writing no refused keyword.

    A class whose schema states only formats and patterns OpenAI accepts is returned as it is. Otherwise the subclass keeps the class's
    name, title, docstring, fields and validators, and changes only the schema it writes, so what instructor validates
    the answer with is the caller's class, and the object it returns is an instance of it. The schema is written when
    this is called, under whatever scope the caller opened (`generation_schema`), as instructor writes it next.
    """
    if not has_refused_keyword(json_schema=schema.model_json_schema()):
        return schema

    def model_json_schema(  # kw-only: ignore (pydantic's own classmethod, called positionally by its callers)
        cls: type[BaseModelTypeVar],
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # The schema the class itself writes, through its own `model_json_schema`, bound to the subclass being written.
        parent_schema_writer: Any = super(strict_class, cls)
        json_schema = cast("dict[str, Any]", parent_schema_writer.model_json_schema(*args, **kwargs))
        return drop_refused_keywords(json_schema=json_schema)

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
