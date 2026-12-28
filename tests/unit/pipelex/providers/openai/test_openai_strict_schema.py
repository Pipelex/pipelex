from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, Field, ValidationError

from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.language.contract_facts import ContractFactKey, ValueFormat
from pipelex.providers.openai.openai_strict_schema import OPENAI_STRICT_STRING_FORMATS, openai_strict_schema_class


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


class _Payment(BaseModel):
    amount: Annotated[Decimal, Field(max_digits=6, decimal_places=2, ge=0)]


class TestOpenAIStrictSchema:
    def test_every_format_of_the_standard_but_uri_is_accepted(self) -> None:
        # From OpenAI's structured outputs guide, "Supported schemas": date-time, time, date, duration, email, hostname,
        # ipv4, ipv6 and uuid. The standard's `uri` is not among them.
        accepted = {text_format for text_format in ValueFormat if text_format in OPENAI_STRICT_STRING_FORMATS}
        assert accepted == set(ValueFormat) - {ValueFormat.URI}
        assert {"date", "time", "duration"} <= OPENAI_STRICT_STRING_FORMATS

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
        assert "pattern" not in openai_strict_schema_class(schema=rebuilt_class).model_json_schema()["properties"]["amount"]["anyOf"][1]
