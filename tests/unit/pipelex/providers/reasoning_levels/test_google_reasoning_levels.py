"""The Google and OpenAI workers send only a reasoning level the model accepts, clamping the one the effort maps to.

The fixtures mirror the levels the providers' APIs accepted when they were probed on 2026-11-30: Gemini 4 Carbon and
Argon take `low`, `medium` and `high`; Gemini 4 Hydrogen and Neon add `xhigh`; Gemini 3.8 Flash refuses `minimal` and
`xhigh`; `gpt-6.2-astra` and `gpt-6.2-sol` take `low` to `max` and refuse `none` and `minimal`. A model that declares no
`reasoning_levels` is held to its provider's `default_reasoning_levels`, which keeps every effort sending what it sent
before levels were declared per model. The provider configs are read from the shipped `pipelex/pipelex.toml`, so the
shipped maps and defaults are what these tests check.
"""

import pytest
from google.genai import types as genai_types
from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import LLMCapabilityError, LLMConfigError
from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint
from pipelex.providers.google.google_config import GoogleConfig
from pipelex.providers.google.google_llm_worker import GoogleLLMWorker
from tests.helpers.reasoning_levels import (
    GEMINI_3_8_FLASH_LEVELS,
    GEMINI_4_CARBON_LEVELS,
    GEMINI_4_HYDROGEN_LEVELS,
    THINKING_LEVEL,
    google_thinking_level,
    make_llm_spec,
    shipped_llm_config,
)


