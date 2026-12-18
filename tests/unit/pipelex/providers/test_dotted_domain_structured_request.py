"""The names a provider receives when a structured output's concept is declared in a dotted domain, or is named at length.

instructor sends the name of the output class as the name of the tool, or of the response format, and the providers
refuse a name holding anything but ASCII letters, digits, underscores and dashes, with an HTTP 400. The output class is
the one the library generates when it loads a bundle, and each worker's structured call is driven through a real
instructor client over the provider's real SDK client, whose transport is a ``MockTransport``, so what is asserted is
the body of the HTTP request. The Mistral SDK sends through ``httpx2``, the other SDKs here through ``httpx``. The stub
answers each request with a 400, except where the answer is under test too.

The providers also limit the length of that name, so a longer one is sent shortened (``provider_schema_name``), while the
answer the worker returns is still one of the concept's own class.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic
from google import genai
from google.genai import types as genai_types
from instructor import from_anthropic, from_genai, from_mistral, from_openai
from mistralai.client import Mistral
from openai import AsyncOpenAI
from pydantic import BaseModel, create_model

from pipelex.cogt.content_generation.llm_generate import make_object_list_schema
from pipelex.cogt.exceptions import LLMCompletionError
from pipelex.cogt.llm.provider_schema_name import MAX_PROVIDER_SCHEMA_NAME_LENGTH, provider_schema_name
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_required_concept
from pipelex.runtime_hub import get_class_registry
from tests.helpers import (
    anthropic_structured_request,
    google_structured_request,
    mistral_request,
    openai_completions_request,
    openai_responses_request,
)
from tests.helpers.instructor_test_utils import make_llm_job

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract

# The strictest of the providers' character sets for the name of a tool or of a schema.
_ACCEPTED_NAME = re.compile(r"^[a-zA-Z0-9_-]+$")
# Every spelling of the two concepts' class names in a request, whatever it is embedded in: a name, a `$ref`, a prompt.
_CLASS_NAME_IN_REQUEST = re.compile(r"[^\s\"'`\\/#]*__(?:Result|Clause)")

_REFUSAL_BODY = {"error": {"message": "stubbed refusal", "type": "invalid_request_error"}}

_RESULT_CLASS_NAME = "legal_tools_Contract_review__Result"
_CLAUSE_CLASS_NAME = "legal_tools_Contract_review__Clause"

_BUNDLE = """
domain      = "legal_tools.contract_review"
description = "A structured output with a nested concept, in a dotted domain"

[concept.Clause]
description = "One clause of a contract"

[concept.Clause.structure]
title = { type = "text", description = "The title of the clause", required = true }

[concept.Result]
description = "The review of a contract"

[concept.Result.structure]
main_clause = { type = "concept", concept_ref = "legal_tools.contract_review.Clause", description = "The main clause", required = true }
"""

# A domain long enough for a concept's class name to reach the limit: its class names open with the domain's own part.
_LONG_DOMAIN = "legal_tools.contract_review_of_supplier_agreements"
_LONG_DOMAIN_CLASS_PREFIX = "legal_tools_Contract_review_of_supplier_agreements__"
# The class name of the first is exactly at the limit, the others are over it and differ only past the limit.
_CODE_AT_LIMIT = "Agreements12"
_CODE_OVER_LIMIT = "AgreementsWithTheirAppendix"
_CODE_OVER_LIMIT_SIBLING = "AgreementsWithTheirAnnexes"
_LONG_NAME_CODES = [_CODE_AT_LIMIT, _CODE_OVER_LIMIT, _CODE_OVER_LIMIT_SIBLING]

_LONG_NAMES_BUNDLE = f"""
domain      = "{_LONG_DOMAIN}"
description = "Structured outputs whose class names are at the length limit and over it"

[concept.ClauseOfTheAgreements]
description = "One clause of a contract"

[concept.ClauseOfTheAgreements.structure]
title = {{ type = "text", description = "The title of the clause", required = true }}
""" + "".join(
    f"""
[concept.{code}]
description = "The review of a contract"

