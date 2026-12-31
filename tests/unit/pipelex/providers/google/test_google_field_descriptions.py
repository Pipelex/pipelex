"""The schema Gemini is sent for a class with a described field holding another structure or an enum."""

from __future__ import annotations

import copy
from enum import StrEnum
from typing import Any

import pytest
from pydantic import BaseModel, Field, RootModel

from pipelex.providers.google.google_field_descriptions import described_fields_class, merge_reference_descriptions


class _Mood(StrEnum):
    HAPPY = "happy"
    SAD = "sad"


class _Plain(BaseModel):
    title: str


class _Documented(BaseModel):
    """A book of the library."""

    title: str


class _Loan(BaseModel):
    """What one reader did."""

    returned: _Documented = Field(description="The book given back")
    mood: _Mood = Field(description="The mood on leaving")


class _Loans(BaseModel):
    first: _Loan = Field(description="What Ann did")
    second: _Loan = Field(description="What Bob did")


class _Shelf(RootModel[_Documented]):
    """The only book of a shelf."""


class _HoldsShelf(BaseModel):
    shelf: _Shelf = Field(description="The top shelf")


class _Person(BaseModel):
    """Somebody."""

    name: str
    parent: _Person | None = Field(default=None, description="The parent")
    friends: list[_Person] = Field(description="The friends")


class _Unaffected(BaseModel):
    description: str = Field(description="A field named as the keyword is")
    undescribed: _Plain
    many: list[_Documented] = Field(description="Many books")
    either: _Plain | _Documented = Field(description="One or the other")


