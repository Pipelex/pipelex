"""The JSON Schema keywords that hold subschemas, for walking a schema a structured call sends to a provider.

A provider that refuses or ignores a keyword needs it rewritten in the schema it is sent, wherever a schema node states
it, and nowhere else: a property may be named as a keyword is, and a `default`, an `enum` or an `examples` may hold the
word as data. A walk that follows `direct_subschemas` from the root reads schema nodes only.
"""

from typing import Any, cast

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