[concept.{code}.structure]
main_clause = {{ type = "concept", concept_ref = "{_LONG_DOMAIN}.ClauseOfTheAgreements", description = "The main clause", required = true }}
"""
    for code in _LONG_NAME_CODES
)

_ANSWER = {"main_clause": {"title": "Rent"}}


class _HttpClients(NamedTuple):
    """The same stubbed transport behind a client of each HTTP library the SDKs send through."""

    httpx_client: httpx.AsyncClient
    httpx2_client: httpx2.AsyncClient


class _StubTransport:
    """Records the JSON body of each request and answers it with `make_answer`, or with a 400, which ends a call at once."""

    def __init__(self, *, make_answer: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.make_answer = make_answer

    def handle_httpx(self, request: httpx.Request) -> httpx.Response:
        status_code, answer = self._answer(request.content)
        return httpx.Response(status_code=status_code, json=answer, request=request)

    def handle_httpx2(self, request: httpx2.Request) -> httpx2.Response:
        status_code, answer = self._answer(request.content)
        return httpx2.Response(status_code=status_code, json=answer, request=request)

    def make_httpx_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle_httpx))

    def make_httpx2_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle_httpx2))

    def _answer(self, content: bytes) -> tuple[int, dict[str, Any]]:
        body = cast("dict[str, Any]", json.loads(content))
        self.bodies.append(body)
        if self.make_answer is None:
            return 400, _REFUSAL_BODY
        return 200, self.make_answer(body)


def _openai_responses_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: _HttpClients) -> LLMWorkerAbstract:
    worker, _ = openai_responses_request.make_worker(
        mocker, thinking_mode=ThinkingMode.NONE, response=openai_responses_request.function_call_response()
    )
    sdk_client = AsyncOpenAI(api_key="test-key", max_retries=0, http_client=http_clients.httpx_client)
    worker.instructor_for_objects = from_openai(client=sdk_client, mode=structure_method.as_instructor_mode())
    return worker


def _openai_completions_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: _HttpClients) -> LLMWorkerAbstract:
    worker, _ = openai_completions_request.make_worker(
        mocker, thinking_mode=ThinkingMode.NONE, response=openai_completions_request.tool_call_completion()
    )
    sdk_client = AsyncOpenAI(api_key="test-key", max_retries=0, http_client=http_clients.httpx_client)
    worker.instructor_for_objects = from_openai(client=sdk_client, mode=structure_method.as_instructor_mode())
    return worker


def _anthropic_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: _HttpClients) -> LLMWorkerAbstract:
    worker, _ = anthropic_structured_request.make_structured_worker(mocker, structure_method=structure_method)
    sdk_client = AsyncAnthropic(api_key="test-key", max_retries=0, http_client=http_clients.httpx_client)
    worker.instructor_for_objects = from_anthropic(client=sdk_client, mode=structure_method.as_instructor_mode())
    return worker


def _mistral_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: _HttpClients) -> LLMWorkerAbstract:
    worker, _ = mistral_request.make_worker(
        mocker, thinking_mode=ThinkingMode.NONE, response=mistral_request.tool_call_response(), structure_method=structure_method
    )
    sdk_client = Mistral(api_key="test-key", async_client=http_clients.httpx2_client)
    worker.instructor_for_objects = from_mistral(client=sdk_client, mode=structure_method.as_instructor_mode(), use_async=True)
    return worker


def _google_worker(mocker: MockerFixture, structure_method: StructureMethod, http_clients: _HttpClients) -> LLMWorkerAbstract:
    # The shape of the helper's own answer is never used: the instructor client is replaced below
    worker = google_structured_request.make_structured_worker(mocker, structure_method=structure_method, captured={})
    sdk_client = genai.Client(api_key="test-key", http_options=genai_types.HttpOptions(httpx_async_client=http_clients.httpx_client))
    worker.instructor_for_objects = from_genai(client=sdk_client, mode=structure_method.as_instructor_mode(), use_async=True)
    return worker


def _openai_responses_answer(*, tool_name: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    assert tool_name
    response = openai_responses_request.function_call_response(name=tool_name, arguments=payload)
    return response.model_dump(mode="json")


def _chat_completion_answer(*, tool_name: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    """The answer of the Chat Completions API, and of Mistral's, which has its shape."""
    arguments = json.dumps(payload)
    message: dict[str, Any] = {"role": "assistant", "content": arguments}
    if tool_name:
        tool_call = {"id": "call_test", "type": "function", "function": {"name": tool_name, "arguments": arguments}}
        message = {"role": "assistant", "content": None, "tool_calls": [tool_call]}
    return {
        "id": "chatcmpl_test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "finish_reason": "tool_calls" if tool_name else "stop", "message": message}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _anthropic_answer(*, tool_name: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "test-model",
        "content": [{"type": "tool_use", "id": "toolu_test", "name": tool_name, "input": payload}],
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def _google_answer(*, tool_name: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    part: dict[str, Any] = {"functionCall": {"name": tool_name, "args": payload}} if tool_name else {"text": json.dumps(payload)}
    return {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}]}


