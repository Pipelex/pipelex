"""A structured answer that was refused, filtered or cut ends the generation as what it is, on every worker but Anthropic's.

instructor reads most of these answers as ones that fail the schema, and would ask again until its attempts are spent, and
hands back one that happens to satisfy it. Each worker's structured call is driven through the real instructor loop over
the provider's real SDK client, on a stubbed transport, so what is read is the answer as the SDK parses it. The Anthropic
worker's stops are in `anthropic/test_anthropic_structured_stop.py`, and the cuts instructor reads itself in
`test_instructor_incomplete_output.py`. instructor also reads an incomplete Responses API answer and a Gemini
one cut at its limit, and raises for them: one test here raises as it does, without its loop.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

import pytest
from google.genai.types import GenerateContentResponse
from instructor.core import IncompleteOutputException
from mthds.protocol.problem.registry import CoreCode
from openai.types.responses import Response
from pydantic import create_model

from pipelex.base_exceptions import iter_traceback_chain
from pipelex.cogt.exceptions import (
    CompletionOutputKind,
    LLMCompletionError,
    LLMCompletionRefusedError,
    LLMCompletionTruncatedError,
)
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.language.contract_facts import ContractFactKey
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkPlace
from tests.helpers.completion_stop import STOP_TEST_PIPE_CODE, make_text_llm_job
from tests.helpers.instructor_test_utils import DummySchema
from tests.helpers.recording_work_policy import recording_work_policy
from tests.helpers.structured_transport import (
    HttpClients,
    StubTransport,
    make_google_worker,
    make_mistral_worker,
    make_openai_completions_worker,
    make_openai_responses_worker,
)
from tests.unit.pipelex.providers.google.cases import GeminiOutputTokensCases

if TYPE_CHECKING:
    from collections.abc import Callable

    from instructor.core import Hooks
    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.llm_job import LLMJob
    from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract

_MAX_ATTEMPTS = 3
_MAX_TOKENS = 64
_OUTPUT_TOKENS = 7

# What the model had written when it stopped: nothing, an output the stop left unfinished, or one that satisfies the schema
_NOTHING = None
_UNFINISHED = '{"text": "zebra'
_SATISFYING = '{"text": "zebra"}'
_INVALID = '{"wrong": "zebra"}'
_REFUSAL_TEXT = "I cannot discuss the zebra clause."


class _MakeAnswer(Protocol):
    """Writes a provider's answer holding `output`, as a tool call or as text, and stopped as told."""

    def __call__(self, *, output: str | None, calls_tool: bool, stop: str, refusal: str | None = None) -> dict[str, Any]: ...


def _chat_answer(*, output: str | None, calls_tool: bool, stop: str, refusal: str | None = None) -> dict[str, Any]:
    """An answer of the Chat Completions API, or of Mistral's, which has its shape."""
    message: dict[str, Any] = {"role": "assistant", "content": None if calls_tool else output or ""}
    if output and calls_tool:
        message["tool_calls"] = [{"id": "call_test", "type": "function", "function": {"name": "DummySchema", "arguments": output}}]
    if refusal:
        message["refusal"] = refusal
    return {
        "id": "chatcmpl_test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "finish_reason": stop, "message": message}],
        "usage": {"prompt_tokens": 1, "completion_tokens": _OUTPUT_TOKENS, "total_tokens": 1 + _OUTPUT_TOKENS},
    }


