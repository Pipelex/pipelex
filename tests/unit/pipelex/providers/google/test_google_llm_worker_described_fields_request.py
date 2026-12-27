"""The description of a field holding another structure or an enum, in the HTTP body the Google worker sends.

The body is what these tests read: under JSON output the SDK drops the description after `generate_content` is called, so
a fake standing in for that method would not see it missing.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel, create_model
from typing_extensions import TypeAliasType, override

from pipelex.cogt.exceptions import LLMCompletionError
from pipelex.cogt.llm.provider_schema_name import provider_schema_name
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.providers.google.google_field_descriptions import described_fields_class
from tests.helpers.google_structured_request import GENAI_STRUCTURE_METHODS
from tests.helpers.structured_transport import generate_with_google_over_http, google_schema_in_body

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

# The structure methods where a reference to another place than a definition is refused
_REFUSING_METHODS = {StructureMethod.INSTRUCTOR_GENAI_STRUCTURED_OUTPUTS}
_DESCRIBED_FIELDS_CLASS = "pipelex.providers.google.google_llm_worker.described_fields_class"


class _Mood(StrEnum):
    HAPPY = "happy"
    SAD = "sad"


class _Plain(BaseModel):
    title: str


class _Pen(BaseModel):
    ink: str


class _Documented(BaseModel):
    """A book of the library."""

    title: str = Field(min_length=1)
    support: Literal["paper"]
    pages: int = Field(ge=1)


class _Loan(BaseModel):
    """What one reader did."""

    returned: _Documented = Field(description="The book given back")


class _HoldsPlain(BaseModel):
    held: _Plain = Field(description="The book borrowed")


class _HoldsDocumented(BaseModel):
    held: _Documented = Field(description="The book borrowed")


class _HoldsMood(BaseModel):
    held: _Mood = Field(description="The mood on leaving")


class _HoldsOptional(BaseModel):
    held: _Documented | None = Field(default=None, description="The book borrowed")


class _HoldsLoan(BaseModel):
    held: _Loan = Field(description="What Bob did")


class _DescribedTwice(BaseModel):
    held: Annotated[_Documented, Field(description="The book in hand")] | None = Field(default=None, description="The book borrowed")


class _HoldsDescribedTwice(BaseModel):
    desk: _DescribedTwice


class _DescribedTwiceAlike(BaseModel):
    held: Annotated[_Documented, Field(description="The book borrowed")] | None = Field(default=None, description="The book borrowed")


class _HoldsDescribedItems(BaseModel):
    held: list[Annotated[_Documented, Field(description="A book borrowed")]]


class _HoldsOptionalDescribedItems(BaseModel):
    held: list[Annotated[_Documented, Field(description="A book borrowed")]] | None = None


class _Shelf(RootModel[_Documented]):
    """The only book of a shelf."""


_Names = TypeAliasType("_Names", list[str])


class _Team(RootModel[_Names]):
    model_config = ConfigDict(json_schema_extra={"minItems": 2})


class _HoldsTeam(BaseModel):
    held: _Team = Field(description="The team")


class _HoldsOptionalTeam(BaseModel):
    held: _Team | None = Field(default=None, description="The team")


class _MaybeBook(RootModel[_Documented | None]):
    """A book, or none."""


_MaybeNamed = TypeAliasType("_MaybeNamed", Annotated[_Documented, Field(description="A named book")] | None)


class _MaybeMood(RootModel[_Mood | None]):
    pass


class _HoldsMaybes(BaseModel):
    held: _MaybeBook = Field(title="Held here", description="The book borrowed")
    optional: _MaybeBook | None = Field(default=None, description="The book returned")
    named: _MaybeNamed = Field(description="The book lost")
    mood: _MaybeMood = Field(description="The mood on leaving")
    undescribed: _MaybeBook


_Choice = TypeAliasType("_Choice", _Plain | _Pen)
_MaybeChoice = TypeAliasType("_MaybeChoice", _Choice | None)
_MaybeWord = TypeAliasType("_MaybeWord", Annotated[str, Field(description="A word")] | None)


class _ExampleBook(RootModel[_Documented]):
    model_config = ConfigDict(json_schema_extra={"example": "Dune"})


class _HoldsMaybeChoice(BaseModel):
    held: _MaybeChoice = Field(description="The book or the pen")


class _HoldsMaybeWord(BaseModel):
    held: _MaybeWord = Field(description="The password")


class _HoldsExampleBook(BaseModel):
    held: _ExampleBook = Field(description="The book borrowed")


class _Endless(RootModel[Any]):
    """A root model of nothing but itself."""

    # Annotated here because mypy crashes on `RootModel["_Endless | None"]`
    root: _Endless | None


class _HoldsEndless(BaseModel):
    held: _Endless = Field(description="The end")


class _Flat(BaseModel):
    title: str = Field(description="A title")
    kind: Literal["novel", "essay"] = Field(description="A kind")


class _HoldsList(BaseModel):
    held: list[_Documented] = Field(description="The books borrowed")


class _HoldsUnion(BaseModel):
    held: _Plain | _Flat = Field(description="The book or the note")


class _HoldsOptionalPlain(BaseModel):
    held: _Plain | None = Field(default=None, description="The book borrowed")


class _HoldsUndescribed(BaseModel):
    held: _Documented


class _PointsElsewhere(BaseModel):
    """A class stating its schema with a reference to another place than a definition."""

    lent: _Plain
    held: _Plain = Field(description="The book borrowed")

    @classmethod
    @override
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
        json_schema = super().model_json_schema(*args, **kwargs)
        json_schema["properties"]["held"]["$ref"] = "#/properties/lent"
        return json_schema


class _HoldsMapping(BaseModel):
    """A mapping beside a described field."""

    held: _Documented = Field(description="The book borrowed")
    labels: dict[str, str] = Field(description="The labels")


_BOOK: dict[str, Any] = {"title": "Dune", "support": "paper", "pages": 412}
_MAYBES: dict[str, Any] = {"held": _BOOK, "optional": _BOOK, "named": _BOOK, "mood": "sad", "undescribed": _BOOK}


def _composed_types() -> list[Any]:
    """Every content below under every wrapper, with an answer each accepts."""
    # Read as values, since a type checker takes none of these with a type held by a variable
    annotated: Any = Annotated
    root_model: Any = RootModel
    named: Any = TypeAliasType
    contents: dict[str, tuple[Any, Any]] = {
        "structure": (_Documented, _BOOK),
        "enum": (_Mood, "sad"),
        "union": (_Choice, {"ink": "blue"}),
        "described-text": (annotated[str, Field(description="A word")], "tea"),
    }
    wrappers: dict[str, Callable[[Any], Any]] = {
        "itself": lambda content: content,
        "optional": lambda content: content | None,
        "root-model": lambda content: root_model[content],
        "optional-root-model": lambda content: root_model[content | None],
        "named-with-an-example": lambda content: named("Named", annotated[content, Field(json_schema_extra={"example": "tea"})] | None),
        "root-model-of-an-optional-named-type": lambda content: root_model[named("Named", content | None)],
    }
    return [
        pytest.param(wrap(content), answer, id=f"{wrapper_id}-{content_id}")
        for wrapper_id, wrap in wrappers.items()
        for content_id, (content, answer) in contents.items()
    ]


def _without_descriptions(node: Any) -> Any:
    if isinstance(node, dict):
        # A property may be named `description`, but none is here
        return {keyword: _without_descriptions(value) for keyword, value in cast("dict[str, Any]", node).items() if keyword != "description"}
    if isinstance(node, list):
        return [_without_descriptions(item) for item in cast("list[Any]", node)]
    return node


def _class_as_it_is(*, schema: type[BaseModel]) -> type[BaseModel]:
    return schema


async def _sent_with_and_without_the_change(
    mocker: MockerFixture, *, structure_method: StructureMethod, schema: type[BaseModel], payload: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The body sent for a class, and the one sent when the class is handed to instructor as it is."""
    _, [body] = await generate_with_google_over_http(mocker, structure_method=structure_method, schema=schema, answers=[payload])
    mocker.patch(_DESCRIBED_FIELDS_CLASS, side_effect=_class_as_it_is)
    _, [plain_body] = await generate_with_google_over_http(mocker, structure_method=structure_method, schema=schema, answers=[payload])
    return body, plain_body


