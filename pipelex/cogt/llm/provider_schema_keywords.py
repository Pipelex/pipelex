"""The keywords of a JSON schema that a provider refuses, and how a structured call sends the schema without them.

A provider that refuses or ignores a keyword needs it rewritten in the schema it is sent, wherever a schema node states
it, and nowhere else: a property may be named as a keyword is, and a `default`, an `enum` or an `examples` may hold the
word as data. A walk that follows `direct_subschemas` from the root reads schema nodes only.

A provider that constrains what the model writes with a schema, as OpenAI's strict structured outputs and the JSON-schema
response formats of Mistral and Anthropic do, reads only part of what a `pattern` or a `format` may state, and
refuses the whole request for the rest, sometimes with an HTTP 500 that reads as an outage. Two keywords are concerned:

- a `pattern`, and the pattern of a mapping's keys. A pattern is sent only when it is written wholly in the syntax
  measured to be read alike by those providers and by Python (`is_portable_pattern`), the same rule for every provider.
  The two mistakes do not cost the same: a pattern left out for nothing costs a hint in place of a constraint, while a
  pattern sent wrongly fails the call, or has the model write a wrong value that the structure may accept. So the rule
  lists what is accepted, since a list of what is refused would never be complete.
- a `format`, for which each provider has its own list, or takes every one.

`accepted_schema_class` gives the class to hand instructor: it writes its schema without what is refused, naming each in
its node's description so the model still reads it, while every validator stays the caller's. So a value breaking a
pattern or a format left out is asked again, or refused, as any other validation failure is.
"""

import copy
import re
from typing import Any, cast

from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