def _responses_answer(*, output: str | None, calls_tool: bool, stop: str, refusal: str | None = None) -> dict[str, Any]:
    """An answer of the Responses API, completed, or incomplete for the reason `stop` gives."""
    assert calls_tool
    items: list[dict[str, Any]] = []
    if output:
        items.append({"type": "function_call", "id": "fc_test", "call_id": "call_test", "name": "DummySchema", "arguments": output})
    if refusal:
        content = [{"type": "refusal", "refusal": refusal}]
        items.append({"type": "message", "id": "msg_test", "role": "assistant", "status": "completed", "content": content})
    is_completed = stop == "completed"
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 0,
        "model": "test-model",
        "status": "completed" if is_completed else "incomplete",
        "incomplete_details": None if is_completed else {"reason": stop},
        "output": items,
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 1,
            "output_tokens": _OUTPUT_TOKENS,
            "total_tokens": 1 + _OUTPUT_TOKENS,
            "input_tokens_details": {"cached_tokens": 0},
            # Counted in `output_tokens` already, so an error that names more than those counts them twice
            "output_tokens_details": {"reasoning_tokens": 3},
        },
    }


def _gemini_answer(*, output: str | None, calls_tool: bool, stop: str, refusal: str | None = None) -> dict[str, Any]:
    """An answer of the Gemini API, whose tool call holds its arguments as an object: an unfinished one lacks its field."""
    assert refusal is None
    candidate: dict[str, Any] = {"finishReason": stop}
    if output:
        arguments: dict[str, Any] = {} if output == _UNFINISHED else json.loads(output)
        part: dict[str, Any] = {"functionCall": {"name": "DummySchema", "args": arguments}} if calls_tool else {"text": output}
        candidate["content"] = {"role": "model", "parts": [part]}
    return {"candidates": [candidate], "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": _OUTPUT_TOKENS}}


def _blocked_prompt_answer(*, output: str | None, calls_tool: bool, stop: str, refusal: str | None = None) -> dict[str, Any]:
    """The answer Gemini gives a prompt it blocked: no candidate, and the reason in the prompt's feedback."""
    del calls_tool
    assert output is None
    assert refusal is None
    return {"promptFeedback": {"blockReason": stop}, "usageMetadata": {"promptTokenCount": 1}}


class _Mode(NamedTuple):
    """One way a worker asks its provider for a structured output, and how that provider answers."""

    make_worker: Callable[[MockerFixture, StructureMethod, HttpClients], LLMWorkerAbstract]
    structure_method: StructureMethod
    make_answer: _MakeAnswer
    normal_stop: str
    refused_stop: str
    calls_tool: bool = True


class _Stop(NamedTuple):
    """One way an answer stops, what the model may have written by then, and how the error reads it."""

    stop: str
    outputs: tuple[str | None, ...]
    expected_code: CoreCode
    # The value the error names, when it is not the stop itself
    expected_stop_reason: str | None = None
    refusal: str | None = None
    # Writes the answer in place of the mode's own writer
    make_answer: _MakeAnswer | None = None


def _chat_mode(structure_method: StructureMethod, *, calls_tool: bool) -> _Mode:
    return _Mode(make_openai_completions_worker, structure_method, _chat_answer, "stop", "content_filter", calls_tool)


def _mistral_mode(structure_method: StructureMethod, *, calls_tool: bool) -> _Mode:
    return _Mode(make_mistral_worker, structure_method, _chat_answer, "stop", "content_filter", calls_tool)


def _gemini_mode(structure_method: StructureMethod, *, calls_tool: bool) -> _Mode:
    return _Mode(make_google_worker, structure_method, _gemini_answer, "STOP", "SAFETY", calls_tool)


_CHAT_MODES = {
    "chat-tools": _chat_mode(StructureMethod.INSTRUCTOR_OPENAI_TOOLS, calls_tool=True),
    "chat-json": _chat_mode(StructureMethod.INSTRUCTOR_JSON, calls_tool=False),
    "chat-json-schema": _chat_mode(StructureMethod.INSTRUCTOR_OPENROUTER_STRUCTURED_OUTPUTS, calls_tool=False),
}
_RESPONSES_MODES = {
    "responses-tools": _Mode(
        make_openai_responses_worker, StructureMethod.INSTRUCTOR_OPENAI_RESPONSES_TOOLS, _responses_answer, "completed", "content_filter"
    )
}
_MISTRAL_MODES = {
    "mistral-tools": _mistral_mode(StructureMethod.INSTRUCTOR_MISTRAL_TOOLS, calls_tool=True),
    "mistral-json-schema": _mistral_mode(StructureMethod.INSTRUCTOR_MISTRAL_STRUCTURED_OUTPUTS, calls_tool=False),
}
_GEMINI_MODES = {
    "gemini-json": _gemini_mode(StructureMethod.INSTRUCTOR_GENAI_STRUCTURED_OUTPUTS, calls_tool=False),
    "gemini-tools": _gemini_mode(StructureMethod.INSTRUCTOR_GENAI_TOOLS, calls_tool=True),
}

