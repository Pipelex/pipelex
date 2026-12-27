"""The schema sent to Gemini for a class holding a mapping, and the refusal to report a placement that did not happen."""

from __future__ import annotations

import copy
from enum import StrEnum
from typing import Annotated, Any, Literal

import pytest
from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from pipelex.providers.google.google_json_schema import (
    JsonSchemaPlacement,
    holds_mapping,
    mapping_json_schema,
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


class TestGoogleJsonSchema:
    @pytest.mark.parametrize("schema", [_Fruit, _Closed])
    def test_a_class_with_no_mapping_has_no_schema_to_send(self, schema: type[BaseModel]) -> None:
        assert mapping_json_schema(schema=schema) is None

    @pytest.mark.parametrize("schema", [_Labels, _OptionalLabels, _HoldsLabels, _LabelsList, _Countries, _Open])
    def test_a_class_holding_a_mapping_has_one(self, schema: type[BaseModel]) -> None:
        json_schema = mapping_json_schema(schema=schema)

        assert json_schema is not None
        assert holds_mapping(json_schema=json_schema)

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
        json_schema = mapping_json_schema(schema=_HoldsLabels)

        assert json_schema is not None
        kind_schema = json_schema["$defs"]["_Labels"]["properties"]["kind"]
        assert kind_schema["enum"] == ["labels"]
        assert "const" not in kind_schema

    def test_a_mapping_with_listed_keys_is_sent_with_a_property_per_key(self) -> None:
        json_schema = mapping_json_schema(schema=_Checks)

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
        json_schema = mapping_json_schema(schema=_NestedChecks)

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
        json_schema = mapping_json_schema(schema=_HoldsDescribedLabels)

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
        json_schema = mapping_json_schema(schema=_Countries)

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
