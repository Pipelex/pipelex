"""The Google and OpenAI workers send only a reasoning level the model accepts, clamping the one the effort maps to.

The fixtures mirror the levels the providers' APIs accepted when they were probed on 2026-11-30: Gemini 4 Carbon and
Argon take `low`, `medium` and `high`; Gemini 4 Hydrogen and Neon add `xhigh`; Gemini 3.8 Flash refuses `minimal` and
`xhigh`; `gpt-6.2-astra` and `gpt-6.2-sol` take `low` to `max` and refuse `none` and `minimal`. A model that declares no
`reasoning_levels` is held to its provider's `default_reasoning_levels`, which keeps every effort sending what it sent
before levels were declared per model. The provider configs are read from the shipped `pipelex/pipelex.toml`, so the
shipped maps and defaults are what these tests check.
"""

import pytest

from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker
from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker
from tests.helpers.reasoning_levels import GPT_6_2_LEVELS, completions_effort, make_llm_spec, responses_effort


@pytest.mark.usefixtures("shipped_openai_config")
class TestOpenAIReasoningLevels:
    @pytest.mark.parametrize(
        ("reasoning_levels", "effort", "expected_effort"),
        [
            # gpt-6.2-astra and gpt-6.2-sol: low to max
            pytest.param(GPT_6_2_LEVELS, ReasoningEffort.NONE, "low", id="gpt_6_2_none_goes_up_to_low"),
            pytest.param(GPT_6_2_LEVELS, ReasoningEffort.MINIMAL, "low", id="gpt_6_2_minimal_goes_up_to_low"),
            pytest.param(GPT_6_2_LEVELS, ReasoningEffort.MEDIUM, "medium", id="gpt_6_2_medium"),
            pytest.param(GPT_6_2_LEVELS, ReasoningEffort.XHIGH, "xhigh", id="gpt_6_2_xhigh"),
            pytest.param(GPT_6_2_LEVELS, ReasoningEffort.MAX, "max", id="gpt_6_2_max"),
            # A model taking up to xhigh only
            pytest.param(["none", "low", "medium", "high", "xhigh"], ReasoningEffort.MAX, "xhigh", id="max_goes_down_to_xhigh"),
            pytest.param(["none", "low", "medium", "high", "xhigh"], ReasoningEffort.MINIMAL, "low", id="a_skipped_minimal_goes_up_to_low"),
        ],
    )
    def test_both_apis_send_a_level_the_model_accepts(self, reasoning_levels: list[str], effort: ReasoningEffort, expected_effort: str) -> None:
        inference_model = make_llm_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=reasoning_levels)
        assert responses_effort(inference_model=inference_model, effort=effort) == expected_effort
        assert completions_effort(inference_model=inference_model, effort=effort) == expected_effort

    @pytest.mark.parametrize(
        ("effort", "expected_effort"),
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
    def test_a_model_declaring_no_levels_sends_what_it_always_sent(self, effort: ReasoningEffort, expected_effort: str) -> None:
        inference_model = make_llm_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=None)
        assert responses_effort(inference_model=inference_model, effort=effort) == expected_effort
        assert completions_effort(inference_model=inference_model, effort=effort) == expected_effort

    def test_the_load_time_checks_pass_a_clamped_effort(self) -> None:
        """`none` on gpt-6.2 is not refused: it is sent as `low`, so neither API's check refuses the setting."""
        inference_model = make_llm_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=GPT_6_2_LEVELS)
        job_params = LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.NONE)
        OpenAIResponsesLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=True)
        OpenAICompletionsLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=True)
