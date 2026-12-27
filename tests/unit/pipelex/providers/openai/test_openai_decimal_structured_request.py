"""A structured output holding `Decimal` fields, in the request each OpenAI worker sends and in the answer it accepts.

OpenAI refuses a strict schema whose `pattern` holds a lookahead or a lookbehind, which pydantic up to 2.13 writes for
the text form of every `Decimal`, and answers HTTP 500 to one holding a word boundary. Each worker is driven through the
real instructor loop over the real SDK client, on a stubbed transport, so what is asserted is the body of the HTTP request.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple, cast

import pytest
from pydantic import BaseModel, Field, create_model

from pipelex.cogt.llm.structured_output import StructureMethod
from tests.helpers import openai_responses_request
from tests.helpers.completion_stop import make_text_llm_job
from tests.helpers.structured_transport import (
    HttpClients,
    StubTransport,
    make_openai_completions_worker,
    make_openai_responses_worker,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract

_CLASS_NAME = "Invoice"
# The text form's pattern, which a class states whichever pydantic writes the schema
_AMOUNT_PATTERN = r"^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$"
_CODE_PATTERN = r"^AB\b-\d+$"


class _Line(BaseModel):
    amount: Annotated[Decimal, Field(max_digits=6, decimal_places=2)]


_INVOICE_CLASS = create_model(
    _CLASS_NAME,
    total=(Decimal, ...),
    discount=(Decimal | None, ...),
    lines=(list[_Line], ...),
    rates=(list[Decimal], ...),
    reference=(Annotated[str, Field(json_schema_extra={"pattern": _AMOUNT_PATTERN})], ...),
    code=(Annotated[str, Field(pattern=_CODE_PATTERN)], ...),
)

_VALID: dict[str, Any] = {
    "total": 1234.56,
    "discount": None,
    "lines": [{"amount": "1000.50"}],
    "rates": ["5.5", 20],
    "reference": "12",
    "code": "AB-12",
}
_REFUSED_VALUES = [
    # Seven digits before the decimal point, which the nested field's own limit refuses
    pytest.param(_VALID | {"lines": [{"amount": "1234567.50"}]}, id="over-the-limit"),
    pytest.param(_VALID | {"code": "ABC-12"}, id="breaking-the-pattern"),
]


def _responses_answer(arguments: dict[str, Any]) -> dict[str, Any]:
    return openai_responses_request.function_call_response(name=_CLASS_NAME, arguments=arguments).model_dump(mode="json")


def _chat_answer(arguments: dict[str, Any]) -> dict[str, Any]:
    message = {"role": "assistant", "content": json.dumps(arguments)}
    return {
        "id": "chatcmpl_test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _chat_tool_answer(arguments: dict[str, Any]) -> dict[str, Any]:
    answer = _chat_answer(arguments)
    tool_call = {"id": "call_test", "type": "function", "function": {"name": _CLASS_NAME, "arguments": json.dumps(arguments)}}
    answer["choices"][0]["message"] = {"role": "assistant", "content": None, "tool_calls": [tool_call]}
    return answer


class _Request(NamedTuple):
    make_worker: Callable[[MockerFixture, StructureMethod, HttpClients], LLMWorkerAbstract]
    structure_method: StructureMethod
    make_answer: Callable[[dict[str, Any]], dict[str, Any]]
    # The paths to each copy of the schema in the request
    schema_paths: list[list[str | int]]


_REQUESTS = [
    pytest.param(
        _Request(
            make_openai_responses_worker,
            StructureMethod.INSTRUCTOR_OPENAI_RESPONSES_TOOLS,
            _responses_answer,
            [["text", "format", "schema"], ["tools", 0, "parameters"]],
        ),
        id="responses-tools",
    ),
    pytest.param(
        _Request(
            make_openai_completions_worker,
            StructureMethod.INSTRUCTOR_OPENROUTER_STRUCTURED_OUTPUTS,
            _chat_answer,
            [["response_format", "json_schema", "schema"]],
        ),
        id="chat-json-schema",
    ),
]


async def _generate(mocker: MockerFixture, *, request: _Request, transport: StubTransport) -> Any:
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = 2
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        worker = request.make_worker(mocker, request.structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
        return await worker._gen_object(llm_job=llm_job, schema=_INVOICE_CLASS)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]


def _at_path(body: dict[str, Any], *, path: list[str | int]) -> dict[str, Any]:
    node: Any = body
    for key in path:
        node = node[key]
    return cast("dict[str, Any]", node)


@pytest.mark.asyncio(loop_scope="class")
class TestOpenAIDecimalStructuredRequest:
    @pytest.mark.parametrize("request_shape", _REQUESTS)
    async def test_the_schema_sent_holds_no_pattern_openai_refuses(self, mocker: MockerFixture, request_shape: _Request) -> None:
        own_schema = _INVOICE_CLASS.model_json_schema()
        transport = StubTransport(make_answer=lambda _body: request_shape.make_answer(_VALID))

        invoice = await _generate(mocker, request=request_shape, transport=transport)

        assert len(transport.bodies) == 1
        for path in request_shape.schema_paths:
            sent_schema = _at_path(transport.bodies[0], path=path)
            assert '"pattern"' not in json.dumps(sent_schema)
            assert sent_schema["properties"]["reference"]["description"] == f"pattern: {_AMOUNT_PATTERN}"
            assert sent_schema["properties"]["code"]["description"] == f"pattern: {_CODE_PATTERN}"
        assert isinstance(invoice, _INVOICE_CLASS)
        amounts: Any = invoice
        assert (amounts.total, amounts.discount, amounts.rates) == (Decimal("1234.56"), None, [Decimal("5.5"), Decimal(20)])
        assert amounts.lines == [_Line(amount=Decimal("1000.50"))]
        # The caller's class still writes its own schema, which a worker rebuilds a `Decimal` from
        assert _INVOICE_CLASS.model_json_schema() == own_schema

    @pytest.mark.parametrize("refused_value", _REFUSED_VALUES)
    @pytest.mark.parametrize("request_shape", _REQUESTS)
    async def test_a_value_the_fields_refuse_is_asked_again(
        self, mocker: MockerFixture, request_shape: _Request, refused_value: dict[str, Any]
    ) -> None:
        remaining = iter([refused_value, _VALID])
        transport = StubTransport(make_answer=lambda _body: request_shape.make_answer(next(remaining)))

        invoice = await _generate(mocker, request=request_shape, transport=transport)

        assert len(transport.bodies) == 2
        assert invoice.lines == [_Line(amount=Decimal("1000.50"))]

    async def test_a_tool_schema_which_is_not_strict_is_sent_whole(self, mocker: MockerFixture) -> None:
        request_shape = _Request(
            make_openai_completions_worker, StructureMethod.INSTRUCTOR_OPENAI_TOOLS, _chat_tool_answer, [["tools", 0, "function", "parameters"]]
        )
        transport = StubTransport(make_answer=lambda _body: request_shape.make_answer(_VALID))

        await _generate(mocker, request=request_shape, transport=transport)

        sent_schema = _at_path(transport.bodies[0], path=request_shape.schema_paths[0])
        assert sent_schema["properties"]["reference"]["pattern"] == _AMOUNT_PATTERN
        assert sent_schema["properties"]["code"]["pattern"] == _CODE_PATTERN