@pytest.mark.usefixtures("shipped_google_config")
class TestGoogleReasoningLevels:
    @pytest.mark.parametrize(
        ("reasoning_levels", "effort", "expected_level"),
        [
            # Gemini 4 Carbon and Argon: no minimal, no xhigh
            pytest.param(GEMINI_4_CARBON_LEVELS, ReasoningEffort.MINIMAL, THINKING_LEVEL.LOW, id="carbon_minimal_goes_up_to_low"),
            pytest.param(GEMINI_4_CARBON_LEVELS, ReasoningEffort.LOW, THINKING_LEVEL.LOW, id="carbon_low"),
            pytest.param(GEMINI_4_CARBON_LEVELS, ReasoningEffort.HIGH, THINKING_LEVEL.HIGH, id="carbon_high"),
            pytest.param(GEMINI_4_CARBON_LEVELS, ReasoningEffort.XHIGH, THINKING_LEVEL.HIGH, id="carbon_xhigh_goes_down_to_high"),
            pytest.param(GEMINI_4_CARBON_LEVELS, ReasoningEffort.MAX, THINKING_LEVEL.HIGH, id="carbon_max_goes_down_to_high"),
            # Gemini 4 Hydrogen and Neon: no minimal, xhigh accepted
            pytest.param(GEMINI_4_HYDROGEN_LEVELS, ReasoningEffort.MINIMAL, THINKING_LEVEL.LOW, id="hydrogen_minimal_goes_up_to_low"),
            pytest.param(GEMINI_4_HYDROGEN_LEVELS, ReasoningEffort.XHIGH, THINKING_LEVEL.XHIGH, id="hydrogen_xhigh"),
            pytest.param(GEMINI_4_HYDROGEN_LEVELS, ReasoningEffort.MAX, THINKING_LEVEL.XHIGH, id="hydrogen_max_is_xhigh"),
            # Gemini 3.8 Flash: neither minimal nor xhigh
            pytest.param(GEMINI_3_8_FLASH_LEVELS, ReasoningEffort.MINIMAL, THINKING_LEVEL.LOW, id="flash_3_8_minimal_goes_up_to_low"),
            pytest.param(GEMINI_3_8_FLASH_LEVELS, ReasoningEffort.XHIGH, THINKING_LEVEL.HIGH, id="flash_3_8_xhigh_goes_down_to_high"),
        ],
    )
    def test_an_adaptive_model_gets_a_level_it_accepts(
        self, reasoning_levels: list[str], effort: ReasoningEffort, expected_level: genai_types.ThinkingLevel
    ) -> None:
        inference_model = make_llm_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=reasoning_levels)
        assert google_thinking_level(inference_model=inference_model, effort=effort) == expected_level

    @pytest.mark.parametrize(
        ("effort", "expected_level"),
        [
            (ReasoningEffort.MINIMAL, THINKING_LEVEL.MINIMAL),
            (ReasoningEffort.LOW, THINKING_LEVEL.LOW),
            (ReasoningEffort.MEDIUM, THINKING_LEVEL.MEDIUM),
            (ReasoningEffort.HIGH, THINKING_LEVEL.HIGH),
            (ReasoningEffort.XHIGH, THINKING_LEVEL.HIGH),
            (ReasoningEffort.MAX, THINKING_LEVEL.HIGH),
        ],
    )
    def test_a_model_declaring_no_levels_sends_what_it_always_sent(self, effort: ReasoningEffort, expected_level: genai_types.ThinkingLevel) -> None:
        inference_model = make_llm_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=None)
        assert google_thinking_level(inference_model=inference_model, effort=effort) == expected_level

    def test_effort_none_still_turns_thinking_off(self) -> None:
        inference_model = make_llm_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=GEMINI_4_CARBON_LEVELS)
        thinking_config = GoogleLLMWorker._build_thinking_config(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            inference_model=inference_model,
            job_params=LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.NONE),
            max_tokens=None,
        )
        assert thinking_config is not None
        assert thinking_config.thinking_budget == 0
        assert thinking_config.thinking_level is None

    def test_effort_none_is_still_refused_on_a_model_that_always_thinks(self) -> None:
        """Declared levels do not turn `none` into a level: Hydrogen and Neon keep refusing it through `thinking_cannot_be_disabled`."""
        inference_model = make_llm_spec(
            sdk="google",
            thinking_mode=ThinkingMode.ADAPTIVE,
            reasoning_levels=GEMINI_4_HYDROGEN_LEVELS,
            listed_constraints=[ListedConstraint.THINKING_CANNOT_BE_DISABLED],
        )
        with pytest.raises(LLMCapabilityError, match="cannot turn thinking off"):
            google_thinking_level(inference_model=inference_model, effort=ReasoningEffort.NONE)

    @pytest.mark.parametrize(("effort", "thinks"), [(ReasoningEffort.NONE, False), (ReasoningEffort.MAX, True)])
    def test_a_manual_model_decides_whether_it_thinks_from_the_map_alone(self, mocker: MockerFixture, effort: ReasoningEffort, thinks: bool) -> None:
        """A manual model's levels are never sent, so its declared levels play no part in whether it thinks."""
        google_config = GoogleConfig.model_validate(shipped_llm_config()["google"])
        llm_config = mocker.MagicMock(google=google_config, get_reasoning_budget=mocker.MagicMock(return_value=2048))
        mocker.patch(
            "pipelex.providers.google.google_llm_worker.get_config", return_value=mocker.MagicMock(inference=mocker.MagicMock(llm=llm_config))
        )
        inference_model = make_llm_spec(sdk="google", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=["high"])
        thinking_config = GoogleLLMWorker._build_thinking_config(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            inference_model=inference_model,
            job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
            max_tokens=None,
        )
        assert thinking_config is not None
        assert thinking_config.thinking_level is None
        assert (thinking_config.thinking_budget == 2048) is thinks

    def test_a_manual_model_thinks_on_its_budget_whatever_its_levels(self, mocker: MockerFixture) -> None:
        google_config = GoogleConfig.model_validate(shipped_llm_config()["google"])
        llm_config = mocker.MagicMock(google=google_config, get_reasoning_budget=mocker.MagicMock(return_value=1024))
        mocker.patch(
            "pipelex.providers.google.google_llm_worker.get_config", return_value=mocker.MagicMock(inference=mocker.MagicMock(llm=llm_config))
        )
        inference_model = make_llm_spec(sdk="google", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=GEMINI_4_CARBON_LEVELS)
        thinking_config = GoogleLLMWorker._build_thinking_config(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            inference_model=inference_model,
            job_params=LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.MINIMAL),
            max_tokens=None,
        )
        assert thinking_config is not None
        assert thinking_config.thinking_budget == 1024
        assert thinking_config.thinking_level is None

    @pytest.mark.parametrize("declared_level", ["none", "max"])
    def test_a_level_gemini_has_no_word_for_is_a_configuration_error(self, declared_level: str) -> None:
        inference_model = make_llm_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=["low", "high", declared_level])
        with pytest.raises(LLMConfigError, match=f"declares reasoning_levels \\['{declared_level}'\\], which this provider has no level for"):
            google_thinking_level(inference_model=inference_model, effort=ReasoningEffort.LOW)

    @pytest.mark.parametrize("thinking_mode", [ThinkingMode.ADAPTIVE, ThinkingMode.MANUAL])
    @pytest.mark.parametrize(
        "job_params",
        [
            pytest.param(LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.LOW), id="effort_low"),
            pytest.param(LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.NONE), id="effort_none"),
            pytest.param(LLMJobParams(temperature=0.5), id="no_reasoning_setting"),
        ],
    )
    def test_the_load_time_check_refuses_the_declaration_whatever_the_setting(self, thinking_mode: ThinkingMode, job_params: LLMJobParams) -> None:
        inference_model = make_llm_spec(sdk="google", thinking_mode=thinking_mode, reasoning_levels=["low", "max"])
        with pytest.raises(LLMConfigError, match=r"declares reasoning_levels \['max'\], which this provider has no level for"):
            GoogleLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=False)
