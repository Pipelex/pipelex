import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import LLMCapabilityError
from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker

_OPENAI_LEVEL_MAP: dict[str, str] = {
    "none": "none",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "xhigh",
}


def _make_worker(mocker: MockerFixture, thinking_mode: ThinkingMode) -> OpenAICompletionsLLMWorker:
    """Create a minimal OpenAICompletionsLLMWorker with a mocked inference_model."""
    worker = object.__new__(OpenAICompletionsLLMWorker)
    mock_model = mocker.MagicMock()
    mock_model.thinking_mode = thinking_mode
    mock_model.desc = "test-model"
    mock_model.reasoning_levels = None
    worker.inference_model = mock_model
    return worker


def _mock_config(mocker: MockerFixture) -> None:
    """Mock get_config() to return an openai_config with the effort_to_level_map."""
    from pipelex.providers.openai.openai_config import OpenAIConfig, OpenAIReasoningLevel  # ruff: ignore[import-outside-top-level]

    openai_config = OpenAIConfig(
        effort_to_level_map=_OPENAI_LEVEL_MAP,
        default_reasoning_levels=[
            OpenAIReasoningLevel.NONE,
            OpenAIReasoningLevel.MINIMAL,
            OpenAIReasoningLevel.LOW,
            OpenAIReasoningLevel.MEDIUM,
            OpenAIReasoningLevel.HIGH,
            OpenAIReasoningLevel.XHIGH,
        ],
    )
    mocker.patch(
        "pipelex.providers.openai.openai_completions_llm_worker.get_config",
        return_value=mocker.MagicMock(
            inference=mocker.MagicMock(
                llm=mocker.MagicMock(
                    openai=openai_config,
                ),
            ),
        ),
    )


class TestOpenAICompletionsReasoning:
    """Tests for _resolve_reasoning_effort on OpenAICompletionsLLMWorker."""

    @pytest.mark.parametrize(
        ("effort", "expected_openai_effort"),
        [
            (ReasoningEffort.NONE, "none"),
            (ReasoningEffort.MINIMAL, "minimal"),
            (ReasoningEffort.LOW, "low"),
            (ReasoningEffort.MEDIUM, "medium"),
            (ReasoningEffort.HIGH, "high"),
            (ReasoningEffort.XHIGH, "xhigh"),
            (ReasoningEffort.MAX, "xhigh"),
        ],
    )
    def test_reasoning_effort_maps_correctly(
        self,
        mocker: MockerFixture,
        effort: ReasoningEffort,
        expected_openai_effort: str,
    ):
        """Each ReasoningEffort value maps to the correct OpenAI effort string."""
        worker = _make_worker(mocker, thinking_mode=ThinkingMode.MANUAL)
        _mock_config(mocker)
        job_params = LLMJobParams(temperature=0.5, reasoning_effort=effort)
        result = worker._resolve_reasoning_effort(inference_model=worker.inference_model, job_params=job_params)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        assert result == expected_openai_effort

    @pytest.mark.parametrize(
        ("thinking_mode", "job_params", "expected_message"),
        [
            pytest.param(ThinkingMode.MANUAL, LLMJobParams(temperature=0.5, reasoning_budget=4096), "reasoning_budget", id="budget_manual"),
            pytest.param(ThinkingMode.NONE, LLMJobParams(temperature=0.5, reasoning_budget=4096), "does not support reasoning", id="budget_none"),
            pytest.param(
                ThinkingMode.ADAPTIVE, LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.HIGH), "adaptive", id="effort_adaptive"
            ),
        ],
    )
    def test_a_reasoning_setting_the_thinking_mode_cannot_carry_is_refused(
        self, mocker: MockerFixture, thinking_mode: ThinkingMode, job_params: LLMJobParams, expected_message: str
    ):
        """OpenAI takes an effort and never a budget, and only on a model in manual mode; the refusal says which it is."""
        worker = _make_worker(mocker, thinking_mode=thinking_mode)
        with pytest.raises(LLMCapabilityError, match=expected_message):
            worker._resolve_reasoning_effort(inference_model=worker.inference_model, job_params=job_params)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
