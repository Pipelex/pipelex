from __future__ import annotations

import copy
import time
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from pipelex.cogt.llm.provider_schema_keywords import accepted_schema_class, drop_refused_keywords, has_refused_keyword, is_portable_pattern

_ACCEPTED_FORMATS = frozenset({"date", "email"})

# The patterns pydantic 2.13 writes for the text form of a `Decimal`, without limits, then of six digits, two of them decimal.
_DECIMAL_PATTERNS = [r"^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$", r"^(?!^[-+.]*$)[+-]?0*(?:\d{0,4}|(?=[\d.]{1,7}0*$)\d{0,4}\.\d{0,2}0*$)"]

_SENT_PATTERNS = [
    "",
    r"^[A-Z]{2}-\d+$",
    r"[A-Z]+-\d+",
    r"^AB-12$|^CD$",
    r"^(AB-12|)$",
    r"(^AB|^CD)-\d+$",
    r"^(?:AB|CD)-\d+$",
    r"^\w+\s?\d*$",
    r"^\D\S+\W?\S*$",
    r"^[^\n\t\r]+\n\t\r$",
    r"^[^\f\v]+$",
    r"^[^\x00\u00e9]+$",
    r"^\.\-\/\[\]\(\)\{\}\+\*\?\^\$\|\\$",
    r"^\#\&\~\:\@\%\"\'\,\_\=\!\;\`$",
    r"^[\w\d-]+$",
    r"^[\s\S]+$",
    r"^[^é€😀]+$",
    r"^[A*+?{}().|$]+$",
    r"^.*.+.?$",
    r"^[A-Z]*?[a-z]+?\d??$",
    r"^.{2}.{2,}.{0,20}$",
    r"^A{2}?B{2,}?C{0,20}?$",
    r"^(?:[A-Z]\d){1,3}$",
    r"^(?:\d{1,3}\.){3}\d{1,3}$",
    r"^([A-Z]+-?)+\d+$",
    # The characters of a lookahead as text: an optional parenthesis then an equals sign, a class, and an escape in a class
    r"^\(?=\d+$",
    r"^[(?=]\d+$",
    r"^[\](?=]\d+$",
    # One `&`, `-` or `~` in a class, an escaped `-` beside another, and the doubled characters outside a class
    r"^[\w&-]+$",
    r"^[\w&~-]+$",
    r"^[A-Z-]+$",
    r"^[A\-\-Z]+$",
    r"^A--B&&C~~D$",
]

_LEFT_OUT_PATTERNS = [
    *_DECIMAL_PATTERNS,
    # Lookarounds, wherever they stand
    r"^(?=\d)\d+$",
    r"^(?!0)\d+$",
    r"^\d+(?<=5)$",
    r"^\d+(?<!7)$",
    r"[(?=](?=a)",
    r"\\(?=a)",
    "(?x) # [ comment\n (?=[0-9]) [0-9]+",
    # A class Python reads as closing at the second `]`, so the lookahead is text, and other engines as an empty class
    r"^[^](?=x)[x]$",
    r"^[](?=]\d+$",
    r"^[^]]+$",
    r"^[]A-Z]+$",
    # One class for Python, opening on `]`, and two for a reader that takes `[]` or `[^]` as a whole class
    r"^[][a]+$",
    r"^[^][a]+$",
    # Boundaries, anchors and backreferences
    r"^AB\b-\d+$",
    r"^A\BB-\d+$",
    r"\AAB-12$",
    r"^AB-12\Z",
    r"^([A-Z])\1-\d+$",
    r"^(?P<c>[A-Z])(?P=c)-\d+$",
    # Every group opening on `(?` but `(?:`
    r"^(?P<code>[A-Z]+)-\d+$",
    r"(?i)^ab-\d+$",
    r"^(?i:ab)-\d+$",
    r"(?x)^ [A-Z]+ - \d+ $",
    r"(?m)^AB-12$",
    r"(?a)^\w+$",
    r"^(?#a digit)\d$",
    r"^(?>[A-Z]+)-\d+$",
    r"^(A)?(?(1)B|C)-\d+$",
    # Escapes a provider refuses, or that only some engines have
    r"^[^\0]+$",
    r"^[^\101]+$",
    r"^[^\a]+$",
    r"^[^\b]+$",
    r"^[^\U0001F600]+$",
    r"^[^\N{BULLET}]+$",
    r"^[^\ud83d]+$",
    r"^\é12$",
    r"^\p{L}+$",
    # The edges of a word for a provider, the characters `<` and `>` for Python
    r"^\<AB\>$",
    r"^\<AB$",
    r"^AB\>$",
    # Operations between sets of characters for a provider, the characters themselves for Python
    r"^[\w&&\d]+$",
    r"^[A-Z--B]+$",
    r"^[A-Z~~B]+$",
    r"^[^--A]+$",
    # A bare bracket or brace
    r"^[[:digit:]]+$",
    r"^[^[]+$",
    r"^A?{?.*$",
    r"^.{,20}$",
    r"^A}$",
    r"^A]$",
    # Quantifiers that follow another, or nothing to repeat
    r"^[A-Z]++-\d+$",
    r"^A{2}+$",
    r"^A{2}{3}$",
    r"^A???$",
    r"^*AB$",
    r"^(*AB)$",
    r"^(AB|*)$",
]


