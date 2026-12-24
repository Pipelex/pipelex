"""The temperature the Anthropic worker's text call sends.

A temperature is sent unless thinking is on, or the model lists `temperature_unsupported`, whose provider
refuses one. The text call streams, so the SDK client's ``messages.stream`` is replaced by one that records its
arguments and hands back a final message.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from anthropic import Omit
from anthropic.types import TextBlock

from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from tests.helpers.anthropic_structured_request import make_message, make_text_worker
from tests.helpers.completion_stop import STOP_TEST_PARTIAL_TEXT
from tests.helpers.instructor_test_utils import make_llm_job

if TYPE_CHECKING:
    from unittest.mock import MagicMock

    from pytest_mock import MockerFixture


_ANSWER = make_message(TextBlock(type="text", text=STOP_TEST_PARTIAL_TEXT)).model_copy(update={"stop_reason": "end_turn"})


def _sent_request(stream: MagicMock) -> dict[str, Any]:
    stream.assert_called_once()
    return dict(stream.call_args.kwargs)


@pytest.mark.asyncio(loop_scope="class")
class TestAnthropicTextRequest:
    async def test_without_thinking_the_temperature_is_sent(self, mocker: MockerFixture) -> None:
        worker, stream = make_text_worker(mocker, final_message=_ANSWER)

        result = await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert result == STOP_TEST_PARTIAL_TEXT
        assert _sent_request(stream)["temperature"] == 0.5

    async def test_thinking_drops_the_temperature(self, mocker: MockerFixture) -> None:
        worker, stream = make_text_worker(mocker, final_message=_ANSWER, thinking_mode=ThinkingMode.ADAPTIVE)
        llm_job = make_llm_job(mocker)
        llm_job.job_params.reasoning_effort = ReasoningEffort.HIGH

        await worker._gen_text(llm_job=llm_job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        request = _sent_request(stream)
        assert request["thinking"] == {"type": "adaptive"}
        assert isinstance(request["temperature"], Omit)

    async def test_a_model_refusing_temperature_omits_it_without_thinking(self, mocker: MockerFixture) -> None:
        worker, stream = make_text_worker(mocker, final_message=_ANSWER, accepts_temperature=False)

        await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert isinstance(_sent_request(stream)["temperature"], Omit)