# The keywords whose value is a map of names to subschemas, so a name there is never a keyword, a property named `format` included.
SUBSCHEMA_MAP_KEYWORDS: frozenset[str] = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
# The keywords whose value is one subschema.
SUBSCHEMA_KEYWORDS: frozenset[str] = frozenset(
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
SUBSCHEMA_LIST_KEYWORDS: frozenset[str] = frozenset({"anyOf", "allOf", "oneOf", "prefixItems"})

# An escape: a class such as `\d`, a control character, a character by its code, or a punctuation character. The code of a
# surrogate is refused, and so are `\<` and `\>`, which the providers read as the edges of a word.
_PORTABLE_ESCAPE = r"\\(?:[dDwWsSnrtfv]|x[0-9A-Fa-f]{2}|u(?![dD][89a-fA-F])[0-9A-Fa-f]{4}|[!-/:;=?@\[-`{-~])"
# A character class, neither opening on `]` nor holding a bare `[`. One holding `&&`, `--` or `~~` is left out because the
# providers' regex engine reads these as operations between sets of characters, where Python reads the characters
# themselves: `[\w&&\d]` takes the digits alone there, and the model then writes a wrong value with no error. A `^` that
# opens the class is read as its negation only, never as one of its characters: read either way, it would let `[^]` pass
# for a whole class, and make the time a refused pattern takes double with each negated class.
_PORTABLE_CLASS = rf"\[(?:\^(?!\])|(?!\^))(?:(?!&&|--|~~)[^\\\[\]]|{_PORTABLE_ESCAPE})+\]"
# What a quantifier may follow: a literal character or `.`, an escape, a class, or the end of a group.
_PORTABLE_ATOM = rf"(?:[^\\\[\](){{}}*+?^$|]|{_PORTABLE_ESCAPE}|{_PORTABLE_CLASS}|\))"
# One quantifier, greedy or lazy, and no other after it, which would make it possessive.
_PORTABLE_QUANTIFIER = r"(?:[*+?]|\{[0-9]+(?:,[0-9]*)?\})\??(?![*+?{])"
# What a quantifier may not follow: an anchor, an alternation, or the opening of a group, capturing or `(?:`.
_PORTABLE_MARK = r"(?:[\^$|]|\((?:\?:|(?!\?)))"
# Each repetition starts on a character no other alternative starts on, and each alternative reads a text in one way only, so
# a match takes a time that follows the pattern's length.
_PORTABLE_PATTERN = re.compile(rf"(?:{_PORTABLE_ATOM}(?:{_PORTABLE_QUANTIFIER})?|{_PORTABLE_MARK})*")


def direct_subschemas(*, schema_node: dict[str, Any]) -> list[dict[str, Any]]:
    """The subschemas one schema node holds itself, not theirs, the same objects as in the node.

    A subschema written as a boolean, such as `additionalProperties: true`, states no keyword and is left out.
    """
    subschemas: list[Any] = []
    for keyword, value in schema_node.items():
        if keyword in SUBSCHEMA_MAP_KEYWORDS and isinstance(value, dict):
            subschemas.extend(cast("dict[str, Any]", value).values())
        elif keyword in SUBSCHEMA_KEYWORDS:
            subschemas.append(value)
        elif keyword in SUBSCHEMA_LIST_KEYWORDS and isinstance(value, list):
            subschemas.extend(cast("list[Any]", value))
    return [cast("dict[str, Any]", subschema) for subschema in subschemas if isinstance(subschema, dict)]


def is_portable_pattern(*, pattern: str) -> bool:
    r"""Whether a regular expression is written wholly in the syntax the providers accept and read as Python does.

    Lookarounds, `\b`, backreferences, named groups, inline flags, `\A`, `\Z`, possessive quantifiers and POSIX classes
    are outside it, though a provider may accept some of them.
    """
    return _PORTABLE_PATTERN.fullmatch(pattern) is not None


def drop_refused_keywords(*, json_schema: dict[str, Any], accepted_formats: frozenset[str] | None) -> dict[str, Any]:
    """Leave out, in place, every `format` and every pattern a provider refuses, and name it in its node's description.

    Only schema nodes are read: the values of data keywords such as `default`, `examples`, `enum` and `const` are left as
    they are, and so is a property named `format` or `pattern`.

    Args:
        json_schema: A JSON schema, changed in place.
        accepted_formats: The formats the provider accepts, or None when it accepts every one.

    Returns:
        The same schema, for chaining.
    """
    hints: list[str] = []
    stated_format = json_schema.get("format")
    if accepted_formats is not None and isinstance(stated_format, str) and stated_format not in accepted_formats:
        hints.append(f"format: {json_schema.pop('format')}")
    stated_pattern = json_schema.get("pattern")
    if isinstance(stated_pattern, str) and not is_portable_pattern(pattern=stated_pattern):
        hints.append(f"pattern: {json_schema.pop('pattern')}")
    hints.extend(f"key pattern: {key_pattern}" for key_pattern in _drop_refused_key_patterns(schema_node=json_schema))
    if hints:
        hint = ", ".join(hints)
        description = json_schema.get("description")
        json_schema["description"] = f"{description} ({hint})" if isinstance(description, str) and description else hint
    for subschema in direct_subschemas(schema_node=json_schema):
        drop_refused_keywords(json_schema=subschema, accepted_formats=accepted_formats)
    return json_schema


def _drop_refused_key_patterns(*, schema_node: dict[str, Any]) -> list[str]:
    """Take the refused patterns of a mapping's keys out of its node, which then takes any key, and return them.

    The mapping states what its other keys hold, because Mistral's SDK closes an object that does not, and one left with
    no key pattern could then only come back empty. It is the schema of the values when the refused pattern was all the
    node stated, as pydantic writes a mapping. Otherwise several schemas could apply to a key, so any value is taken.
    """
    stated_patterns = schema_node.get("patternProperties")
    if not isinstance(stated_patterns, dict):
        return []
    value_schemas = cast("dict[str, Any]", stated_patterns)
    refused_patterns = [key_pattern for key_pattern in value_schemas if not is_portable_pattern(pattern=key_pattern)]
    if not refused_patterns:
        return []
    is_plain_mapping = len(value_schemas) == 1 and "additionalProperties" not in schema_node
    schema_node["additionalProperties"] = value_schemas[refused_patterns[0]] if is_plain_mapping else True
    kept_schemas = {key_pattern: value_schema for key_pattern, value_schema in value_schemas.items() if key_pattern not in refused_patterns}
    if kept_schemas:
        schema_node["patternProperties"] = kept_schemas
    else:
        del schema_node["patternProperties"]
    return refused_patterns


def has_refused_keyword(*, json_schema: dict[str, Any], accepted_formats: frozenset[str] | None) -> bool:
    """Whether `drop_refused_keywords` would change a JSON schema, which is left as it is."""
    return drop_refused_keywords(json_schema=copy.deepcopy(json_schema), accepted_formats=accepted_formats) != json_schema


def accepted_schema_class(*, schema: type[BaseModelTypeVar], accepted_formats: frozenset[str] | None) -> type[BaseModelTypeVar]:
    """The class to hand instructor for a provider that refuses part of a schema: `schema` itself, or a subclass writing no refused keyword.

    A class whose schema states only formats and patterns the provider accepts is returned as it is. Otherwise the subclass keeps the
    class's name, title, docstring, fields and validators, and changes only the schema it writes, so what instructor validates
    the answer with is the caller's class, and the object it returns is an instance of it. The schema is written when
    this is called, under whatever scope the caller opened (`generation_schema`), as instructor writes it next.
    The answer must go through `restore_schema_class_name` before it leaves the worker.

    Args:
        schema: The class the caller asks for.
        accepted_formats: The formats the provider accepts, or None when it accepts every one.
    """
    if not has_refused_keyword(json_schema=schema.model_json_schema(), accepted_formats=accepted_formats):
        return schema

    def model_json_schema(  # kw-only: ignore (pydantic's own classmethod, called positionally by its callers)
        cls: type[BaseModelTypeVar],
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # The schema the class itself writes, through its own `model_json_schema`, bound to the subclass being written.
        parent_schema_writer: Any = super(accepted_class, cls)
        json_schema = cast("dict[str, Any]", parent_schema_writer.model_json_schema(*args, **kwargs))
        return drop_refused_keywords(json_schema=json_schema, accepted_formats=accepted_formats)

    namespace: dict[str, Any] = {
        "__module__": schema.__module__,
        "__qualname__": schema.__qualname__,
        "__doc__": schema.__doc__,
        "model_json_schema": classmethod(model_json_schema),
    }
    # Built through the class's own metaclass, so the subclass is named, and titled, as the class is from its creation.
    model_metaclass: Any = cast("Any", type(schema))
    accepted_class = cast("type[BaseModelTypeVar]", model_metaclass(schema.__name__, (schema,), namespace))
    return accepted_class
