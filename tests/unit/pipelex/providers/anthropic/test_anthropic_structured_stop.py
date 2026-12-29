"""A structured answer Claude refused, or that filled its context window, ends the generation as what it is.

instructor reads either as an answer that fails the schema, and would ask again until its attempts are spent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from anthropic.types import TextBlock, ToolUseBlock, Usage
from mthds.protocol.problem.registry import CoreCode
from pydantic import create_model

from pipelex.cogt.exceptions import (
    CompletionOutputKind,
    CompletionTruncationLimit,
    LLMCompletionError,
    LLMCompletionRefusedError,
    LLMCompletionTruncatedError,
)
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.errors.problem import ProblemView
from pipelex.language.contract_facts import ContractFactKey
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkPlace
from tests.helpers.anthropic_structured_request import make_message, make_structured_worker, tool_call_message
from tests.helpers.completion_stop import STOP_TEST_PIPE_CODE, make_text_llm_job
from tests.helpers.instructor_test_utils import DummySchema
from tests.helpers.recording_work_policy import recording_work_policy

if TYPE_CHECKING:
    from anthropic.types import ContentBlock, Message
    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.llm_job import LLMJob

_PARTIAL_TEXT = "I cannot discuss the zebra clause."
_MAX_ATTEMPTS = 3


def _stopped_message(stop_reason: str, *content: ContentBlock) -> Message:
    # model_copy does not validate, so a stop value the SDK's type does not list yet can be set as the API sends it
    return make_message(*content).model_copy(update={"stop_reason": stop_reason})


def _structured_job() -> LLMJob:
    """A real job, whose pipe and token usage the errors name, allowed several attempts."""
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = _MAX_ATTEMPTS
    return llm_job


def _tool_call(**tool_input: str) -> ToolUseBlock:
    return ToolUseBlock(type="tool_use", id="toolu_test", name="DummySchema", input=dict(tool_input))


@pytest.mark.asyncio(loop_scope="class")
class TestAnthropicStructuredStop:
    @pytest.mark.parametrize("structure_method", [StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS, StructureMethod.INSTRUCTOR_ANTHROPIC_REASONING_TOOLS])
    @pytest.mark.parametrize(
        "content",
        [
            [],
            [TextBlock(type="text", text=_PARTIAL_TEXT)],
            [_tool_call()],
            [_tool_call(text=_PARTIAL_TEXT)],
        ],
        ids=["empty", "text only", "unfinished call", "call that satisfies the schema"],
    )
    async def test_a_refusal_is_raised_without_asking_again(
        self, mocker: MockerFixture, structure_method: StructureMethod, content: list[ContentBlock]
    ) -> None:
        refused = _stopped_message("refusal", *content)
        worker, create = make_structured_worker(mocker, structure_method=structure_method, responses=[refused] * _MAX_ATTEMPTS)
        llm_job = _structured_job()

        with pytest.raises(LLMCompletionRefusedError) as exc_info:
            await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        error = exc_info.value
        assert create.await_count == 1
        assert error.to_problem(view=ProblemView.OPERATOR).code == CoreCode.MODEL_CONTENT_REFUSED
        assert error.stop_reason == "refusal"
        assert error.output_kind == CompletionOutputKind.STRUCTURED
        assert f"the structured output of pipe '{STOP_TEST_PIPE_CODE}'" in error.message
        assert _PARTIAL_TEXT not in error.message

    @pytest.mark.builds_problems_without_required_params(
        reason="a context-window stop signal carries neither the prompt's size nor the window's, the counts of model.context_exceeded"
    )
    async def test_a_filled_context_window_is_raised_without_asking_again(self, mocker: MockerFixture) -> None:
        cut = _stopped_message("model_context_window_exceeded", _tool_call())
        worker, create = make_structured_worker(mocker, structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS, responses=[cut] * _MAX_ATTEMPTS)
        llm_job = _structured_job()

        with pytest.raises(LLMCompletionTruncatedError) as exc_info:
            await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        error = exc_info.value
        assert create.await_count == 1
        assert error.to_problem(view=ProblemView.OPERATOR).code == CoreCode.MODEL_CONTEXT_EXCEEDED
        assert error.truncation_limit == CompletionTruncationLimit.CONTEXT_WINDOW
        assert error.output_tokens == 1
        assert error.output_kind == CompletionOutputKind.STRUCTURED

    @pytest.mark.builds_problems_without_required_params(
        reason="a context-window stop signal carries neither the prompt's size nor the window's, the counts of model.context_exceeded"
    )
    @pytest.mark.parametrize(
        ("stop_reason", "expected_limit", "expected_code"),
        [
            ("model_context_window_exceeded", CompletionTruncationLimit.CONTEXT_WINDOW, CoreCode.MODEL_CONTEXT_EXCEEDED),
            ("max_tokens", CompletionTruncationLimit.MAX_TOKENS, CoreCode.MODEL_OUTPUT_TRUNCATED),
        ],
        ids=["model_context_window_exceeded", "max_tokens"],
    )
    @pytest.mark.parametrize("tool_input", [{}, {"text": "answer"}], ids=["unfinished call", "call that satisfies the schema"])
    async def test_a_cut_re_ask_names_its_own_output_tokens(
        self,
        mocker: MockerFixture,
        stop_reason: str,
        expected_limit: CompletionTruncationLimit,
        expected_code: CoreCode,
        tool_input: dict[str, str],
    ) -> None:
        """The error names the tokens of the answer that was cut, while the job's report holds what every attempt spent."""
        invalid = make_message(_tool_call()).model_copy(update={"usage": Usage(input_tokens=10, output_tokens=1000)})
        cut = _stopped_message(stop_reason, _tool_call(**tool_input)).model_copy(update={"usage": Usage(input_tokens=10, output_tokens=7)})
        worker, create = make_structured_worker(
            mocker, structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS, responses=[invalid, cut, tool_call_message()]
        )
        llm_job = _structured_job()

        with pytest.raises(LLMCompletionTruncatedError) as exc_info:
            await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert create.await_count == 2
        assert exc_info.value.to_problem(view=ProblemView.OPERATOR).code == expected_code
        assert exc_info.value.truncation_limit == expected_limit
        assert exc_info.value.output_tokens == 7
        assert exc_info.value.output_kind == CompletionOutputKind.STRUCTURED
        assert llm_job.job_report.llm_tokens_usage is not None
        assert llm_job.job_report.llm_tokens_usage.nb_tokens_by_category[TokenCategory.OUTPUT] == 1007

    @pytest.mark.parametrize("stop_reason", ["model_context_window_exceeded", "max_tokens"])
    async def test_a_cut_re_ask_that_reports_no_usage_names_no_token_count(self, mocker: MockerFixture, stop_reason: str) -> None:
        """The tokens of the answers before it, which the job's report sums, are not those of the answer that was cut."""
        invalid = make_message(_tool_call()).model_copy(update={"usage": Usage(input_tokens=10, output_tokens=1000)})
        cut = _stopped_message(stop_reason, _tool_call(text="answer")).model_copy(update={"usage": None})
        worker, create = make_structured_worker(
            mocker, structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS, responses=[invalid, cut, tool_call_message()]
        )

        with pytest.raises(LLMCompletionTruncatedError) as exc_info:
            await worker._gen_object(llm_job=_structured_job(), schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert create.await_count == 2
        assert exc_info.value.output_tokens is None
        assert "1000" not in exc_info.value.message

    async def test_an_answer_failing_the_schema_is_still_asked_again(self, mocker: MockerFixture) -> None:
        worker, create = make_structured_worker(
            mocker,
            structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS,
            responses=[make_message(_tool_call()), tool_call_message()],
        )
        llm_job = _structured_job()

        result = await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert result.text == "answer"
        assert create.await_count == 2

    async def test_a_text_the_work_policy_refuses_to_search_is_the_refusal_of_the_policy(self, mocker: MockerFixture) -> None:
        constrained_text = constrained_annotation(annotation=str, facts={ContractFactKey.PATTERN: "^[a-z]+$"})
        schema = create_model(DummySchema.__name__, text=(constrained_text, ...))
        worker, create = make_structured_worker(
            mocker, structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS, responses=[tool_call_message()] * _MAX_ATTEMPTS
        )
        # The job is prepared already, and the stand-in for the model has no price to prepare it with
        mocker.patch.object(worker, "_before_job")
        mocker.patch.object(worker, "check_request")
        mocker.patch.object(worker, "reporting_delegate", None, create=True)

        with recording_work_policy(limits={WorkPlace.PATTERN_SEARCH: 1}), pytest.raises(WorkRefusedError):
            await worker.gen_object(llm_job=_structured_job(), schema=schema)

        assert create.await_count == 1

    async def test_a_refusal_of_a_re_ask_is_raised_as_the_refusal(self, mocker: MockerFixture) -> None:
        worker, create = make_structured_worker(
            mocker,
            structure_method=StructureMethod.INSTRUCTOR_ANTHROPIC_TOOLS,
            responses=[make_message(_tool_call()), _stopped_message("refusal"), tool_call_message()],
        )
        llm_job = _structured_job()

        with pytest.raises(LLMCompletionError) as exc_info:
            await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert isinstance(exc_info.value, LLMCompletionRefusedError)
        assert create.await_count == 2
