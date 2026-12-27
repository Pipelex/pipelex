"""The schema sent to Gemini for a class the usual field cannot state, and the refusal to report a placement that did not happen."""

from __future__ import annotations

import copy
from enum import IntEnum, StrEnum
from typing import Annotated, Any, Literal

import pytest
from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from pipelex.providers.google.google_json_schema import (
    JsonSchemaPlacement,
    holds_mapping,
    placed_json_schema,
    placeholder_schema_class,
    refers_to_itself,
    rewrite_ignored_keywords,
)

_ShortCode = Annotated[str, StringConstraints(pattern="^[a-z]{2}$")]


class _Outcome(StrEnum):
    SUCCESS = "success"
    ERROR = "error"


class _Checks(BaseModel):
    by_literal: dict[Literal["success", "error"], int]
    by_enum: dict[_Outcome, int]
    by_single: dict[Literal["success"], Any]


class _NestedChecks(BaseModel):
    by_both: dict[_Outcome, dict[Literal["fast", "slow"], dict[str, int]] | None]


class _Fruit(BaseModel):
    kind: Literal["fruit"]
    name: str


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str


class _Labels(BaseModel):
    kind: Literal["labels"]
    labels: dict[str, str]


class _OptionalLabels(BaseModel):
    labels: dict[str, str] | None = None


class _HoldsLabels(BaseModel):
    held: list[_Labels]


class _HoldsDescribedLabels(BaseModel):
    plain: _Labels
    described: _Labels = Field(description="The labels to print")


class _LabelsList(BaseModel):
    labels: list[dict[str, str]]


class _Countries(BaseModel):
    names: dict[_ShortCode, str]
    details: dict[_ShortCode, Any]


class _Level(IntEnum):
    LOW = 1
    HIGH = 2


class _Rated(BaseModel):
    rating: Literal[1, 2]


class _Levelled(BaseModel):
    levels: list[_Level]


class _WordOrNumber(BaseModel):
    value: Literal["auto", 5]


class _Versioned(BaseModel):
    version: Literal[7]


class _Tree(BaseModel):
    label: str
    children: list[_Tree]


class _HoldsTree(BaseModel):
    root: _Tree


class _Person(BaseModel):
    name: str
    employer: _Company | None = None


class _Company(BaseModel):
    staff: list[_Person]


class _Basket(BaseModel):
    fruits: list[_Fruit]


class _SharesFruit(BaseModel):
    first: _Fruit
    second: _Fruit
    basket: _Basket


class _Node(BaseModel):
    value: int
    following: _Node | None = Field(description="The next one")


class _Group(BaseModel):
    members: list[_Fruit | _Group] = Field(min_length=1)


class _Kids(BaseModel):
    by_name: dict[str, _Kids]


class _Owner(BaseModel):
    name: str
    pet: _Pet


class _Pet(BaseModel):
    name: str
    former_owner: _Owner | None


