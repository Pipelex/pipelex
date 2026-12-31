"""A structured output stating patterns Mistral refuses, in the request the worker sends and in the answer it accepts.

Mistral's JSON-schema response format refuses the whole request for a `pattern` holding a lookaround, which pydantic up
to 2.13 writes for every `Decimal`, a word boundary and more, on a mapping's keys too, while its function tool takes every
pattern. The worker is driven through the real instructor loop over the real SDK client, on a stubbed transport, so what
is asserted is the body of the HTTP request.
"""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any

import pytest
from pydantic import BaseModel, Field, StringConstraints, create_model

from pipelex.cogt.llm.provider_schema_name import provider_schema_name
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.language.contract_facts import ContractFactKey, ValueFormat
from tests.helpers.completion_stop import make_text_llm_job
from tests.helpers.structured_transport import HttpClients, StubTransport, make_mistral_worker

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

# Longer than a provider takes, so the class sent is also renamed
_CLASS_NAME = "logistics_and_customs_clearance__ShipmentWithItsDeclaredValuesAndParcels"
# The text form's pattern, which a class states whichever pydantic writes the schema
_AMOUNT_PATTERN = r"^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$"
_CODE_PATTERN = r"^AB\b-\d+$"
_REGION_PATTERN = r"^[A-Z]{2}$"

_URI_TEXT: Any = constrained_annotation(annotation=str, facts={ContractFactKey.FORMAT: ValueFormat.URI})


class _Line(BaseModel):
    amount: Annotated[Decimal, Field(max_digits=6, decimal_places=2)]


_SHIPMENT_CLASS = create_model(
    _CLASS_NAME,
    total=(Decimal, ...),
    lines=(list[_Line], ...),
    reference=(Annotated[str, Field(json_schema_extra={"pattern": _AMOUNT_PATTERN})], ...),
    code=(Annotated[str, Field(pattern=_CODE_PATTERN, description="The shipment's code")], ...),
    region=(Annotated[str, Field(pattern=_REGION_PATTERN)], ...),
    tracking_page=(_URI_TEXT, ...),
    parcels=(dict[Annotated[str, StringConstraints(pattern=_CODE_PATTERN)], int], ...),
)

_VALID: dict[str, Any] = {
    "total": 1234.56,
    "lines": [{"amount": "1000.50"}],
    "reference": "12",
    "code": "AB-12",
    "region": "FR",
    "tracking_page": "https://example.org/a",
    "parcels": {"AB-13": 2},
}


def _answer(message: dict[str, Any], *, finish_reason: str) -> dict[str, Any]:
    return {
        "id": "cmpl_test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": {"role": "assistant"} | message}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _json_answer(value: dict[str, Any]) -> dict[str, Any]:
    return _answer({"content": json.dumps(value)}, finish_reason="stop")


def _tool_answer(value: dict[str, Any]) -> dict[str, Any]:
    function = {"name": provider_schema_name(class_name=_CLASS_NAME), "arguments": json.dumps(value)}
    return _answer({"content": "", "tool_calls": [{"id": "call_test", "type": "function", "function": function}]}, finish_reason="tool_calls")


async def _generate(mocker: MockerFixture, *, structure_method: StructureMethod, transport: StubTransport) -> Any:
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = 2
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        worker = make_mistral_worker(mocker, structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
        return await worker._gen_object(llm_job=llm_job, schema=_SHIPMENT_CLASS)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio(loop_scope="class")
class TestMistralRefusedPatternsRequest:
    async def test_the_json_schema_sent_holds_no_pattern_mistral_refuses(self, mocker: MockerFixture) -> None:
        own_schema = copy.deepcopy(_SHIPMENT_CLASS.model_json_schema())
        transport = StubTransport(make_answer=lambda _body: _json_answer(_VALID))

        shipment = await _generate(mocker, structure_method=StructureMethod.INSTRUCTOR_MISTRAL_STRUCTURED_OUTPUTS, transport=transport)

        assert len(transport.bodies) == 1
        sent_schema = transport.bodies[0]["response_format"]["json_schema"]["schema"]
        properties = sent_schema["properties"]
        # The one pattern Mistral reads is the only one left, whatever pydantic writes for a `Decimal`
        assert json.dumps(sent_schema).count('"pattern"') == 1
        assert properties["region"]["pattern"] == _REGION_PATTERN
        assert properties["reference"]["description"] == f"pattern: {_AMOUNT_PATTERN}"
        assert properties["code"]["description"] == f"The shipment's code (pattern: {_CODE_PATTERN})"
        # Mistral takes every format of the standard
        assert properties["tracking_page"]["format"] == "uri"
        # The mapping stays open: the SDK closes one that does not state its `additionalProperties`
        assert "patternProperties" not in properties["parcels"]
        assert properties["parcels"]["additionalProperties"] == {"type": "integer"}
        assert properties["parcels"]["description"] == f"key pattern: {_CODE_PATTERN}"

        assert isinstance(shipment, _SHIPMENT_CLASS)
        answer: Any = shipment
        assert (answer.total, answer.lines, answer.parcels) == (Decimal("1234.56"), [_Line(amount=Decimal("1000.50"))], {"AB-13": 2})
        # The answer's class is named and writes its schema as the caller's does, which the request left as it was
        assert type(shipment).__name__ == _CLASS_NAME
        assert type(shipment).model_json_schema() == _SHIPMENT_CLASS.model_json_schema() == own_schema

    @pytest.mark.parametrize(
        "broken",
        [
            pytest.param({"code": "ABC-12"}, id="pattern"),
            pytest.param({"parcels": {"ABC-13": 2}}, id="key-pattern"),
            pytest.param({"lines": [{"amount": "1234567.50"}]}, id="decimal"),
        ],
    )
    async def test_a_value_breaking_a_pattern_left_out_is_asked_again(self, mocker: MockerFixture, broken: dict[str, Any]) -> None:
        remaining = iter([_VALID | broken, _VALID])
        transport = StubTransport(make_answer=lambda _body: _json_answer(next(remaining)))

        shipment = await _generate(mocker, structure_method=StructureMethod.INSTRUCTOR_MISTRAL_STRUCTURED_OUTPUTS, transport=transport)

        assert len(transport.bodies) == 2
        assert (shipment.code, shipment.parcels) == ("AB-12", {"AB-13": 2})

    async def test_a_tool_s_schema_is_sent_whole(self, mocker: MockerFixture) -> None:
        own_schema = _SHIPMENT_CLASS.model_json_schema()
        transport = StubTransport(make_answer=lambda _body: _tool_answer(_VALID))

        shipment = await _generate(mocker, structure_method=StructureMethod.INSTRUCTOR_MISTRAL_TOOLS, transport=transport)

        parameters = transport.bodies[0]["tools"][0]["function"]["parameters"]
        assert parameters["properties"] == own_schema["properties"]
        assert parameters["$defs"] == own_schema["$defs"]
        assert parameters["properties"]["code"]["pattern"] == _CODE_PATTERN
        assert type(shipment).__name__ == _CLASS_NAME