class _StructuredMode(NamedTuple):
    """One way a worker hands the output class to its provider, and where the class's name sits in the request."""

    make_worker: Callable[[MockerFixture, StructureMethod, _HttpClients], LLMWorkerAbstract]
    structure_method: StructureMethod
    # Writes the provider's answer: a call to the named tool, or the JSON alone when the method calls no tool
    make_answer: Callable[..., dict[str, Any]]
    # The paths to the output class's name; none when the method sends the schema without naming it
    name_paths: list[list[str | int]]
    # Whether the request carries the schema as JSON Schema, whose nested concepts are keyed by class name under `$defs`
    has_defs: bool = True
    calls_tool: bool = True


_STRUCTURED_MODES = [
    pytest.param(
        _StructuredMode(
            make_worker=_openai_responses_worker,
            structure_method=StructureMethod.INSTRUCTOR_OPENAI_RESPONSES_TOOLS,
            make_answer=_openai_responses_answer,
            name_paths=[["tools", 0, "name"], ["tool_choice", "name"], ["text", "format", "name"]],
        ),
        id="openai-responses-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_openai_completions_worker,
            structure_method=StructureMethod.INSTRUCTOR_OPENAI_TOOLS,
            make_answer=_chat_completion_answer,
            name_paths=[["tools", 0, "function", "name"], ["tool_choice", "function", "name"]],
        ),
        id="openai-completions-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_openai_completions_worker,
            structure_method=StructureMethod.INSTRUCTOR_OPENROUTER_STRUCTURED_OUTPUTS,
            make_answer=_chat_completion_answer,
            name_paths=[["response_format", "json_schema", "name"]],
            calls_tool=False,
        ),
        id="openai-completions-json-schema",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_openai_completions_worker,
            structure_method=StructureMethod.INSTRUCTOR_JSON,
            make_answer=_chat_completion_answer,
            name_paths=[],
            has_defs=False,
            calls_tool=False,
        ),
        id="openai-completions-json",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_anthropic_worker,
            structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS,
            make_answer=_anthropic_answer,
            name_paths=[["tools", 0, "name"], ["tool_choice", "name"]],
        ),
        id="anthropic-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_anthropic_worker,
            structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_REASONING_TOOLS,
            make_answer=_anthropic_answer,
            name_paths=[["tools", 0, "name"]],
        ),
        id="anthropic-reasoning-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_mistral_worker,
            structure_method=StructureMethod.INSTRUCTOR_MISTRAL_TOOLS,
            make_answer=_chat_completion_answer,
            name_paths=[["tools", 0, "function", "name"]],
        ),
        id="mistral-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_mistral_worker,
            structure_method=StructureMethod.INSTRUCTOR_MISTRAL_STRUCTURED_OUTPUTS,
            make_answer=_chat_completion_answer,
            name_paths=[["response_format", "json_schema", "name"]],
            calls_tool=False,
        ),
        id="mistral-structured-outputs",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_google_worker,
            structure_method=StructureMethod.INSTRUCTOR_GENAI_TOOLS,
            make_answer=_google_answer,
            name_paths=[["tools", 0, "functionDeclarations", 0, "name"]],
            has_defs=False,
        ),
        id="google-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_google_worker,
            structure_method=StructureMethod.INSTRUCTOR_GENAI_STRUCTURED_OUTPUTS,
            make_answer=_google_answer,
            name_paths=[],
            has_defs=False,
            calls_tool=False,
        ),
        id="google-structured-outputs",
    ),
]


def _value_at(*, body: dict[str, Any], path: list[str | int]) -> Any:
    value: Any = body
    for step in path:
        value = value[step]
    return value


def _defs_keys(node: Any) -> set[str]:
    """The keys of every `$defs` of a request, at any depth."""
    keys: set[str] = set()
    if isinstance(node, dict):
        mapping = cast("dict[str, Any]", node)
        keys.update(cast("dict[str, Any]", mapping.get("$defs") or {}))
        for value in mapping.values():
            keys |= _defs_keys(value)
    elif isinstance(node, list):
        for item in cast("list[Any]", node):
            keys |= _defs_keys(item)
    return keys