_REFUSED = CoreCode.MODEL_CONTENT_REFUSED
_TRUNCATED = CoreCode.MODEL_OUTPUT_TRUNCATED
_CONTEXT = CoreCode.MODEL_CONTEXT_EXCEEDED

# The modes of each worker, with the stops its provider, or a gateway passing another provider's value through it, can give
_STOPS_BY_WORKER: list[tuple[dict[str, _Mode], list[_Stop]]] = [
    (
        _CHAT_MODES,
        [
            _Stop("content_filter", (_NOTHING, _SATISFYING), _REFUSED),
            _Stop("refusal", (_NOTHING, _SATISFYING), _REFUSED),
            # OpenAI's own refusal comes in a field beside a normal stop, and wins over a cut
            _Stop("stop", (_NOTHING, _SATISFYING), _REFUSED, expected_stop_reason="refusal", refusal=_REFUSAL_TEXT),
            _Stop("length", (_NOTHING,), _REFUSED, expected_stop_reason="refusal", refusal=_REFUSAL_TEXT),
            _Stop("model_context_window_exceeded", (_UNFINISHED, _SATISFYING), _CONTEXT),
            _Stop("max_tokens", (_UNFINISHED, _SATISFYING), _TRUNCATED),
        ],
    ),
    (
        _RESPONSES_MODES,
        [
            _Stop("content_filter", (_NOTHING, _SATISFYING), _REFUSED),
            _Stop("completed", (_NOTHING, _SATISFYING), _REFUSED, expected_stop_reason="refusal", refusal=_REFUSAL_TEXT),
            _Stop("max_output_tokens", (_NOTHING, _UNFINISHED, _SATISFYING), _TRUNCATED),
        ],
    ),
    (
        _MISTRAL_MODES,
        [
            _Stop("model_length", (_NOTHING, _UNFINISHED, _SATISFYING), _CONTEXT),
            _Stop("content_filter", (_NOTHING,), _REFUSED),
        ],
    ),
    (
        _GEMINI_MODES,
        [
            _Stop("SAFETY", (_NOTHING, _SATISFYING), _REFUSED),
            _Stop("PROHIBITED_CONTENT", (_NOTHING,), _REFUSED, make_answer=_blocked_prompt_answer),
            _Stop("MAX_TOKENS", (_NOTHING, _UNFINISHED, _SATISFYING), _TRUNCATED),
            _Stop("PUP_LIMITED_DISABLED", (_NOTHING,), CoreCode.PROVIDER_CREDENTIAL_REFUSED),
        ],
    ),
]

_OUTPUT_IDS = {_NOTHING: "nothing", _UNFINISHED: "unfinished", _SATISFYING: "satisfying"}

_STOP_CASES = [
    pytest.param(
        mode,
        stop,
        output,
        id=f"{mode_id}-{stop.stop}{'-refusal-stated' if stop.refusal else ''}{'-prompt-blocked' if stop.make_answer else ''}-{_OUTPUT_IDS[output]}",
    )
    for modes, stops in _STOPS_BY_WORKER
    for mode_id, mode in modes.items()
    for stop in stops
    for output in stop.outputs
]