class TestGoogleJsonSchema:
    @pytest.mark.parametrize("schema", [_Fruit, _Closed, _SharesFruit])
    def test_a_class_the_usual_field_can_state_has_no_schema_to_send(self, schema: type[BaseModel]) -> None:
        assert placed_json_schema(schema=schema) is None

    @pytest.mark.parametrize("schema", [_Labels, _OptionalLabels, _HoldsLabels, _LabelsList, _Countries, _Open])
    def test_a_class_holding_a_mapping_has_one(self, schema: type[BaseModel]) -> None:
        json_schema = placed_json_schema(schema=schema)

        assert json_schema is not None
        assert holds_mapping(json_schema=json_schema)

    @pytest.mark.parametrize("schema", [_Rated, _Levelled, _WordOrNumber, _Versioned])
    def test_a_class_holding_a_choice_that_is_not_a_text_has_one(self, schema: type[BaseModel]) -> None:
        assert placed_json_schema(schema=schema) == rewrite_ignored_keywords(json_schema=schema.model_json_schema())

    @pytest.mark.parametrize(
        ("schema", "expected"), [(_Tree, True), (_HoldsTree, True), (_Person, True), (_Company, True), (_SharesFruit, False), (_Fruit, False)]
    )
    def test_a_class_that_refers_to_itself_has_one(self, schema: type[BaseModel], expected: bool) -> None:
        assert refers_to_itself(json_schema=schema.model_json_schema()) is expected
        assert (placed_json_schema(schema=schema) is not None) is expected

    @pytest.mark.parametrize(
        ("schema", "required"),
        [
            pytest.param(_Node, {"_Node": ["value"]}, id="nullable"),
            pytest.param(_Group, {"_Group": [], "_Fruit": ["kind", "name"]}, id="list-that-cannot-be-empty"),
            pytest.param(_Kids, {"_Kids": []}, id="mapping"),
            pytest.param(_Owner, {"_Owner": ["name"], "_Pet": ["name", "former_owner"]}, id="one-property-of-a-loop-of-two-classes"),
            pytest.param(_HoldsTree, {"_Tree": ["label", "children"]}, id="list-that-may-be-empty"),
            pytest.param(_Person, {"_Person": ["name"], "_Company": ["staff"]}, id="already-optional"),
        ],
    )
    def test_a_loop_of_required_values_has_one_property_made_optional(self, schema: type[BaseModel], required: dict[str, list[str]]) -> None:
        """Gemini answers a schema holding such a loop with a 400."""
        json_schema = placed_json_schema(schema=schema)

        assert json_schema is not None
        assert {name: definition["required"] for name, definition in json_schema["$defs"].items()} == required

    def test_a_property_made_optional_is_described_as_required(self) -> None:
        node_schema = placed_json_schema(schema=_Node)
        owner_schema = placed_json_schema(schema=_Owner)

        assert node_schema is not None
        assert node_schema["$defs"]["_Node"]["properties"]["following"]["description"] == "The next one (required, never left out)"
        assert owner_schema is not None
        assert owner_schema["$defs"]["_Owner"]["properties"]["pet"] == {
            "anyOf": [{"$ref": "#/$defs/_Pet"}],
            "description": "required, never left out",
        }

    def test_the_class_handed_to_instructor_states_a_placeholder_and_validates_as_the_callers(self) -> None:
        placeholder_class = placeholder_schema_class(schema=_Tree)

        assert placeholder_class.model_json_schema() == {"title": "_Tree", "type": "object", "properties": {}}
        assert isinstance(placeholder_class.model_validate({"label": "root", "children": []}), _Tree)
        with pytest.raises(ValidationError):
            placeholder_class.model_validate({"label": "root"})

    def test_a_property_or_a_default_named_as_a_keyword_is_no_mapping(self) -> None:
        json_schema = {
            "type": "object",
            "properties": {
                "additionalProperties": {"type": "string"},
                "patternProperties": {"type": "string", "default": {"additionalProperties": True}},
            },
        }

        assert not holds_mapping(json_schema=json_schema)

    def test_a_const_is_sent_as_an_enum_of_one_value(self) -> None:
        json_schema = placed_json_schema(schema=_HoldsLabels)

        assert json_schema is not None
        kind_schema = json_schema["$defs"]["_Labels"]["properties"]["kind"]
        assert kind_schema["enum"] == ["labels"]
        assert "const" not in kind_schema

    def test_a_mapping_with_listed_keys_is_sent_with_a_property_per_key(self) -> None:
        json_schema = placed_json_schema(schema=_Checks)

        expected_properties: dict[str, dict[str, Any]] = {
            "by_literal": {"success": {"type": "integer"}, "error": {"type": "integer"}},
            "by_enum": {"success": {"type": "integer"}, "error": {"type": "integer"}},
            "by_single": {"success": {}},
        }
        assert json_schema is not None
        for field_name, properties in expected_properties.items():
            field_schema = json_schema["properties"][field_name]
            assert field_schema["properties"] == properties
            assert field_schema["additionalProperties"] is False
            assert "propertyNames" not in field_schema
            assert "required" not in field_schema

    def test_the_values_of_listed_keys_are_described_once(self) -> None:
        json_schema = placed_json_schema(schema=_NestedChecks)

        assert json_schema is not None
        by_outcome = json_schema["properties"]["by_both"]["properties"]
        assert set(by_outcome) == {"success", "error"}
        assert by_outcome["success"] == by_outcome["error"]
        by_speed, null_schema = json_schema["$defs"][by_outcome["success"]["$ref"].removeprefix("#/$defs/")]["anyOf"]
        assert null_schema == {"type": "null"}
        assert by_speed["additionalProperties"] is False
        assert "propertyNames" not in by_speed
        assert set(by_speed["properties"]) == {"fast", "slow"}
        assert by_speed["properties"]["fast"] == by_speed["properties"]["slow"]
        labels = json_schema["$defs"][by_speed["properties"]["fast"]["$ref"].removeprefix("#/$defs/")]
        assert labels["additionalProperties"] == {"type": "integer"}

    def test_what_stands_beside_a_ref_is_sent_beside_a_choice_of_that_ref(self) -> None:
        json_schema = placed_json_schema(schema=_HoldsDescribedLabels)

        assert json_schema is not None
        assert json_schema["properties"] == {
            "plain": {"$ref": "#/$defs/_Labels"},
            "described": {"anyOf": [{"$ref": "#/$defs/_Labels"}], "description": "The labels to print"},
        }

    def test_a_root_ref_beside_its_definitions_is_left_as_it_is(self) -> None:
        json_schema = {"$ref": "#/$defs/Node", "$defs": {"Node": {"type": "object", "additionalProperties": True}}}

        assert rewrite_ignored_keywords(json_schema=json_schema) == json_schema

    def test_only_schema_nodes_are_rewritten(self) -> None:
        json_schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "const": {"type": "string", "default": {"const": "kept", "patternProperties": {}}},
                "patternProperties": {"type": "string", "examples": [{"const": "kept"}]},
            },
            "additionalProperties": False,
        }
        untouched = copy.deepcopy(json_schema)

        assert rewrite_ignored_keywords(json_schema=json_schema) == untouched

    def test_a_mapping_with_a_key_pattern_is_sent_with_no_pattern(self) -> None:
        json_schema = placed_json_schema(schema=_Countries)

        assert json_schema is not None
        assert json_schema["properties"]["names"]["additionalProperties"] == {"type": "string"}
        # pydantic writes the values as `{}`, which takes any value as `True` does
        assert json_schema["properties"]["details"]["additionalProperties"] is True
        for field_schema in json_schema["properties"].values():
            assert "patternProperties" not in field_schema

    @pytest.mark.parametrize(
        ("stated", "expected"),
        [
            pytest.param({"patternProperties": {"^a": {"type": "string"}}, "additionalProperties": False}, {"type": "string"}, id="closed"),
            pytest.param(
                {"patternProperties": {"^a": {"type": "string"}, "^b": {"const": 1}}}, {"anyOf": [{"type": "string"}, {"enum": [1]}]}, id="several"
            ),
            pytest.param(
                {"patternProperties": {"^a": {"type": "string"}}, "additionalProperties": {"type": "integer"}},
                {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                id="beside-other-keys",
            ),
            pytest.param({"patternProperties": {"^a": {"type": "string"}}, "additionalProperties": True}, True, id="beside-any-key"),
            pytest.param({"patternProperties": {}, "additionalProperties": False}, False, id="no-pattern"),
        ],
    )
    def test_the_schemas_of_a_mapping_s_values_are_merged(self, stated: dict[str, Any], expected: Any) -> None:
        assert rewrite_ignored_keywords(json_schema={"type": "object", **stated}) == {"type": "object", "additionalProperties": expected}

    def test_the_caller_s_schema_is_left_as_it_was(self) -> None:
        json_schema = _HoldsLabels.model_json_schema()
        untouched = copy.deepcopy(json_schema)

        rewrite_ignored_keywords(json_schema=json_schema)

        assert json_schema == untouched

    @pytest.mark.parametrize(
        "tools",
        [
            pytest.param([genai_types.Tool(function_declarations=[])], id="no-function"),
            pytest.param([genai_types.Tool(), genai_types.Tool()], id="two-tools"),
        ],
    )
    def test_a_request_of_another_shape_is_not_reported_as_changed(self, tools: list[genai_types.Tool | Any]) -> None:
        placement = JsonSchemaPlacement(json_schema={"type": "object"})
        placement.place(config=genai_types.GenerateContentConfig())
        assert placement.is_placed

        with pytest.raises(ValueError, match="unpack"):
            placement.place(config=genai_types.GenerateContentConfig(tools=tools))

        assert not placement.is_placed
