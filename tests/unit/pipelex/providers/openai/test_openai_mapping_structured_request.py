"""A structured output holding a mapping field, sent by the Chat Completions worker as the response format.

OpenAI takes no mapping in a strict schema, and instructor, from 1.18, asks for a strict one in its `JSON_SCHEMA` mode
unless it is told `strict=False`, which it also passes on to pydantic. The worker is driven through the real instructor
loop over the real SDK client, on a stubbed transport. instructor 1.17 sends the same request whatever `strict` is, so
the argument the worker gives it is asserted as well as the request.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel

from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker
from tests.helpers.completion_stop import make_text_llm_job
from tests.helpers.structured_transport import HttpClients, StubTransport, make_openai_completions_worker

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


class _Prices(BaseModel):
    prices: dict[str, Decimal]


class _Attributes(BaseModel):
    attributes: dict[str, Any]


class _Shelf(BaseModel):
    count: int
    labels: dict[str, str]


class _Box(BaseModel):
    count: int


def _answer(*, message: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "chatcmpl_test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", **message}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _schema_answer(arguments: dict[str, Any]) -> dict[str, Any]:
    return _answer(message={"content": json.dumps(arguments)})


def _tool_answer(arguments: dict[str, Any]) -> dict[str, Any]:
    function = {"name": _Shelf.__name__, "arguments": json.dumps(arguments)}
    return _answer(message={"content": None, "tool_calls": [{"id": "call_test", "type": "function", "function": function}]})


async def _generate(
    mocker: MockerFixture, *, schema: type[BaseModel], structure_method: StructureMethod, transport: StubTransport
) -> tuple[BaseModel, dict[str, Any]]:
    """The object generated, and the arguments the worker gave instructor."""
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = 2
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        worker = make_openai_completions_worker(mocker, structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
        assert isinstance(worker, OpenAICompletionsLLMWorker)
        create = mocker.spy(worker.instructor_for_objects.chat.completions, "create_with_completion")
        generated = await worker._gen_object(llm_job=llm_job, schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
    return generated, dict(create.call_args.kwargs)


@pytest.mark.asyncio(loop_scope="class")
class TestOpenAIMappingStructuredRequest:
    @pytest.mark.parametrize(
        ("expected", "arguments", "mapping_field"),
        [
            (_Prices(prices={"widget": Decimal("10.5")}), {"prices": {"widget": "10.5"}}, "prices"),
            (_Attributes(attributes={"size": 2, "tags": ["a"]}), {"attributes": {"size": 2, "tags": ["a"]}}, "attributes"),
            (JSONContent(json_obj={"colour": "red"}), {"json_obj": {"colour": "red"}}, "json_obj"),
        ],
    )
    async def test_a_mapping_is_sent_in_a_schema_that_is_not_strict(
        self, mocker: MockerFixture, expected: BaseModel, arguments: dict[str, Any], mapping_field: str
    ) -> None:
        schema = type(expected)
        transport = StubTransport(make_answer=lambda _body: _schema_answer(arguments))

        generated, instructor_kwargs = await _generate(
            mocker, schema=schema, structure_method=StructureMethod.INSTRUCTOR_OPENROUTER_STRUCTURED_OUTPUTS, transport=transport
        )

        assert instructor_kwargs["strict"] is False
        assert len(transport.bodies) == 1
        sent = transport.bodies[0]["response_format"]["json_schema"]
        assert not sent.get("strict")
        assert "additionalProperties" in json.dumps(sent["schema"]["properties"][mapping_field])
        assert isinstance(generated, schema)
        assert generated.model_dump() == expected.model_dump()

    @pytest.mark.parametrize(
        ("schema", "valid"),
        [(_Shelf, {"count": 2, "labels": {"colour": "red"}}), (_Box, {"count": 2})],
    )
    async def test_the_answer_is_still_validated_strictly(self, mocker: MockerFixture, schema: type[BaseModel], valid: dict[str, Any]) -> None:
        remaining = iter([valid | {"count": "2"}, valid])
        transport = StubTransport(make_answer=lambda _body: _schema_answer(next(remaining)))

        generated, _ = await _generate(
            mocker, schema=schema, structure_method=StructureMethod.INSTRUCTOR_OPENROUTER_STRUCTURED_OUTPUTS, transport=transport
        )

        assert len(transport.bodies) == 2
        assert generated.model_dump() == valid

    async def test_the_tool_mode_is_left_to_instructor(self, mocker: MockerFixture) -> None:
        valid = {"count": 2, "labels": {"colour": "red"}}
        remaining = iter([valid | {"count": "2"}, valid])
        transport = StubTransport(make_answer=lambda _body: _tool_answer(next(remaining)))

        generated, instructor_kwargs = await _generate(
            mocker, schema=_Shelf, structure_method=StructureMethod.INSTRUCTOR_OPENAI_TOOLS, transport=transport
        )

        assert "strict" not in instructor_kwargs
        assert len(transport.bodies) == 2
        assert generated.model_dump() == valid