_MODES = [
    pytest.param(mode, id=mode_id) for modes in (_CHAT_MODES, _RESPONSES_MODES, _MISTRAL_MODES, _GEMINI_MODES) for mode_id, mode in modes.items()
]


# A Responses API message whose content is no list of parts
_MALFORMED_MESSAGE = {"type": "message", "id": "msg_test", "role": "assistant", "status": "incomplete", "content": 7}


def _structured_job() -> LLMJob:
    """A real job, whose pipe and token usage the errors name, allowed several attempts."""
    llm_job = make_text_llm_job(max_tokens=_MAX_TOKENS)
    llm_job.job_config.schema_reask_max_attempts = _MAX_ATTEMPTS
    return llm_job


async def _generate(mocker: MockerFixture, *, mode: _Mode, llm_job: LLMJob, transport: StubTransport) -> DummySchema:
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        worker = mode.make_worker(mocker, mode.structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
        return await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]


def _scripted_transport(answers: list[dict[str, Any] | None]) -> StubTransport:
    """Answers each request with the next answer, None dropping the connection."""
    remaining = iter(answers)
    return StubTransport(make_answer=lambda _body: next(remaining))


def _output_tokens_spent(llm_job: LLMJob) -> int:
    tokens_usage = llm_job.job_report.llm_tokens_usage
    assert tokens_usage is not None
    return tokens_usage.nb_tokens_by_category[TokenCategory.OUTPUT]


