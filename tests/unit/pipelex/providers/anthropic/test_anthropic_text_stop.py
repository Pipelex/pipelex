from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from anthropic.types import ContentBlock, Message, TextBlock, ThinkingBlock, Usage

from pipelex.cogt.exceptions import LLMCompletionError, LLMCompletionRefusedError, LLMCompletionTruncatedError
from pipelex.cogt.model_backends.constraints import ListedConstraint
from tests.helpers.anthropic_structured_request import make_text_worker
from tests.helpers.completion_stop import STOP_TEST_PARTIAL_TEXT, STOP_TEST_PIPE_CODE, make_text_llm_job

if TYPE_CHECKING:
    from anthropic.types import StopReason
    from pytest_mock import MockerFixture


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