def _object_schema(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties}


def _drop(json_schema: dict[str, Any], *, accepted_formats: frozenset[str] | None = _ACCEPTED_FORMATS) -> dict[str, Any]:
    """The schema without what is refused, checked to be announced by `has_refused_keyword` exactly when it changes."""
    own_schema = copy.deepcopy(json_schema)
    is_announced = has_refused_keyword(json_schema=json_schema, accepted_formats=accepted_formats)
    assert json_schema == own_schema
    dropped = drop_refused_keywords(json_schema=json_schema, accepted_formats=accepted_formats)
    assert is_announced is (dropped != own_schema)
    assert not has_refused_keyword(json_schema=dropped, accepted_formats=accepted_formats)
    return dropped


class _Parcels(BaseModel):
    """A class refused only through the pattern of a mapping's keys."""

    counts: dict[Annotated[str, StringConstraints(pattern=r"^AB\b-\d+$")], int]


class _Codes(BaseModel):
    code: Annotated[str, Field(pattern=r"^[A-Z]+$")]
    counts: dict[Annotated[str, StringConstraints(pattern=r"^[A-Z]+$")], int]


class TestProviderSchemaKeywords:
    @pytest.mark.parametrize("pattern", _SENT_PATTERNS)
    def test_a_pattern_wholly_in_the_accepted_syntax_is_sent(self, pattern: str) -> None:
        assert is_portable_pattern(pattern=pattern)
        node = {"type": "string", "pattern": pattern}
        assert _drop(_object_schema(code=dict(node))) == _object_schema(code=node)

    @pytest.mark.parametrize("pattern", _LEFT_OUT_PATTERNS)
    def test_a_pattern_in_any_other_syntax_is_left_out_and_named(self, pattern: str) -> None:
        assert not is_portable_pattern(pattern=pattern)
        dropped = _drop(_object_schema(code={"type": "string", "pattern": pattern, "description": "A code"}))
        assert dropped == _object_schema(code={"type": "string", "description": f"A code (pattern: {pattern})"})

    @pytest.mark.parametrize("repeated", ["a", "a*?", r"\d", "[a-z]", "[^a]", "[^,]*,", "[a", "(a", "(?:a+)+", "a{1,2}", "a{1", "[-", "1{1"])
    def test_a_long_pattern_is_read_in_a_time_that_follows_its_length(self, repeated: str) -> None:
        # Ends on what the rule refuses, so the whole pattern is read back. A reading that tries again would take minutes, or never end.
        pattern = repeated * 50_000 + r"\b"
        start = time.perf_counter()
        assert not is_portable_pattern(pattern=pattern)
        assert time.perf_counter() - start < 5

    @pytest.mark.parametrize(
        ("accepted_formats", "expected"),
        [
            pytest.param(_ACCEPTED_FORMATS, {"type": "string", "description": "A page (format: uri)"}, id="listed"),
            pytest.param(None, {"type": "string", "format": "uri", "description": "A page"}, id="every-format"),
        ],
    )
    def test_a_format_is_left_out_only_when_the_provider_does_not_accept_it(
        self, accepted_formats: frozenset[str] | None, expected: dict[str, Any]
    ) -> None:
        json_schema = _object_schema(page={"type": "string", "format": "uri", "description": "A page"}, day={"type": "string", "format": "date"})

        dropped = _drop(json_schema, accepted_formats=accepted_formats)

        assert dropped == _object_schema(page=expected, day={"type": "string", "format": "date"})

    def test_keywords_are_dropped_wherever_a_subschema_sits(self) -> None:
        refused = {"type": "string", "format": "uri", "pattern": "^(?!ftp)"}
        described = {"type": "string", "description": "format: uri, pattern: ^(?!ftp)"}
        json_schema: dict[str, Any] = _object_schema(
            links={"type": "array", "items": dict(refused)},
            maybe_link={"anyOf": [dict(refused), {"type": "null"}], "description": "A link, if any"},
            by_name={"type": "object", "additionalProperties": dict(refused), "propertyNames": {"pattern": r"^\bA", "minLength": 2}},
            contact={"$ref": "#/$defs/Contact"},
        ) | {"$defs": {"Contact": _object_schema(site=dict(refused))}}

        assert _drop(json_schema) == _object_schema(
            links={"type": "array", "items": described},
            maybe_link={"anyOf": [described, {"type": "null"}], "description": "A link, if any"},
            by_name={"type": "object", "additionalProperties": described, "propertyNames": {"description": r"pattern: ^\bA", "minLength": 2}},
            contact={"$ref": "#/$defs/Contact"},
        ) | {"$defs": {"Contact": _object_schema(site=described)}}

    def test_a_property_named_as_a_keyword_and_data_keywords_are_left_alone(self) -> None:
        json_schema = _object_schema(
            format={"type": "string", "default": "uri", "examples": [{"format": "uri"}]},
            pattern={"type": "string", "default": "(?=a)", "enum": ["(?=a)"]},
            patternProperties={"type": "object", "default": {"patternProperties": {"(?=a)": {}}}},
        )

        assert _drop(copy.deepcopy(json_schema)) == json_schema

    @pytest.mark.parametrize("value_schema", [{"type": "integer"}, {}, True])
    def test_a_mapping_with_a_refused_key_pattern_takes_any_key(self, value_schema: Any) -> None:
        json_schema = _object_schema(counts={"type": "object", "title": "Counts", "patternProperties": {r"^AB\b": value_schema}})

        counts = _drop(json_schema)["properties"]["counts"]

        assert counts == {"type": "object", "title": "Counts", "additionalProperties": value_schema, "description": r"key pattern: ^AB\b"}

    def test_the_values_of_a_mapping_with_a_refused_key_pattern_are_read_too(self) -> None:
        json_schema = _object_schema(pages={"description": "Pages", "patternProperties": {r"^AB\b": {"type": "string", "format": "uri"}}})

        assert _drop(json_schema)["properties"]["pages"] == {
            "description": r"Pages (key pattern: ^AB\b)",
            "additionalProperties": {"type": "string", "description": "format: uri"},
        }

    def test_an_accepted_key_pattern_is_kept(self) -> None:
        json_schema = _object_schema(counts={"type": "object", "patternProperties": {"^[A-Z]+$": {"type": "integer"}}})

        assert _drop(copy.deepcopy(json_schema)) == json_schema

    @pytest.mark.parametrize(
        ("node", "expected"),
        [
            pytest.param(
                {"patternProperties": {r"^A\b": {"type": "integer"}, "^B+$": {"type": "string"}}},
                {"patternProperties": {"^B+$": {"type": "string"}}, "additionalProperties": True, "description": r"key pattern: ^A\b"},
                id="one-refused-of-two",
            ),
            pytest.param(
                {"patternProperties": {r"^A\b": {"type": "integer"}, r"^B\b": {"type": "string"}}},
                {"additionalProperties": True, "description": r"key pattern: ^A\b, key pattern: ^B\b"},
                id="both-refused",
            ),
            pytest.param(
                {"patternProperties": {r"^A\b": {"type": "integer"}}, "additionalProperties": False},
                {"additionalProperties": True, "description": r"key pattern: ^A\b"},
                id="its-own-additional-properties",
            ),
        ],
    )
    def test_a_mapping_stating_more_than_one_refused_key_pattern_takes_any_value(self, node: dict[str, Any], expected: dict[str, Any]) -> None:
        assert _drop(_object_schema(counts=node)) == _object_schema(counts=expected)

    def test_a_class_stating_only_accepted_patterns_is_handed_over_as_it_is(self) -> None:
        assert accepted_schema_class(schema=_Codes, accepted_formats=_ACCEPTED_FORMATS) is _Codes

    def test_a_class_refused_only_by_a_key_pattern_writes_an_open_mapping_and_validates_its_keys(self) -> None:
        own_schema = _Parcels.model_json_schema()

        sent_class = accepted_schema_class(schema=_Parcels, accepted_formats=None)

        assert sent_class is not _Parcels
        assert issubclass(sent_class, _Parcels)
        assert (sent_class.__name__, sent_class.__doc__) == (_Parcels.__name__, _Parcels.__doc__)
        counts = sent_class.model_json_schema()["properties"]["counts"]
        assert "patternProperties" not in counts
        assert counts["additionalProperties"] == {"type": "integer"}
        assert sent_class.model_validate({"counts": {"AB-12": 1}}).counts == {"AB-12": 1}
        with pytest.raises(ValidationError, match="String should match pattern"):
            sent_class.model_validate({"counts": {"ABC-12": 1}})
        assert _Parcels.model_json_schema() == own_schema
