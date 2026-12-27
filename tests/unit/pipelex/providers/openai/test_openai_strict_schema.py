from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, Field, ValidationError

from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.language.contract_facts import ContractFactKey, ValueFormat
from pipelex.providers.openai.openai_strict_schema import (
    OPENAI_STRICT_STRING_FORMATS,
    drop_refused_keywords,
    has_lookaround,
    has_refused_keyword,
    openai_strict_schema_class,
)


def _site_contact_schema() -> dict[str, Any]:
    """The output schema of the hosted proving bundle: a `uri` text and an `email` text, as a worker receives it."""
    return {
        "title": "SiteContact",
        "description": "Where to reach an organization",
        "type": "object",
        "properties": {
            "homepage": {"type": "string", "format": "uri", "title": "Homepage", "description": "The organization's home page"},
            "email": {"type": "string", "format": "email", "title": "Email", "description": "An address to write to"},
        },
        "required": ["homepage", "email"],
    }


# Text annotations as the projection builds them for a field stating a format.
_URI_TEXT: Any = constrained_annotation(annotation=str, facts={ContractFactKey.FORMAT: ValueFormat.URI})
_EMAIL_TEXT: Any = constrained_annotation(annotation=str, facts={ContractFactKey.FORMAT: ValueFormat.EMAIL})


class _ProjectedContact(BaseModel):
    """A contact built as the projection builds a structure's text fields stating a format."""

    homepage: _URI_TEXT  # pyright: ignore[reportInvalidTypeForm]
    email: _EMAIL_TEXT  # pyright: ignore[reportInvalidTypeForm]


# The pattern pydantic 2.13 writes for the text form of a `Decimal` of six digits, two of them decimal.
_DECIMAL_PATTERN = r"^(?!^[-+.]*$)[+-]?0*(?:\d{0,4}|(?=[\d.]{1,7}0*$)\d{0,4}\.\d{0,2}0*$)"


class _Payment(BaseModel):
    amount: Annotated[Decimal, Field(max_digits=6, decimal_places=2, ge=0)]