@pytest.mark.asyncio(loop_scope="class")
class TestDottedDomainStructuredRequest:
    @pytest.fixture(scope="class")
    def loaded_library(self, tmp_path_factory: pytest.TempPathFactory, load_test_library: Callable[[list[Path]], None]) -> None:
        """Both bundles in one library: a second load would replace the first, whose concepts the other tests read."""
        library_dirs: list[Path] = []
        for dir_name, bundle in (("dotted_domain", _BUNDLE), ("long_names", _LONG_NAMES_BUNDLE)):
            library_dir = tmp_path_factory.mktemp(dir_name)
            (library_dir / "bundle.mthds").write_text(bundle, encoding="utf-8")
            library_dirs.append(library_dir)
        load_test_library(library_dirs)

    @pytest.fixture(scope="class")
    def result_class(self, loaded_library: None) -> type[BaseModel]:  # ruff: ignore[unused-method-argument]
        """The class the library generates for a concept of a dotted domain, holding another concept of that domain."""
        concept = get_required_concept("legal_tools.contract_review.Result")
        return get_class_registry().get_required_subclass(name=concept.structure_class_name, base_class=BaseModel)

    @pytest.fixture(scope="class")
    def long_name_classes(self, loaded_library: None) -> dict[str, type[BaseModel]]:  # ruff: ignore[unused-method-argument]
        """The classes the library generates, by concept code, under names at the length limit and over it."""
        classes: dict[str, type[BaseModel]] = {}
        for code in _LONG_NAME_CODES:
            class_name = get_required_concept(f"{_LONG_DOMAIN}.{code}").structure_class_name
            assert class_name == f"{_LONG_DOMAIN_CLASS_PREFIX}{code}"
            classes[code] = get_class_registry().get_required_subclass(name=class_name, base_class=BaseModel)
        return classes

    @pytest.mark.parametrize("is_list", [False, True], ids=["single", "list"])
    @pytest.mark.parametrize("structured_mode", _STRUCTURED_MODES)
    async def test_every_name_sent_is_one_the_providers_accept(
        self, mocker: MockerFixture, result_class: type[BaseModel], structured_mode: _StructuredMode, is_list: bool
    ) -> None:
        schema = make_object_list_schema(item_class=result_class, item_class_name=result_class.__name__) if is_list else result_class
        expected_name = f"ListOf{_RESULT_CLASS_NAME}" if is_list else _RESULT_CLASS_NAME
        llm_job = make_llm_job(mocker)
        llm_job.job_params.seed = None
        transport = _StubTransport()

        async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
            http_clients = _HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client)
            worker = structured_mode.make_worker(mocker, structured_mode.structure_method, http_clients)
            with pytest.raises(LLMCompletionError):
                await worker._gen_object(llm_job=llm_job, schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert len(transport.bodies) == 1
        body = transport.bodies[0]
        assert _ACCEPTED_NAME.fullmatch(expected_name)
        for name_path in structured_mode.name_paths:
            assert _value_at(body=body, path=name_path) == expected_name, name_path

        defs_keys = _defs_keys(body)
        expected_defs_keys = {_RESULT_CLASS_NAME, _CLAUSE_CLASS_NAME} if is_list else {_CLAUSE_CLASS_NAME}
        assert defs_keys == (expected_defs_keys if structured_mode.has_defs else set())
        assert all(_ACCEPTED_NAME.fullmatch(defs_key) for defs_key in defs_keys)

        class_names_sent = cast("list[str]", _CLASS_NAME_IN_REQUEST.findall(json.dumps(body, ensure_ascii=False)))
        assert class_names_sent
        assert all(_ACCEPTED_NAME.fullmatch(class_name_sent) for class_name_sent in class_names_sent), class_names_sent

    async def _generate(
        self,
        mocker: MockerFixture,
        *,
        structured_mode: _StructuredMode,
        schema: type[BaseModel],
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], BaseModel]:
        """The request a worker sends for `schema`, and what it returns when the provider answers `payload` to it."""

        def make_answer(body: dict[str, Any]) -> dict[str, Any]:
            # A provider calls the tool under the very name the request gave it
            tool_name = _value_at(body=body, path=structured_mode.name_paths[0]) if structured_mode.calls_tool else None
            return structured_mode.make_answer(tool_name=tool_name, payload=payload)

        llm_job = make_llm_job(mocker)
        llm_job.job_params.seed = None
        transport = _StubTransport(make_answer=make_answer)
        async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
            http_clients = _HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client)
            worker = structured_mode.make_worker(mocker, structured_mode.structure_method, http_clients)
            answer = await worker._gen_object(llm_job=llm_job, schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        assert len(transport.bodies) == 1
        return transport.bodies[0], answer

    @pytest.mark.parametrize("structured_mode", _STRUCTURED_MODES)
    async def test_a_name_at_the_limit_is_sent_as_it_is(
        self, mocker: MockerFixture, long_name_classes: dict[str, type[BaseModel]], structured_mode: _StructuredMode
    ) -> None:
        schema = long_name_classes[_CODE_AT_LIMIT]
        assert len(schema.__name__) == MAX_PROVIDER_SCHEMA_NAME_LENGTH

        body, _ = await self._generate(mocker, structured_mode=structured_mode, schema=schema, payload=_ANSWER)

        for name_path in structured_mode.name_paths:
            assert _value_at(body=body, path=name_path) == schema.__name__, name_path

    @pytest.mark.parametrize("is_list", [False, True], ids=["single", "list"])
    @pytest.mark.parametrize("structured_mode", _STRUCTURED_MODES)
    async def test_a_name_over_the_limit_is_shortened_in_the_request_alone(
        self, mocker: MockerFixture, long_name_classes: dict[str, type[BaseModel]], structured_mode: _StructuredMode, is_list: bool
    ) -> None:
        sent_names: list[str] = []
        for code in (_CODE_OVER_LIMIT, _CODE_OVER_LIMIT_SIBLING):
            concept_class = long_name_classes[code]
            class_name = concept_class.__name__
            schema = make_object_list_schema(item_class=concept_class, item_class_name=class_name) if is_list else concept_class
            schema_name = schema.__name__
            json_schema = schema.model_json_schema()
            assert len(schema_name) > MAX_PROVIDER_SCHEMA_NAME_LENGTH
            payload = {"items": [_ANSWER]} if is_list else _ANSWER

            body, answer = await self._generate(mocker, structured_mode=structured_mode, schema=schema, payload=payload)

            sent_name = provider_schema_name(class_name=schema_name)
            assert len(sent_name) <= MAX_PROVIDER_SCHEMA_NAME_LENGTH
            assert _ACCEPTED_NAME.fullmatch(sent_name)
            for name_path in structured_mode.name_paths:
                assert _value_at(body=body, path=name_path) == sent_name, name_path
            sent_names.append(sent_name)

            # What the method receives is an answer of the concept's own class, under its own name
            assert isinstance(answer, schema)
            assert type(answer).__name__ == schema_name
            assert answer.model_dump() == schema.model_validate(payload).model_dump() == payload
            assert type(answer).model_json_schema()["title"] == json_schema["title"]
            # And the class itself is untouched
            assert schema.__name__ == schema_name
            assert schema.model_json_schema() == json_schema
            assert concept_class.__name__ == class_name
        assert len(set(sent_names)) == len(sent_names)

    @pytest.mark.parametrize("title", ["Commercial invoice", "T" * (MAX_PROVIDER_SCHEMA_NAME_LENGTH + 1)], ids=["with-a-space", "over-the-limit"])
    @pytest.mark.parametrize("structured_mode", _STRUCTURED_MODES)
    async def test_the_title_of_a_class_written_in_python_is_not_sent_as_its_name(
        self, mocker: MockerFixture, structured_mode: _StructuredMode, title: str
    ) -> None:
        schema = create_model("Invoice", __base__=StructuredContent, number=(str, ...))
        schema.model_config["title"] = title
        schema.model_rebuild(force=True)
        json_schema = schema.model_json_schema()
        assert json_schema["title"] == title

        body, answer = await self._generate(mocker, structured_mode=structured_mode, schema=schema, payload={"number": "F-1"})

        for name_path in structured_mode.name_paths:
            assert _value_at(body=body, path=name_path) == "Invoice", name_path
        assert isinstance(answer, schema)
        assert type(answer).__name__ == "Invoice"
        assert type(answer).model_json_schema() == json_schema == schema.model_json_schema()

    @pytest.mark.parametrize("structured_mode", _STRUCTURED_MODES)
    async def test_an_answer_under_a_shortened_name_is_transported_as_its_concepts_class(
        self, mocker: MockerFixture, long_name_classes: dict[str, type[BaseModel]], structured_mode: _StructuredMode
    ) -> None:
        schema = long_name_classes[_CODE_OVER_LIMIT]
        _, answer = await self._generate(mocker, structured_mode=structured_mode, schema=schema, payload=_ANSWER)

        dumps: list[dict[str, Any]] = []
        for item in (answer, schema.model_validate(_ANSWER)):
            stuff = StuffFactory.make_stuff(
                concept=get_required_concept(f"{_LONG_DOMAIN}.{_CODE_OVER_LIMIT}"),
                content=ListContent[StuffContent](items=[cast("StuffContent", item)]),
                name="agreements",
                code="agreements",
            )
            dumps.append(WorkingMemory(root={"agreements": stuff}).dump_for_transport())
        assert dumps[0] == dumps[1]
        assert dumps[0]["root"]["agreements"]["content"][0]["__pipelex_class__"] == schema.__name__
