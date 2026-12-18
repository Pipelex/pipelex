"""The names a provider receives when a structured output's concept is declared in a dotted domain.

instructor sends the name of the output class as the name of the tool, or of the response format, and the providers
refuse a name holding anything but ASCII letters, digits, underscores and dashes, with an HTTP 400. The output class is
the one the library generates when it loads a bundle, and each worker's structured call is driven through a real
instructor client over the provider's real SDK client, whose transport is a ``MockTransport``, so what is asserted is
the body of the HTTP request. The Mistral SDK sends through ``httpx2``, the other SDKs here through ``httpx``. Only the
request is under test, so the stub answers each one with a 400.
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
from pydantic import BaseModel

from pipelex.cogt.content_generation.llm_generate import make_object_list_schema
from pipelex.cogt.exceptions import LLMCompletionError
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.llm.thinking_mode import ThinkingMode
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


class _HttpClients(NamedTuple):
    """The same stubbed transport behind a client of each HTTP library the SDKs send through."""

    httpx_client: httpx.AsyncClient
    httpx2_client: httpx2.AsyncClient


class _RefusingTransport:
    """Records the JSON body of each request and answers it with a 400, the status that ends a call at once."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def handle_httpx(self, request: httpx.Request) -> httpx.Response:
        self._record(request.content)
        return httpx.Response(status_code=400, json=_REFUSAL_BODY, request=request)

    def handle_httpx2(self, request: httpx2.Request) -> httpx2.Response:
        self._record(request.content)
        return httpx2.Response(status_code=400, json=_REFUSAL_BODY, request=request)

    def make_httpx_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle_httpx))

    def make_httpx2_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle_httpx2))

    def _record(self, content: bytes) -> None:
        self.bodies.append(cast("dict[str, Any]", json.loads(content)))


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


class _StructuredMode(NamedTuple):
    """One way a worker hands the output class to its provider, and where the class's name sits in the request."""

    make_worker: Callable[[MockerFixture, StructureMethod, _HttpClients], LLMWorkerAbstract]
    structure_method: StructureMethod
    # The paths to the output class's name; none when the method sends the schema without naming it
    name_paths: list[list[str | int]]
    # Whether the request carries the schema as JSON Schema, whose nested concepts are keyed by class name under `$defs`
    has_defs: bool = True


_STRUCTURED_MODES = [
    pytest.param(
        _StructuredMode(
            make_worker=_openai_responses_worker,
            structure_method=StructureMethod.INSTRUCTOR_OPENAI_RESPONSES_TOOLS,
            name_paths=[["tools", 0, "name"], ["tool_choice", "name"], ["text", "format", "name"]],
        ),
        id="openai-responses-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_openai_completions_worker,
            structure_method=StructureMethod.INSTRUCTOR_OPENAI_TOOLS,
            name_paths=[["tools", 0, "function", "name"], ["tool_choice", "function", "name"]],
        ),
        id="openai-completions-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_openai_completions_worker,
            structure_method=StructureMethod.INSTRUCTOR_OPENROUTER_STRUCTURED_OUTPUTS,
            name_paths=[["response_format", "json_schema", "name"]],
        ),
        id="openai-completions-json-schema",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_openai_completions_worker,
            structure_method=StructureMethod.INSTRUCTOR_JSON,
            name_paths=[],
            has_defs=False,
        ),
        id="openai-completions-json",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_anthropic_worker,
            structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS,
            name_paths=[["tools", 0, "name"], ["tool_choice", "name"]],
        ),
        id="anthropic-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_anthropic_worker,
            structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_REASONING_TOOLS,
            name_paths=[["tools", 0, "name"]],
        ),
        id="anthropic-reasoning-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_mistral_worker,
            structure_method=StructureMethod.INSTRUCTOR_MISTRAL_TOOLS,
            name_paths=[["tools", 0, "function", "name"]],
        ),
        id="mistral-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_mistral_worker,
            structure_method=StructureMethod.INSTRUCTOR_MISTRAL_STRUCTURED_OUTPUTS,
            name_paths=[["response_format", "json_schema", "name"]],
        ),
        id="mistral-structured-outputs",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_google_worker,
            structure_method=StructureMethod.INSTRUCTOR_GENAI_TOOLS,
            name_paths=[["tools", 0, "functionDeclarations", 0, "name"]],
            has_defs=False,
        ),
        id="google-tools",
    ),
    pytest.param(
        _StructuredMode(
            make_worker=_google_worker,
            structure_method=StructureMethod.INSTRUCTOR_GENAI_STRUCTURED_OUTPUTS,
            name_paths=[],
            has_defs=False,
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
    def result_class(self, tmp_path_factory: pytest.TempPathFactory, load_test_library: Callable[[list[Path]], None]) -> type[BaseModel]:
        """The class the library generates for a concept of a dotted domain, holding another concept of that domain."""
        library_dir = tmp_path_factory.mktemp("dotted_domain")
        (library_dir / "bundle.mthds").write_text(_BUNDLE, encoding="utf-8")
        load_test_library([library_dir])
        concept = get_required_concept("legal_tools.contract_review.Result")
        return get_class_registry().get_required_subclass(name=concept.structure_class_name, base_class=BaseModel)

    @pytest.mark.parametrize("is_list", [False, True], ids=["single", "list"])
    @pytest.mark.parametrize("structured_mode", _STRUCTURED_MODES)
    async def test_every_name_sent_is_one_the_providers_accept(
        self, mocker: MockerFixture, result_class: type[BaseModel], structured_mode: _StructuredMode, is_list: bool
    ) -> None:
        schema = make_object_list_schema(item_class=result_class, item_class_name=result_class.__name__) if is_list else result_class
        expected_name = f"ListOf{_RESULT_CLASS_NAME}" if is_list else _RESULT_CLASS_NAME
        llm_job = make_llm_job(mocker)
        llm_job.job_params.seed = None
        transport = _RefusingTransport()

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
