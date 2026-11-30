"""The Google and OpenAI workers send only a reasoning level the model accepts, clamping the one the effort maps to.

The fixtures mirror the levels the providers' APIs accepted when they were probed on 2026-11-30: Gemini 4 Carbon and
Argon take `low`, `medium` and `high`; Gemini 4 Hydrogen and Neon add `xhigh`; Gemini 3.8 Flash refuses `minimal` and
`xhigh`; `gpt-6.2-astra` and `gpt-6.2-sol` take `low` to `max` and refuse `none` and `minimal`. A model that declares no
`reasoning_levels` is held to its provider's `default_reasoning_levels`, which for OpenAI leaves out `minimal`, since no
GPT model from 5.1 on accepts it; the gpt-5 models that do, on Portkey, declare their own levels. The provider configs
are read from the shipped `pipelex/pipelex.toml`, so the shipped maps and defaults are what these tests check.
"""

import tomllib
from typing import Any

import pytest

from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.kit.paths import get_kit_configs_dir
from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker
from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker
from tests.helpers.reasoning_levels import GPT_6_2_LEVELS, completions_effort, make_llm_spec, responses_effort

# The SDKs whose workers send a manual model an OpenAI reasoning effort, held to its `reasoning_levels`
OPENAI_EFFORT_SDKS = frozenset({"openai", "azure_openai", "openai_responses", "azure_openai_responses", "portkey_completions", "portkey_responses"})


def _kit_portkey_levels(*, model_name: str) -> list[str]:
    backend_text = (get_kit_configs_dir() / "inference" / "backends" / "portkey.toml").read_text(encoding="utf-8")
    model_table: dict[str, Any] = tomllib.loads(backend_text)[model_name]
    reasoning_levels: list[str] = model_table["valued_constraints"]["reasoning_levels"]
    return reasoning_levels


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
            (ReasoningEffort.MINIMAL, "low"),
            (ReasoningEffort.LOW, "low"),
            (ReasoningEffort.MEDIUM, "medium"),
            (ReasoningEffort.HIGH, "high"),
            (ReasoningEffort.XHIGH, "xhigh"),
            (ReasoningEffort.MAX, "xhigh"),
        ],
    )
    def test_a_model_declaring_no_levels_is_held_to_the_shipped_default(self, effort: ReasoningEffort, expected_effort: str) -> None:
        """The default leaves out `minimal`, which no GPT model from 5.1 on accepts, and `max`."""
        inference_model = make_llm_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=None)
        assert responses_effort(inference_model=inference_model, effort=effort) == expected_effort
        assert completions_effort(inference_model=inference_model, effort=effort) == expected_effort

    @pytest.mark.parametrize(
        ("model_name", "effort", "expected_effort"),
        [
            # The gpt-5 generation takes minimal to high and refuses none
            pytest.param("gpt-5", ReasoningEffort.MINIMAL, "minimal", id="gpt_5_keeps_minimal"),
            pytest.param("gpt-5-mini", ReasoningEffort.NONE, "minimal", id="gpt_5_mini_none_goes_up_to_minimal"),
            pytest.param("gpt-5-nano", ReasoningEffort.XHIGH, "high", id="gpt_5_nano_xhigh_goes_down_to_high"),
            # gpt-5.1 takes none to high and refuses minimal
            pytest.param("gpt-5.1", ReasoningEffort.NONE, "none", id="gpt_5_1_keeps_none"),
            pytest.param("gpt-5.1", ReasoningEffort.MINIMAL, "low", id="gpt_5_1_minimal_goes_up_to_low"),
            # o3 takes low to high only
            pytest.param("o3", ReasoningEffort.NONE, "low", id="o3_none_goes_up_to_low"),
        ],
    )
    def test_the_portkey_gpt_models_send_the_levels_openai_accepts_from_them(
        self, model_name: str, effort: ReasoningEffort, expected_effort: str
    ) -> None:
        inference_model = make_llm_spec(
            sdk="portkey_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=_kit_portkey_levels(model_name=model_name)
        )
        assert responses_effort(inference_model=inference_model, effort=effort) == expected_effort

    def test_every_kit_model_sent_an_openai_effort_declares_its_levels(self) -> None:
        """No shipped model relies on `default_reasoning_levels`, so a change to the default moves no shipped model."""
        undeclared: list[str] = []
        for backend_file in (get_kit_configs_dir() / "inference" / "backends").iterdir():
            if not backend_file.name.endswith(".toml"):
                continue
            backend: dict[str, Any] = tomllib.loads(backend_file.read_text(encoding="utf-8"))
            defaults: dict[str, Any] = backend.get("defaults", {})
            for model_name, model_table in backend.items():
                if model_name == "defaults" or model_table.get("model_type", defaults.get("model_type", "llm")) != "llm":
                    continue
                sdk = model_table.get("sdk", defaults.get("sdk"))
                thinking_mode = model_table.get("thinking_mode", defaults.get("thinking_mode"))
                valued_constraints = {**defaults.get("valued_constraints", {}), **model_table.get("valued_constraints", {})}
                if sdk in OPENAI_EFFORT_SDKS and thinking_mode == "manual" and "reasoning_levels" not in valued_constraints:
                    undeclared.append(f"{backend_file.name}: {model_name}")
        assert not undeclared, undeclared

    def test_the_load_time_checks_pass_a_clamped_effort(self) -> None:
        """`none` on gpt-6.2 is not refused: it is sent as `low`, so neither API's check refuses the setting."""
        inference_model = make_llm_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=GPT_6_2_LEVELS)
        job_params = LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.NONE)
        OpenAIResponsesLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=True)
        OpenAICompletionsLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=True)
