from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest
from anthropic import APIConnectionError, AsyncAnthropic
from anthropic.types import ContentBlock, Message, TextBlock, ThinkingBlock, Usage
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCompletionError, LLMCompletionRefusedError, LLMCompletionTruncatedError
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.cogt.model_backends.constraints import ListedConstraint
from pipelex.errors.problem import ProblemView
from tests.helpers.anthropic_structured_request import make_text_worker
from tests.helpers.completion_stop import STOP_TEST_PARTIAL_TEXT, STOP_TEST_PIPE_CODE, make_text_llm_job

if TYPE_CHECKING:
    from anthropic.types import StopReason
    from pytest_mock import MockerFixture

# A streamed answer as far as its text: the message started, and part of its text arrived
_STREAM_UP_TO_THE_TEXT = (
    "event: message_start\n"
    'data: {"type":"message_start","message":{"id":"msg_test","type":"message","role":"assistant","content":[],'
    '"model":"claude-test","stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":120,"output_tokens":1}}}\n\n'
    "event: content_block_start\n"
    'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
    "event: content_block_delta\n"
    f'data: {{"type":"content_block_delta","index":0,"delta":{{"type":"text_delta","text":"{STOP_TEST_PARTIAL_TEXT}"}}}}\n\n'
)
# What ends a finished answer: the event that gives its stop reason, then the one that closes the message
_STREAM_ENDING = (
    'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    "event: message_delta\n"
    'data: {"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":null},"usage":{"output_tokens":7}}\n\n'
    'event: message_stop\ndata: {"type":"message_stop"}\n\n'
)


def _streaming_client(*, sse_body: str) -> AsyncAnthropic:
    """The real SDK over a transport answering every request with a stream that ends cleanly after `sse_body`."""

    def answer(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_body.encode())

    return AsyncAnthropic(api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))


def _final_message(*, stop_reason: StopReason, content: list[ContentBlock]) -> Message:
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model="claude-test",
        content=content,
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=Usage(input_tokens=120, output_tokens=4096),
    )


@pytest.mark.asyncio(loop_scope="class")
class TestAnthropicTextStop:
    @pytest.mark.parametrize(
        "content",
        [
            [TextBlock(type="text", text=STOP_TEST_PARTIAL_TEXT)],
            [],
            [ThinkingBlock(type="thinking", thinking="Weighing the clauses.", signature="sig")],
        ],
    )
    async def test_a_text_cut_at_max_tokens_raises_the_truncation(self, mocker: MockerFixture, content: list[ContentBlock]) -> None:
        """Partial text, no text, and only thinking with no text all stop on max_tokens and raise the truncation."""
        worker, _ = make_text_worker(mocker, final_message=_final_message(stop_reason="max_tokens", content=content))

        with pytest.raises(LLMCompletionTruncatedError) as exc_info:
            await worker._gen_text(llm_job=make_text_llm_job())  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        error = exc_info.value
        assert error.stop_reason == "max_tokens"
        assert error.pipe_code == STOP_TEST_PIPE_CODE
        assert error.max_tokens == 4096
        assert error.output_tokens == 4096
        assert STOP_TEST_PARTIAL_TEXT not in error.message

    async def test_a_refusal_raises_the_refusal(self, mocker: MockerFixture) -> None:
        final_message = _final_message(stop_reason="refusal", content=[TextBlock(type="text", text=STOP_TEST_PARTIAL_TEXT)])
        worker, _ = make_text_worker(mocker, final_message=final_message)

        with pytest.raises(LLMCompletionRefusedError) as exc_info:
            await worker._gen_text(llm_job=make_text_llm_job())  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.stop_reason == "refusal"

    @pytest.mark.parametrize(
        ("listed_constraints", "advice"),
        [([], "disable thinking"), ([ListedConstraint.THINKING_CANNOT_BE_DISABLED], "lower the reasoning effort")],
    )
    async def test_an_answer_with_no_text_advises_what_the_model_allows(
        self, mocker: MockerFixture, listed_constraints: list[ListedConstraint], advice: str
    ) -> None:
        worker, _ = make_text_worker(mocker, final_message=_final_message(stop_reason="end_turn", content=[]))
        worker.inference_model.listed_constraints = listed_constraints

        with pytest.raises(LLMCompletionError) as exc_info:
            await worker._gen_text(llm_job=make_text_llm_job())  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert exc_info.value.user_action is not None
        assert exc_info.value.user_action.detail.endswith(f"raise max_tokens, or {advice}")

    async def test_a_stream_that_ends_without_a_stop_reason_fails_as_a_lost_connection(self, mocker: MockerFixture) -> None:
        """The SDK hands back the partial message of a stream that ended early: it is an unfinished answer, repeated within the run."""
        worker, _ = make_text_worker(mocker, final_message=_final_message(stop_reason="end_turn", content=[]))
        worker.anthropic_async_client = _streaming_client(sse_body=_STREAM_UP_TO_THE_TEXT)

        with pytest.raises(LLMCompletionError) as exc_info:
            await worker._gen_text(llm_job=make_text_llm_job())  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        error = exc_info.value
        assert error.error_category is InferenceErrorCategory.TRANSIENT
        assert error.error_category.is_retryable
        # `gen_text`, which `_gen_text` is called without here, names the provider the code's sentence speaks of
        error.fill_model_and_provider(model_handle="claude-test", backend_name="anthropic")
        assert error.to_problem(view=ProblemView.OPERATOR).code == CoreCode.PROVIDER_UNAVAILABLE
        assert error.user_action is not None
        assert error.user_action.kind is UserActionKind.WAIT_AND_RETRY
        assert isinstance(error.__cause__, APIConnectionError)
        assert "stop reason" in error.message
        assert STOP_TEST_PARTIAL_TEXT not in error.message

    async def test_a_stream_that_gives_its_stop_reason_is_returned(self, mocker: MockerFixture) -> None:
        worker, _ = make_text_worker(mocker, final_message=_final_message(stop_reason="end_turn", content=[]))
        worker.anthropic_async_client = _streaming_client(sse_body=_STREAM_UP_TO_THE_TEXT + _STREAM_ENDING)

        text = await worker._gen_text(llm_job=make_text_llm_job())  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert text == STOP_TEST_PARTIAL_TEXT.strip()
