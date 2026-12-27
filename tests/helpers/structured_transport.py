"""Each LLM worker's structured call, over the real instructor client and the real SDK client, on a stubbed transport.

The Mistral SDK sends through ``httpx2``, the other SDKs here through ``httpx``, so the stub answers both.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import httpx
import httpx2
from anthropic import AsyncAnthropic
from google import genai
from google.genai import types as genai_types
from instructor import from_anthropic, from_genai, from_mistral, from_openai
from mistralai.client import Mistral
from openai import AsyncOpenAI

from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker
from tests.helpers import (
    anthropic_structured_request,
    google_structured_request,
    mistral_request,
    openai_completions_request,
    openai_responses_request,
)
from tests.helpers.completion_stop import make_text_llm_job

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel
    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract

_BAD_REQUEST_BODY = {"error": {"message": "stubbed refusal", "type": "invalid_request_error"}}


class HttpClients(NamedTuple):
    """The same stubbed transport behind a client of each HTTP library the SDKs send through."""

    httpx_client: httpx.AsyncClient
    httpx2_client: httpx2.AsyncClient


class StubTransport:
    """Records the JSON body of each request and answers it with `make_answer`, or with a 400, which ends a call at once.

    A `make_answer` returning None drops the connection instead of answering.
    """

    def __init__(self, *, make_answer: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.make_answer = make_answer

    def handle_httpx(self, request: httpx.Request) -> httpx.Response:
        status_code, answer = self._answer(request.content)
        if answer is None:
            msg = "stubbed connection failure"
            raise httpx.ConnectError(msg)
        return httpx.Response(status_code=status_code, json=answer, request=request)

    def handle_httpx2(self, request: httpx2.Request) -> httpx2.Response:
        status_code, answer = self._answer(request.content)
        if answer is None:
            msg = "stubbed connection failure"
            raise httpx2.ConnectError(msg)
        return httpx2.Response(status_code=status_code, json=answer, request=request)

    def make_httpx_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle_httpx))

    def make_httpx2_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle_httpx2))

    def _answer(self, content: bytes) -> tuple[int, dict[str, Any] | None]:
        body = cast("dict[str, Any]", json.loads(content))
        self.bodies.append(body)
        if self.make_answer is None:
            return 400, _BAD_REQUEST_BODY
        return 200, self.make_answer(body)


def make_openai_responses_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: HttpClients) -> LLMWorkerAbstract:
    prepared, _ = openai_responses_request.make_worker(
        mocker,
        thinking_mode=ThinkingMode.NONE,
        response=openai_responses_request.function_call_response(),
        structure_method=structure_method,
    )
    sdk_client = AsyncOpenAI(api_key="test-key", max_retries=0, http_client=http_clients.httpx_client)
    return OpenAIResponsesLLMWorker(
        openai_responses_factory=prepared.openai_responses_factory, sdk_instance=sdk_client, inference_model=prepared.inference_model
    )


def make_openai_completions_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: HttpClients) -> LLMWorkerAbstract:
    worker, _ = openai_completions_request.make_worker(
        mocker, thinking_mode=ThinkingMode.NONE, response=openai_completions_request.tool_call_completion()
    )
    sdk_client = AsyncOpenAI(api_key="test-key", max_retries=0, http_client=http_clients.httpx_client)
    worker.instructor_for_objects = from_openai(client=sdk_client, mode=structure_method.as_instructor_mode())
    return worker


def make_anthropic_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: HttpClients) -> LLMWorkerAbstract:
    worker, _ = anthropic_structured_request.make_structured_worker(mocker, structure_method=structure_method)
    sdk_client = AsyncAnthropic(api_key="test-key", max_retries=0, http_client=http_clients.httpx_client)
    worker.instructor_for_objects = from_anthropic(client=sdk_client, mode=structure_method.as_instructor_mode())
    return worker


def make_mistral_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: HttpClients) -> LLMWorkerAbstract:
    worker, _ = mistral_request.make_worker(
        mocker, thinking_mode=ThinkingMode.NONE, response=mistral_request.tool_call_response(), structure_method=structure_method
    )
    sdk_client = Mistral(api_key="test-key", async_client=http_clients.httpx2_client)
    worker.instructor_for_objects = from_mistral(client=sdk_client, mode=structure_method.as_instructor_mode(), use_async=True)
    return worker


def make_google_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: HttpClients) -> LLMWorkerAbstract:
    # The shape of the helper's own answer is never used: the instructor client is replaced below
    worker = google_structured_request.make_structured_worker(mocker, structure_method=structure_method, captured={})
    sdk_client = genai.Client(api_key="test-key", http_options=genai_types.HttpOptions(httpx_async_client=http_clients.httpx_client))
    worker.instructor_for_objects = from_genai(client=sdk_client, mode=structure_method.as_instructor_mode(), use_async=True)
    return worker


async def generate_with_google_over_http(
    mocker: MockerFixture,
    *,
    structure_method: StructureMethod,
    schema: type[BaseModel],
    answers: list[dict[str, Any]],
    sent_name: str | None = None,
) -> tuple[BaseModel, list[dict[str, Any]]]:
    """The object the Google worker generates from the answers, given one per request, and the bodies of the requests sent.

    `sent_name` is the name the class is sent under, when it is not its own.
    """
    remaining = iter(answers)
    transport = StubTransport(
        make_answer=lambda _body: google_structured_request.make_response(
            structure_method=structure_method, schema_name=sent_name or schema.__name__, payload=next(remaining)
        ).model_dump(mode="json", by_alias=True, exclude_none=True)
    )
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = len(answers)
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        worker = make_google_worker(mocker, structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
        generated = await worker._gen_object(llm_job=llm_job, schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
    return generated, transport.bodies


def google_schema_in_body(*, body: dict[str, Any], structure_method: StructureMethod) -> tuple[Any, Any]:
    """What the body of a Google request states in the older schema field and in the newer one."""
    match structure_method:
        case StructureMethod.INSTRUCTOR_GENAI_TOOLS:
            declaration = body["tools"][0]["functionDeclarations"][0]
            # The SDK writes this one under its Python name, which the API reads as well as the camel-case one
            return declaration.get("parameters"), declaration.get("parametersJsonSchema") or declaration.get("parameters_json_schema")
        case _:
            generation_config = body["generationConfig"]
            return generation_config.get("responseSchema"), generation_config.get("responseJsonSchema")