@pytest.mark.asyncio(loop_scope="class")
@pytest.mark.parametrize("structure_method", GENAI_STRUCTURE_METHODS)
class TestGoogleLLMWorkerDescribedFieldsRequest:
    @pytest.mark.parametrize(
        ("schema", "payload", "path", "expected"),
        [
            pytest.param(_HoldsPlain, {"held": {"title": "Dune"}}, ["held"], "The book borrowed", id="structure"),
            pytest.param(_HoldsDocumented, {"held": _BOOK}, ["held"], "The book borrowed\nA book of the library.", id="documented-structure"),
            pytest.param(_HoldsMood, {"held": "sad"}, ["held"], "The mood on leaving", id="enum"),
            pytest.param(_HoldsOptional, {"held": _BOOK}, ["held"], "The book borrowed\nA book of the library.", id="optional"),
            pytest.param(_HoldsLoan, {"held": {"returned": _BOOK}}, ["held"], "What Bob did\nWhat one reader did.", id="outer"),
            pytest.param(_HoldsLoan, {"held": {"returned": _BOOK}}, ["held", "returned"], "The book given back\nA book of the library.", id="inner"),
            pytest.param(
                _DescribedTwice, {"held": _BOOK}, ["held"], "The book borrowed\nThe book in hand\nA book of the library.", id="described-twice"
            ),
            pytest.param(
                _HoldsDescribedTwice,
                {"desk": {"held": _BOOK}},
                ["desk", "held"],
                "The book borrowed\nThe book in hand\nA book of the library.",
                id="described-twice-in-another-class",
            ),
            pytest.param(_HoldsDescribedItems, {"held": [_BOOK]}, ["held", "items"], "A book borrowed\nA book of the library.", id="list-items"),
            pytest.param(
                _HoldsOptionalDescribedItems,
                {"held": [_BOOK]},
                ["held", "items"],
                "A book borrowed\nA book of the library.",
                id="optional-list-items",
            ),
            pytest.param(_DescribedTwiceAlike, {"held": _BOOK}, ["held"], "The book borrowed\nA book of the library.", id="described-twice-alike"),
            pytest.param(_Shelf, _BOOK, [], "The only book of a shelf.\nA book of the library.", id="root"),
            pytest.param(_HoldsTeam, {"held": ["Ann", "Bob"]}, ["held"], "The team", id="definition-followed"),
            pytest.param(_HoldsOptionalTeam, {"held": ["Ann", "Bob"]}, ["held"], "The team", id="optional-definition-followed"),
            pytest.param(_HoldsMaybes, _MAYBES, ["held"], "The book borrowed\nA book, or none.\nA book of the library.", id="optional-root-model"),
            pytest.param(
                _HoldsMaybes,
                _MAYBES,
                ["optional"],
                "The book returned\nA book, or none.\nA book of the library.",
                id="optional-of-optional-root-model",
            ),
            pytest.param(_HoldsMaybes, _MAYBES, ["named"], "The book lost\nA named book\nA book of the library.", id="optional-named-type"),
            pytest.param(_HoldsMaybes, _MAYBES, ["mood"], "The mood on leaving", id="optional-root-model-of-an-enum"),
            pytest.param(_HoldsMaybes, _MAYBES, ["undescribed"], "A book, or none.\nA book of the library.", id="undescribed-optional-root-model"),
            pytest.param(_HoldsMaybeChoice, {"held": {"ink": "blue"}}, ["held"], "The book or the pen", id="optional-named-union"),
            pytest.param(_HoldsMaybeWord, {"held": "tea"}, ["held"], "The password\nA word", id="optional-named-text"),
            pytest.param(_HoldsExampleBook, {"held": _BOOK}, ["held"], "The book borrowed\nA book of the library.", id="example-beside-a-reference"),
        ],
    )
    async def test_the_description_is_sent_and_nothing_else_changes(
        self,
        mocker: MockerFixture,
        structure_method: StructureMethod,
        schema: type[BaseModel],
        payload: dict[str, Any],
        path: list[str],
        expected: str,
    ) -> None:
        body, plain_body = await _sent_with_and_without_the_change(mocker, structure_method=structure_method, schema=schema, payload=payload)

        node, newer_field = google_schema_in_body(body=body, structure_method=structure_method)
        assert newer_field is None
        for name in path:
            node = node["items"] if name == "items" else node["properties"][name]
        assert node["description"] == expected
        assert _without_descriptions(body) == _without_descriptions(plain_body)

    @pytest.mark.parametrize(("held_type", "answer"), _composed_types())
    async def test_only_descriptions_change_whatever_the_field_holds(
        self, mocker: MockerFixture, structure_method: StructureMethod, held_type: Any, answer: Any
    ) -> None:
        schema = create_model("Holder", held=(held_type, Field(title="Held here", description="The thing held")))
        body, plain_body = await _sent_with_and_without_the_change(mocker, structure_method=structure_method, schema=schema, payload={"held": answer})

        assert _without_descriptions(body) == _without_descriptions(plain_body)

    @pytest.mark.parametrize(
        ("schema", "payload"),
        [
            pytest.param(_Flat, {"title": "Dune", "kind": "novel"}, id="flat"),
            pytest.param(_HoldsList, {"held": [_BOOK]}, id="list"),
            pytest.param(_HoldsUnion, {"held": {"title": "Dune"}}, id="union"),
            pytest.param(_HoldsOptionalPlain, {"held": {"title": "Dune"}}, id="optional-without-docstring"),
            pytest.param(_HoldsUndescribed, {"held": _BOOK}, id="undescribed"),
            pytest.param(_HoldsMapping, {"held": _BOOK, "labels": {"shelf": "B2"}}, id="mapping"),
        ],
    )
    async def test_any_other_request_is_the_same(
        self, mocker: MockerFixture, structure_method: StructureMethod, schema: type[BaseModel], payload: dict[str, Any]
    ) -> None:
        body, plain_body = await _sent_with_and_without_the_change(mocker, structure_method=structure_method, schema=schema, payload=payload)

        assert body == plain_body

    async def test_a_reference_leading_to_no_definition_is_sent_or_refused_as_without_the_change(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        """Instructor follows such a reference in the tools mode, and the SDK refuses it in the JSON mode."""
        payload = {"lent": {"title": "Dune"}, "held": {"title": "Dune"}}
        sending = _sent_with_and_without_the_change(mocker, structure_method=structure_method, schema=_PointsElsewhere, payload=payload)
        if structure_method in _REFUSING_METHODS:
            with pytest.raises(LLMCompletionError, match="KeyError"):
                await sending
            return

        body, plain_body = await sending
        assert body == plain_body
        older_field, _ = google_schema_in_body(body=body, structure_method=structure_method)
        assert older_field["properties"]["held"]["properties"] == {"title": {"type": "STRING"}}

    @pytest.mark.timeout(10)
    async def test_a_root_model_of_nothing_but_itself_is_left_for_the_api_to_refuse(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        """The API answers such a class, which can only hold null, with a 400 naming the loop."""
        assert described_fields_class(schema=_HoldsEndless) is _HoldsEndless
        _, [body] = await generate_with_google_over_http(mocker, structure_method=structure_method, schema=_HoldsEndless, answers=[{"held": None}])

        older_field, newer_field = google_schema_in_body(body=body, structure_method=structure_method)
        assert older_field is None
        assert newer_field["$defs"]["_Endless"]["anyOf"] == [{"$ref": "#/$defs/_Endless"}, {"type": "null"}]

    async def test_a_described_field_beside_a_mapping_goes_to_the_field_that_takes_mappings(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        generated, [body] = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=_HoldsMapping, answers=[{"held": _BOOK, "labels": {"shelf": "B2"}}]
        )

        assert generated.model_dump() == {"held": _BOOK, "labels": {"shelf": "B2"}}
        older_field, newer_field = google_schema_in_body(body=body, structure_method=structure_method)
        assert older_field is None
        assert newer_field["properties"]["held"] == {"anyOf": [{"$ref": "#/$defs/_Documented"}], "description": "The book borrowed"}
        assert newer_field["properties"]["labels"]["additionalProperties"] == {"type": "string"}

    async def test_the_answer_is_the_callers_and_a_re_ask_sends_the_same_schema(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        generated, bodies = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=_HoldsDocumented, answers=[{"held": {**_BOOK, "pages": 0}}, {"held": _BOOK}]
        )

        assert isinstance(generated, _HoldsDocumented)
        assert generated.model_dump() == {"held": _BOOK}
        assert type(generated).__name__ == _HoldsDocumented.__name__
        assert type(generated).model_json_schema() == _HoldsDocumented.model_json_schema()
        first, second = (google_schema_in_body(body=body, structure_method=structure_method) for body in bodies)
        assert first == second
        assert "The book borrowed" in str(first)

    async def test_a_class_sent_under_a_shortened_name_keeps_its_descriptions_and_its_own_name(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        long_name = "library_loans__" + "Borrowed" * 8
        long_class = create_model(long_name, __base__=_HoldsPlain)
        sent_name = provider_schema_name(class_name=long_name)
        assert sent_name != long_name

        generated, [body] = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=long_class, sent_name=sent_name, answers=[{"held": {"title": "Dune"}}]
        )

        assert isinstance(generated, long_class)
        assert type(generated).__name__ == long_name
        assert long_name not in str(body)
        older_field, _ = google_schema_in_body(body=body, structure_method=structure_method)
        assert older_field["properties"]["held"]["description"] == "The book borrowed"
