"""A structured output that refers to itself or holds a choice that is not a text, in the request the Google worker sends.

instructor's conversion of the schema fails on both before any request, with a `RecursionError` or a `ValidationError`.
The worker sends such a class as a JSON Schema, in the newer field, and hands instructor a placeholder to convert.
"""

from __future__ import annotations

from enum import IntEnum
from typing import TYPE_CHECKING, Any, Literal

import pytest
from pydantic import BaseModel, Field, create_model

from pipelex.cogt.llm.provider_schema_name import provider_schema_name
from tests.helpers.google_structured_request import GENAI_STRUCTURE_METHODS
from tests.helpers.structured_transport import generate_with_google_over_http, google_schema_in_body

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.structured_output import StructureMethod


class _Level(IntEnum):
    LOW = 1
    HIGH = 2


class _Rated(BaseModel):
    rating: Literal[1, 2]
    level: _Level = Field(description="How high it is")


class _Tree(BaseModel):
    """A node of a tree."""

    label: str
    children: list[_Tree]


class _HoldsTree(BaseModel):
    root: _Tree = Field(description="The whole tree")


class _RatedTree(BaseModel):
    rating: Literal[1, 2]
    notes: dict[str, str]
    children: list[_RatedTree]


class _Versioned(BaseModel):
    version: Literal[7]


class _Node(BaseModel):
    value: int
    following: _Node | None


_TREE: dict[str, Any] = {"label": "animals", "children": [{"label": "dogs", "children": []}]}
_RATED_TREE: dict[str, Any] = {"rating": 1, "notes": {"fr": "animaux"}, "children": [{"rating": 2, "notes": {}, "children": []}]}


@pytest.mark.asyncio(loop_scope="class")
@pytest.mark.parametrize("structure_method", GENAI_STRUCTURE_METHODS)
class TestGoogleLLMWorkerClassShapesRequest:
    @pytest.mark.parametrize(
        ("schema", "payload"),
        [
            pytest.param(_Rated, {"rating": 2, "level": 1}, id="integer-choices"),
            pytest.param(_Versioned, {"version": 7}, id="one-integer-choice"),
            pytest.param(_Tree, _TREE, id="refers-to-itself"),
            pytest.param(_HoldsTree, {"root": _TREE}, id="holds-one-that-refers-to-itself"),
            pytest.param(_RatedTree, _RATED_TREE, id="every-shape"),
        ],
    )
    async def test_the_class_is_sent_as_a_json_schema_and_filled(
        self, mocker: MockerFixture, structure_method: StructureMethod, schema: type[BaseModel], payload: dict[str, Any]
    ) -> None:
        generated, [body] = await generate_with_google_over_http(mocker, structure_method=structure_method, schema=schema, answers=[payload])

        assert isinstance(generated, schema)
        assert generated.model_dump() == payload
        assert type(generated).__name__ == schema.__name__
        assert type(generated).model_json_schema() == schema.model_json_schema()
        older_field, newer_field = google_schema_in_body(body=body, structure_method=structure_method)
        assert older_field is None
        assert newer_field.get("$defs", {}).keys() == schema.model_json_schema().get("$defs", {}).keys()

    async def test_integer_choices_and_descriptions_are_stated(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        _, [body] = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=_Rated, answers=[{"rating": 2, "level": 1}]
        )

        _, newer_field = google_schema_in_body(body=body, structure_method=structure_method)
        assert newer_field["properties"]["rating"]["enum"] == [1, 2]
        assert newer_field["properties"]["level"] == {"anyOf": [{"$ref": "#/$defs/_Level"}], "description": "How high it is"}
        assert newer_field["$defs"]["_Level"]["enum"] == [1, 2]

    async def test_an_invalid_answer_is_asked_again_with_the_same_schema(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        generated, bodies = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=_HoldsTree, answers=[{"root": {"label": "animals"}}, {"root": _TREE}]
        )

        assert generated.model_dump() == {"root": _TREE}
        first, second = (google_schema_in_body(body=body, structure_method=structure_method) for body in bodies)
        assert first == second
        assert first[1]["$defs"]["_Tree"]["properties"]["children"]["items"] == {"$ref": "#/$defs/_Tree"}

    async def test_a_property_sent_as_optional_is_still_required_of_the_answer(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        generated, bodies = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=_Node, answers=[{"value": 1}, {"value": 1, "following": None}]
        )

        assert generated.model_dump() == {"value": 1, "following": None}
        first, second = (google_schema_in_body(body=body, structure_method=structure_method) for body in bodies)
        assert first == second
        _, newer_field = first
        assert newer_field["$defs"]["_Node"]["required"] == ["value"]

    async def test_a_class_sent_under_a_shortened_name_takes_its_own_back(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        long_name = "animal_kingdom__" + "Classified" * 8
        long_class = create_model(long_name, __base__=_Tree)
        sent_name = provider_schema_name(class_name=long_name)

        generated, [body] = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=long_class, sent_name=sent_name, answers=[_TREE]
        )

        assert isinstance(generated, long_class)
        assert type(generated).__name__ == long_name
        older_field, newer_field = google_schema_in_body(body=body, structure_method=structure_method)
        assert older_field is None
        assert newer_field["title"] == sent_name