def _definition(*, json_schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    definitions: dict[str, dict[str, Any]] = json_schema["$defs"]
    return definitions[node["$ref"].removeprefix("#/$defs/")]


class TestGoogleFieldDescriptions:
    def test_each_field_reaches_its_own_copy_of_the_definition_at_every_depth(self) -> None:
        json_schema = merge_reference_descriptions(json_schema=_Loans.model_json_schema())

        first = _definition(json_schema=json_schema, node=json_schema["properties"]["first"])
        second = _definition(json_schema=json_schema, node=json_schema["properties"]["second"])
        assert first["description"] == "What Ann did\nWhat one reader did."
        assert second["description"] == "What Bob did\nWhat one reader did."
        for loan in (first, second):
            returned = _definition(json_schema=json_schema, node=loan["properties"]["returned"])
            assert returned == {**_Documented.model_json_schema(), "description": "The book given back\nA book of the library."}
            mood = _definition(json_schema=json_schema, node=loan["properties"]["mood"])
            assert mood == {"description": "The mood on leaving", "enum": ["happy", "sad"], "title": "_Mood", "type": "string"}

    def test_a_definition_that_is_itself_a_reference_is_followed(self) -> None:
        """Each copy states every description, because only the last one is sent."""
        json_schema = merge_reference_descriptions(json_schema=_HoldsShelf.model_json_schema())

        expected = "The top shelf\nThe only book of a shelf.\nA book of the library."
        shelf = _definition(json_schema=json_schema, node=json_schema["properties"]["shelf"])
        book = _definition(json_schema=json_schema, node=shelf)
        assert shelf["description"] == expected
        assert book == {**_Documented.model_json_schema(), "description": expected}

    def test_an_optional_field_is_read_with_null_first(self) -> None:
        """A class can state its schema so, though pydantic writes null last for `None | Book` too."""

        def put_null_first(json_schema: dict[str, Any]) -> None:
            json_schema["anyOf"].reverse()

        class NullFirst(BaseModel):
            held: _Plain | None = Field(default=None, description="The book borrowed", json_schema_extra=put_null_first)

        json_schema = merge_reference_descriptions(json_schema=NullFirst.model_json_schema())

        null, reference = json_schema["properties"]["held"]["anyOf"]
        assert null == {"type": "null"}
        assert _definition(json_schema=json_schema, node=reference)["description"] == "The book borrowed"

    @pytest.mark.parametrize(
        ("reference", "definitions"),
        [
            pytest.param("https://example.com/book.json", {}, id="url"),
            pytest.param("#/definitions/Book", {}, id="definitions-under-another-keyword"),
            pytest.param("#/properties/other", {}, id="pointer-elsewhere"),
            pytest.param("Book", {"Book": {"type": "string"}}, id="name-alone"),
            pytest.param("#/$defs/Book/properties/title", {"Book": {"type": "object"}}, id="pointer-into-a-definition"),
            pytest.param("#/$defs/Book", {"Book": {"$ref": "https://example.com/book.json"}}, id="definition-that-is-an-outside-reference"),
            pytest.param("#/$defs/Book", {"Book": {"$ref": "#/$defs/Same"}, "Same": {"$ref": "#/$defs/Book"}}, id="definitions-in-a-circle"),
            pytest.param("#/$defs/Book", {"Book": {"anyOf": [{"$ref": "#/$defs/Book"}, {"type": "null"}]}}, id="optional-definition-in-a-circle"),
        ],
    )
    @pytest.mark.timeout(10)
    def test_a_reference_leading_to_no_definition_is_left_as_it_is(self, reference: str, definitions: dict[str, Any]) -> None:
        json_schema: dict[str, Any] = {
            "$defs": definitions,
            "type": "object",
            "properties": {
                "other": {"type": "string"},
                "required": {"$ref": reference, "description": "A book"},
                "optional": {"anyOf": [{"$ref": reference, "description": "The book in hand"}, {"type": "null"}], "description": "The book borrowed"},
            },
        }

        assert merge_reference_descriptions(json_schema=json_schema) == json_schema

    def test_a_class_that_refers_to_itself_is_walked_once(self) -> None:
        json_schema = merge_reference_descriptions(json_schema=_Person.model_json_schema())

        person = _definition(json_schema=json_schema, node=json_schema)
        parent = _definition(json_schema=json_schema, node=person["properties"]["parent"]["anyOf"][0])
        assert parent["description"] == "The parent\nSomebody."
        assert parent["properties"] == person["properties"]

    def test_a_copy_never_takes_the_name_of_a_definition(self) -> None:
        """The first copy is numbered from the count of the definitions, two, so it meets a definition of its name."""
        original: dict[str, Any] = {
            "$defs": {"described_1": {"type": "string"}, "described_2": {"type": "integer"}},
            "type": "object",
            "properties": {
                "text": {"$ref": "#/$defs/described_1", "description": "A text"},
                "number": {"$ref": "#/$defs/described_2", "description": "A number"},
            },
        }

        json_schema = merge_reference_descriptions(json_schema=original)

        properties = json_schema["properties"]
        assert _definition(json_schema=json_schema, node=properties["text"]) == {"type": "string", "description": "A text"}
        assert _definition(json_schema=json_schema, node=properties["number"]) == {"type": "integer", "description": "A number"}
        assert original["$defs"].items() <= json_schema["$defs"].items()

    def test_a_description_repeating_the_definitions_own_is_written_once(self) -> None:
        class Repeats(BaseModel):
            # Optional, since pydantic drops the description of a required field when it repeats the definition's own
            book: _Documented | None = Field(default=None, description="A book of the library.")

        json_schema = merge_reference_descriptions(json_schema=Repeats.model_json_schema())

        reference = json_schema["properties"]["book"]["anyOf"][0]
        assert _definition(json_schema=json_schema, node=reference)["description"] == "A book of the library."

    def test_the_schema_given_is_not_modified(self) -> None:
        json_schema = _Loans.model_json_schema()
        before = copy.deepcopy(json_schema)

        merge_reference_descriptions(json_schema=json_schema)

        assert json_schema == before

    def test_every_other_part_of_a_schema_is_left_alone(self) -> None:
        json_schema = _Unaffected.model_json_schema()

        assert merge_reference_descriptions(json_schema=json_schema) == json_schema
        assert described_fields_class(schema=_Unaffected) is _Unaffected

    def test_a_default_holding_the_words_is_data(self) -> None:
        json_schema: dict[str, Any] = {
            "$defs": {"Book": {"type": "string"}},
            "type": "object",
            "properties": {"data": {"type": "object", "default": {"$ref": "#/$defs/Book", "description": "data"}}},
        }

        assert merge_reference_descriptions(json_schema=json_schema) == json_schema

    @pytest.mark.parametrize("schema", [pytest.param(_Loan, id="documented"), pytest.param(_Loans, id="undocumented")])
    def test_the_class_handed_over_is_the_callers_but_for_its_schema(self, schema: type[BaseModel]) -> None:
        handed_over = described_fields_class(schema=schema)

        assert issubclass(handed_over, schema)
        assert (handed_over.__name__, handed_over.__doc__) == (schema.__name__, schema.__doc__)
        assert handed_over.model_json_schema() == merge_reference_descriptions(json_schema=schema.model_json_schema())