class TestOpenAIStrictSchema:
    def test_every_format_of_the_standard_but_uri_is_accepted(self) -> None:
        # From OpenAI's structured outputs guide, "Supported schemas": date-time, time, date, duration, email, hostname,
        # ipv4, ipv6 and uuid. The standard's `uri` is not among them.
        accepted = {text_format for text_format in ValueFormat if text_format in OPENAI_STRICT_STRING_FORMATS}
        assert accepted == set(ValueFormat) - {ValueFormat.URI}
        assert {"date", "time", "duration"} <= OPENAI_STRICT_STRING_FORMATS

    def test_a_refused_format_is_left_out_and_named_in_the_description(self) -> None:
        json_schema = drop_refused_keywords(json_schema=_site_contact_schema())

        homepage = json_schema["properties"]["homepage"]
        assert "format" not in homepage
        assert homepage["description"] == "The organization's home page (format: uri)"
        assert json_schema["properties"]["email"]["format"] == "email"

    def test_every_accepted_format_is_kept(self) -> None:
        properties = {f"field_{index}": {"type": "string", "format": str(text_format)} for index, text_format in enumerate(ValueFormat)}
        json_schema = drop_refused_keywords(json_schema={"type": "object", "properties": properties})

        kept = {node.get("format") for node in json_schema["properties"].values()}
        assert kept == {str(text_format) for text_format in ValueFormat if text_format != ValueFormat.URI} | {None}

    def test_formats_are_dropped_wherever_a_subschema_sits(self) -> None:
        json_schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "links": {"type": "array", "items": {"type": "string", "format": "uri"}},
                "maybe_link": {"anyOf": [{"type": "string", "format": "uri"}, {"type": "null"}], "description": "A link, if any"},
                "contact": {"$ref": "#/$defs/Contact"},
            },
            "$defs": {"Contact": {"type": "object", "properties": {"site": {"type": "string", "format": "uri"}}}},
        }

        dropped = drop_refused_keywords(json_schema=json_schema)

        assert dropped["properties"]["links"]["items"] == {"type": "string", "description": "format: uri"}
        assert dropped["properties"]["maybe_link"]["anyOf"][0] == {"type": "string", "description": "format: uri"}
        assert dropped["$defs"]["Contact"]["properties"]["site"] == {"type": "string", "description": "format: uri"}

    def test_a_property_named_format_and_data_keywords_are_left_alone(self) -> None:
        json_schema: dict[str, Any] = {
            "type": "object",
            "properties": {"format": {"type": "string", "default": "uri", "examples": [{"format": "uri"}]}},
            "required": ["format"],
        }

        dropped = drop_refused_keywords(json_schema=json_schema)

        assert dropped["properties"]["format"] == {"type": "string", "default": "uri", "examples": [{"format": "uri"}]}

    def test_a_class_stating_only_accepted_formats_is_handed_over_as_it_is(self) -> None:
        class Mailbox(BaseModel):
            email: _EMAIL_TEXT  # pyright: ignore[reportInvalidTypeForm]

        assert openai_strict_schema_class(schema=Mailbox) is Mailbox

    @pytest.mark.parametrize("source", ["rebuilt", "projected"])
    def test_the_schema_leaves_out_uri_and_the_value_is_still_validated(self, source: str) -> None:
        contact_class: type[BaseModel]
        if source == "rebuilt":
            contact_class = SchemaToModelFactory.make_from_json_schema(_site_contact_schema(), class_name="SiteContact")
        else:
            contact_class = _ProjectedContact

        strict_class = openai_strict_schema_class(schema=contact_class)

        assert issubclass(strict_class, contact_class)
        assert strict_class.__name__ == contact_class.__name__
        strict_schema = strict_class.model_json_schema()
        assert strict_schema["title"] == contact_class.model_json_schema()["title"]
        assert "format" not in strict_schema["properties"]["homepage"]
        assert strict_schema["properties"]["email"]["format"] == "email"
        # The caller's class itself still states the format
        assert contact_class.model_json_schema()["properties"]["homepage"]["format"] == "uri"

        valid = strict_class.model_validate({"homepage": "https://example.org", "email": "contact@example.org"})
        assert isinstance(valid, contact_class)
        with pytest.raises(ValidationError, match="is not well-formed as uri"):
            strict_class.model_validate({"homepage": "example dot org", "email": "contact@example.org"})

    @pytest.mark.parametrize(
        ("pattern", "is_found"),
        [
            (r"^(?=\d)\d+$", True),
            (r"^(?!0)\d+$", True),
            (r"^\d+(?<=5)$", True),
            (r"^\d+(?<!7)$", True),
            (r"[(?=](?=a)", True),
            (r"\\(?=a)", True),
            (_DECIMAL_PATTERN, True),
            # A comment holding a bracket that opens no class
            ("(?x) # [ comment\n (?=[0-9]) [0-9]+", True),
            (r"^(?#[)(?=[0-9])[0-9]+$", True),
            (r"^(?#a digit)\d$", False),
            (r"^(?:\d|a)+$", False),
            (r"^(?P<digit>\d)$", False),
            # An optional parenthesis then an equals sign, and a class holding the three characters
            (r"^\(?=\d+$", False),
            (r"^[(?=]\d+$", False),
            (r"^[](?=]\d+$", False),
            (r"^[\](?=]\d+$", False),
        ],
    )
    def test_a_lookaround_is_told_from_the_same_characters_as_text(self, pattern: str, is_found: bool) -> None:
        assert has_lookaround(pattern=pattern) is is_found

    def test_a_refused_pattern_is_left_out_wherever_it_sits_and_an_accepted_one_kept(self) -> None:
        amount: dict[str, Any] = {"anyOf": [{"type": "number"}, {"type": "string", "pattern": _DECIMAL_PATTERN}]}
        json_schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "amounts": {"type": "array", "items": amount},
                "code": {"type": "string", "pattern": "^[A-Z]+$"},
                "site": {"type": "string", "format": "uri", "pattern": "^(?!ftp)", "description": "A site"},
                "pattern": {"type": "string", "default": "(?=a)"},
            },
        }

        properties = drop_refused_keywords(json_schema=json_schema)["properties"]

        assert properties["amounts"]["items"] == {"anyOf": [{"type": "number"}, {"type": "string", "description": f"pattern: {_DECIMAL_PATTERN}"}]}
        assert properties["code"] == {"type": "string", "pattern": "^[A-Z]+$"}
        assert properties["site"] == {"type": "string", "description": "A site (format: uri, pattern: ^(?!ftp))"}
        assert properties["pattern"] == {"type": "string", "default": "(?=a)"}

    def test_a_decimal_keeps_its_type_its_limits_and_its_own_schema(self) -> None:
        own_schema = _Payment.model_json_schema()

        strict_class = openai_strict_schema_class(schema=_Payment)

        number, text = strict_class.model_json_schema()["properties"]["amount"]["anyOf"]
        assert number == {"minimum": 0.0, "type": "number"}
        assert "pattern" not in text
        payment = strict_class.model_validate({"amount": "12.34"})
        assert isinstance(payment, _Payment)
        assert payment.amount == Decimal("12.34")
        for refused in ("twelve", "12345.67", "1.234", -1):
            with pytest.raises(ValidationError):
                strict_class.model_validate({"amount": refused})
        # The schema a worker rebuilds the class from still says it is a `Decimal`
        assert _Payment.model_json_schema() == own_schema
        rebuilt_class = SchemaToModelFactory.make_from_json_schema(own_schema, class_name="_Payment")
        assert rebuilt_class.model_fields["amount"].annotation is Decimal
        assert not has_refused_keyword(json_schema=openai_strict_schema_class(schema=rebuilt_class).model_json_schema())