@pytest.mark.asyncio(loop_scope="class")
class TestStructuredStop:
    @pytest.mark.parametrize(("mode", "stop", "output"), _STOP_CASES)
    async def test_a_stopped_answer_is_raised_without_asking_again(self, mocker: MockerFixture, mode: _Mode, stop: _Stop, output: str | None) -> None:
        make_answer = stop.make_answer or mode.make_answer
        answer = make_answer(output=output, calls_tool=mode.calls_tool, stop=stop.stop, refusal=stop.refusal)
        transport = StubTransport(make_answer=lambda _body: answer)

        with pytest.raises(LLMCompletionError) as exc_info:
            await _generate(mocker, mode=mode, llm_job=_structured_job(), transport=transport)

        error = exc_info.value
        stop_reason = stop.expected_stop_reason or stop.stop
        assert len(transport.bodies) == 1
        assert error.resolve_error_code() == stop.expected_code
        assert f"stop reason '{stop_reason}'" in error.message
        # Neither what the model had written nor the words of its refusal
        assert "zebra" not in error.message
        if isinstance(error, LLMCompletionRefusedError | LLMCompletionTruncatedError):
            assert error.output_kind == CompletionOutputKind.STRUCTURED
            assert error.pipe_code == STOP_TEST_PIPE_CODE
            assert error.stop_reason == stop_reason
        if isinstance(error, LLMCompletionTruncatedError):
            assert error.max_tokens == _MAX_TOKENS
            assert error.output_tokens == _OUTPUT_TOKENS

    @pytest.mark.parametrize(
        ("mode_id", "stop", "expected_code"),
        [
            ("responses-tools", "max_output_tokens", _TRUNCATED),
            ("responses-tools", "content_filter", _REFUSED),
            ("gemini-json", "MAX_TOKENS", _TRUNCATED),
            ("gemini-tools", "MAX_TOKENS", _TRUNCATED),
        ],
    )
    async def test_a_stop_instructor_raises_for_itself_is_raised_as_what_it_is(
        self, mocker: MockerFixture, mode_id: str, stop: str, expected_code: CoreCode
    ) -> None:
        """Instructor raises its own exception for these answers, after its hooks have seen them."""
        mode = (_RESPONSES_MODES | _GEMINI_MODES)[mode_id]
        body = mode.make_answer(output=_UNFINISHED, calls_tool=mode.calls_tool, stop=stop)
        # Built without validation, as the OpenAI SDK builds an answer
        answer: Any = Response.construct(**body) if mode_id in _RESPONSES_MODES else GenerateContentResponse.model_validate(body)

        def raise_incomplete(*, hooks: Hooks, **_kwargs: Any) -> None:
            hooks.emit_completion_arguments()
            hooks.emit_completion_response(answer)
            raise IncompleteOutputException(last_completion=answer)

        instructor_client = mocker.MagicMock()
        instructor_client.responses.create_with_completion = mocker.AsyncMock(side_effect=raise_incomplete)
        instructor_client.chat.completions.create_with_completion = mocker.AsyncMock(side_effect=raise_incomplete)
        llm_job = _structured_job()
        transport = StubTransport()
        async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
            worker: Any = mode.make_worker(mocker, mode.structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
            worker.instructor_for_objects = instructor_client
            with pytest.raises(LLMCompletionError) as exc_info:
                await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]

        error = exc_info.value
        assert error.resolve_error_code() == expected_code
        assert isinstance(error, LLMCompletionRefusedError | LLMCompletionTruncatedError)
        assert error.output_kind == CompletionOutputKind.STRUCTURED
        assert error.pipe_code == STOP_TEST_PIPE_CODE
        assert error.stop_reason == stop
        if isinstance(error, LLMCompletionTruncatedError):
            assert error.max_tokens == _MAX_TOKENS
            assert error.output_tokens == _OUTPUT_TOKENS
        assert llm_job.job_report.attempt_count == 1
        assert _output_tokens_spent(llm_job) == _OUTPUT_TOKENS

    @pytest.mark.parametrize(
        ("malformed", "expected_stop_reason"),
        [
            ({"incomplete_details": {"reason": ["max_output_tokens"]}}, "incomplete"),
            (
                {"output": [*_responses_answer(output=_SATISFYING, calls_tool=True, stop="completed")["output"], _MALFORMED_MESSAGE]},
                "max_output_tokens",
            ),
            ({"output": 7}, "max_output_tokens"),
        ],
        ids=["reason is a list", "message content is a number", "output is a number"],
    )
    async def test_an_incomplete_answer_the_sdk_leaves_malformed_is_still_a_cut(
        self, mocker: MockerFixture, malformed: dict[str, Any], expected_stop_reason: str
    ) -> None:
        """The SDK hands over what it cannot validate, and instructor swallows what a hook raises, which would lose the stop."""
        answer = _responses_answer(output=_SATISFYING, calls_tool=True, stop="max_output_tokens") | malformed
        transport = StubTransport(make_answer=lambda _body: answer)

        with pytest.raises(LLMCompletionTruncatedError) as exc_info:
            await _generate(mocker, mode=_RESPONSES_MODES["responses-tools"], llm_job=_structured_job(), transport=transport)

        assert len(transport.bodies) == 1
        assert exc_info.value.stop_reason == expected_stop_reason

    @pytest.mark.parametrize(("usage", "expected_output_tokens"), GeminiOutputTokensCases.USAGE_CASES)
    async def test_a_gemini_cut_names_the_thinking_tokens_its_limit_held(
        self, mocker: MockerFixture, usage: dict[str, int], expected_output_tokens: int | None
    ) -> None:
        mode = _GEMINI_MODES["gemini-json"]
        answer = _gemini_answer(output=_UNFINISHED, calls_tool=False, stop="MAX_TOKENS") | {"usageMetadata": {"promptTokenCount": 1, **usage}}
        transport = StubTransport(make_answer=lambda _body: answer)
        llm_job = _structured_job()

        with pytest.raises(LLMCompletionTruncatedError) as exc_info:
            await _generate(mocker, mode=mode, llm_job=llm_job, transport=transport)

        assert exc_info.value.output_tokens == expected_output_tokens
        # The usage the job reports, and is priced on, still counts the two apart
        tokens_usage = llm_job.job_report.llm_tokens_usage
        assert tokens_usage is not None
        assert tokens_usage.nb_tokens_by_category.get(TokenCategory.OUTPUT, 0) == usage.get("candidatesTokenCount", 0)
        assert tokens_usage.nb_tokens_by_category.get(TokenCategory.OUTPUT_REASONING, 0) == usage.get("thoughtsTokenCount", 0)

    @pytest.mark.parametrize("mode", _MODES)
    async def test_a_refusal_of_a_re_ask_is_raised_with_the_usage_of_both_attempts(self, mocker: MockerFixture, mode: _Mode) -> None:
        invalid = mode.make_answer(output=_INVALID, calls_tool=mode.calls_tool, stop=mode.normal_stop)
        refused = mode.make_answer(output=_NOTHING, calls_tool=mode.calls_tool, stop=mode.refused_stop)
        transport = _scripted_transport([invalid, refused])
        llm_job = _structured_job()

        with pytest.raises(LLMCompletionRefusedError):
            await _generate(mocker, mode=mode, llm_job=llm_job, transport=transport)

        assert len(transport.bodies) == 2
        assert llm_job.job_report.attempt_count == 2
        assert _output_tokens_spent(llm_job) == 2 * _OUTPUT_TOKENS

    @pytest.mark.parametrize("mode", _MODES)
    async def test_an_answer_failing_the_schema_is_still_asked_again(self, mocker: MockerFixture, mode: _Mode) -> None:
        invalid = mode.make_answer(output=_INVALID, calls_tool=mode.calls_tool, stop=mode.normal_stop)
        valid = mode.make_answer(output=_SATISFYING, calls_tool=mode.calls_tool, stop=mode.normal_stop)
        transport = _scripted_transport([invalid, valid])

        result = await _generate(mocker, mode=mode, llm_job=_structured_job(), transport=transport)

        assert result.text == "zebra"
        assert len(transport.bodies) == 2

    @pytest.mark.parametrize("mode", _MODES)
    async def test_a_connection_lost_on_a_re_ask_is_reported_as_the_lost_connection(self, mocker: MockerFixture, mode: _Mode) -> None:
        invalid = mode.make_answer(output=_INVALID, calls_tool=mode.calls_tool, stop=mode.normal_stop)
        transport = _scripted_transport([invalid, None])

        with pytest.raises(LLMCompletionError) as exc_info:
            await _generate(mocker, mode=mode, llm_job=_structured_job(), transport=transport)

        assert len(transport.bodies) == 2
        assert exc_info.value.resolve_error_code() == CoreCode.PROVIDER_UNAVAILABLE

    @pytest.mark.parametrize("mode", _MODES)
    async def test_a_text_the_work_policy_refuses_to_search_is_the_refusal_of_the_policy(self, mocker: MockerFixture, mode: _Mode) -> None:
        """The answer is asked for once, its usage is read, and the refusal is not rendered as the provider's failure."""
        constrained_text = constrained_annotation(annotation=str, facts={ContractFactKey.PATTERN: "^[a-z]+$"})
        schema = create_model(DummySchema.__name__, text=(constrained_text, ...))
        answer = mode.make_answer(output=_SATISFYING, calls_tool=mode.calls_tool, stop=mode.normal_stop)
        transport = StubTransport(make_answer=lambda _body: answer)
        llm_job = _structured_job()

        async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
            worker = mode.make_worker(mocker, mode.structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
            # The job is prepared already, and the stand-in for the model has no price to prepare it with
            mocker.patch.object(worker, "_before_job")
            mocker.patch.object(worker, "reporting_delegate", None, create=True)
            with recording_work_policy(limits={WorkPlace.PATTERN_SEARCH: 1}), pytest.raises(WorkRefusedError) as exc_info:
                await worker.gen_object(llm_job=llm_job, schema=schema)

        assert len(transport.bodies) == 1
        assert _output_tokens_spent(llm_job) == _OUTPUT_TOKENS
        assert [type(error) for error in iter_traceback_chain(exc_info.value)] == [WorkRefusedError]
