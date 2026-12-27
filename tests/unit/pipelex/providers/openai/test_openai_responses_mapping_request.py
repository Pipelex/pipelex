"""A structured output holding a mapping, in the request the OpenAI Responses worker sends and in the answer it accepts.

OpenAI refuses a strict `text.format` whose schema holds a mapping, and instructor writes it strict. The worker is driven
through the real instructor loop over the real SDK client, on a stubbed transport, so what is asserted is the body of
the HTTP request: it is what would change if an instructor release stopped sending what the worker's handler wrote.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel

from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.core.stuffs.json_content import JSONContent
from tests.helpers.completion_stop import make_text_llm_job
from tests.helpers.instructor_test_utils import DummySchema
from tests.helpers.openai_responses_request import function_call_response
from tests.helpers.structured_transport import HttpClients, StubTransport, make_openai_responses_worker

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


class _Labels(BaseModel):
    labels: dict[str, str]


class _Prices(BaseModel):
    prices: dict[str, Decimal]


class _Counts(BaseModel):
    counts: dict[str, int]


async def _generate(mocker: MockerFixture, *, schema: type[BaseModel], answers: list[dict[str, Any]]) -> tuple[BaseModel, list[dict[str, Any]]]:
    """The object generated from the answers, given one per request, and the bodies of the requests sent."""
    remaining = iter(answers)
    transport = StubTransport(
        make_answer=lambda _body: function_call_response(name=schema.__name__, arguments=next(remaining)).model_dump(mode="json")
    )
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = len(answers)
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        http_clients = HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client)
        worker = make_openai_responses_worker(mocker, StructureMethod.INSTRUCTOR_OPENAI_RESPONSES_TOOLS, http_clients)
        generated = await worker._gen_object(llm_job=llm_job, schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
    return generated, transport.bodies


@pytest.mark.asyncio(loop_scope="class")
class TestOpenAIResponsesMappingRequest:
    @pytest.mark.parametrize(
        ("answer", "expected"),
        [
            pytest.param({"labels": {"red": "rouge"}}, _Labels(labels={"red": "rouge"}), id="text-values"),
            pytest.param({"prices": {"pear": "2.50"}}, _Prices(prices={"pear": Decimal("2.50")}), id="decimal-values"),
            pytest.param({"json_obj": {"city": "Paris", "tags": ["river"]}}, JSONContent(json_obj={"city": "Paris", "tags": ["river"]}), id="json"),
            pytest.param({"text": "answer"}, DummySchema(text="answer"), id="no-mapping"),
        ],
    )
    async def test_the_text_format_is_not_strict_and_the_tool_is_left_to_openai(
        self, mocker: MockerFixture, answer: dict[str, Any], expected: BaseModel
    ) -> None:
        generated, bodies = await _generate(mocker, schema=type(expected), answers=[answer])

        assert isinstance(generated, type(expected))
        assert generated.model_dump() == expected.model_dump()
        assert len(bodies) == 1
        assert bodies[0]["text"]["format"]["strict"] is False
        # Without a `strict` of its own, the tool is made strict by OpenAI whenever its schema allows it
        assert "strict" not in bodies[0]["tools"][0]

    async def test_a_mapping_value_of_another_type_is_asked_again(self, mocker: MockerFixture) -> None:
        generated, bodies = await _generate(mocker, schema=_Counts, answers=[{"counts": {"pear": "2"}}, {"counts": {"pear": 2}}])

        assert generated.model_dump() == {"counts": {"pear": 2}}
        assert [body["text"]["format"]["strict"] for body in bodies] == [False, False]
