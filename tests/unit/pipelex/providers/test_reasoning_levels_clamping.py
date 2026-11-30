"""The Google and OpenAI workers send only a reasoning level the model accepts, clamping the one the effort maps to.

The fixtures mirror the levels the providers' APIs accepted when they were probed on 2026-11-30: Gemini 4 Carbon and
Argon take `low`, `medium` and `high`; Gemini 4 Hydrogen and Neon add `xhigh`; Gemini 3.8 Flash refuses `minimal` and
`xhigh`; `gpt-6.2-astra` and `gpt-6.2-sol` take `low` to `max` and refuse `none` and `minimal`. A model that declares no
`reasoning_levels` is held to its provider's `default_reasoning_levels`, which keeps every effort sending what it sent
before levels were declared per model. The provider configs are read from the shipped `pipelex/pipelex.toml`, so the
shipped maps and defaults are what these tests check.
"""

import tomllib
from pathlib import Path
from typing import Any

import pytest
from google.genai import types as genai_types
from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import LLMCapabilityError, LLMConfigError
from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint, ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.providers.google.google_config import GoogleConfig
from pipelex.providers.google.google_llm_worker import GoogleLLMWorker
from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker
from pipelex.providers.openai.openai_config import OpenAIConfig
from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker

_SHIPPED_CONFIG_PATH = Path(__file__).parents[4] / "pipelex" / "pipelex.toml"

_GEMINI_4_CARBON_LEVELS = ["low", "medium", "high"]
_GEMINI_4_HYDROGEN_LEVELS = ["low", "medium", "high", "xhigh"]
_GEMINI_3_8_FLASH_LEVELS = ["low", "medium", "high"]
_GPT_6_2_LEVELS = ["low", "medium", "high", "xhigh", "max"]


def _shipped_llm_config() -> dict[str, Any]:
    with _SHIPPED_CONFIG_PATH.open("rb") as config_file:
        llm_config: dict[str, Any] = tomllib.load(config_file)["inference"]["llm"]
    return llm_config


def _make_spec(
    *,
    sdk: str,
    thinking_mode: ThinkingMode,
    reasoning_levels: list[str] | None,
    listed_constraints: list[ListedConstraint] | None = None,
) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {}
    if reasoning_levels is not None:
        valued_constraints[ValuedConstraint.REASONING_LEVELS] = reasoning_levels
    return InferenceModelSpec(
        backend_name="test",
        name="test-model",
        sdk=sdk,
        model_type=ModelType.LLM,
        model_id="test-model-id",
        outputs=["text"],
        costs={CostCategory.INPUT: 1.0, CostCategory.OUTPUT: 1.0},
        thinking_mode=thinking_mode,
        max_tokens=None,
        max_prompt_images=None,
        listed_constraints=listed_constraints or [],
        valued_constraints=valued_constraints,
    )


def _patch_config(mocker: MockerFixture, *, module: str, provider: str, provider_config: GoogleConfig | OpenAIConfig) -> None:
    llm_config = mocker.MagicMock()
    setattr(llm_config, provider, provider_config)
    mocker.patch(f"{module}.get_config", return_value=mocker.MagicMock(inference=mocker.MagicMock(llm=llm_config)))


@pytest.fixture
def shipped_google_config(mocker: MockerFixture) -> GoogleConfig:
    google_config = GoogleConfig.model_validate(_shipped_llm_config()["google"])
    _patch_config(mocker, module="pipelex.providers.google.google_llm_worker", provider="google", provider_config=google_config)
    return google_config


@pytest.fixture
def shipped_openai_config(mocker: MockerFixture) -> OpenAIConfig:
    openai_config = OpenAIConfig.model_validate(_shipped_llm_config()["openai"])
    _patch_config(mocker, module="pipelex.providers.openai.openai_responses_llm_worker", provider="openai", provider_config=openai_config)
    _patch_config(mocker, module="pipelex.providers.openai.openai_completions_llm_worker", provider="openai", provider_config=openai_config)
    return openai_config


def _google_thinking_level(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> genai_types.ThinkingLevel | None:
    thinking_config = GoogleLLMWorker._build_thinking_config(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
        max_tokens=None,
    )
    assert thinking_config is not None
    return thinking_config.thinking_level


def _responses_effort(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> str | None:
    reasoning = OpenAIResponsesLLMWorker._resolve_reasoning(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
    )
    assert reasoning is not None
    return reasoning.get("effort")


def _completions_effort(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> str | None:
    return OpenAICompletionsLLMWorker._resolve_reasoning_effort(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
    )


_L = genai_types.ThinkingLevel


@pytest.mark.usefixtures("shipped_google_config")
class TestGoogleReasoningLevels:
    @pytest.mark.parametrize(
        ("reasoning_levels", "effort", "expected_level"),
        [
            # Gemini 4 Carbon and Argon: no minimal, no xhigh
            pytest.param(_GEMINI_4_CARBON_LEVELS, ReasoningEffort.MINIMAL, _L.LOW, id="carbon_minimal_goes_up_to_low"),
            pytest.param(_GEMINI_4_CARBON_LEVELS, ReasoningEffort.LOW, _L.LOW, id="carbon_low"),
            pytest.param(_GEMINI_4_CARBON_LEVELS, ReasoningEffort.HIGH, _L.HIGH, id="carbon_high"),
            pytest.param(_GEMINI_4_CARBON_LEVELS, ReasoningEffort.XHIGH, _L.HIGH, id="carbon_xhigh_goes_down_to_high"),
            pytest.param(_GEMINI_4_CARBON_LEVELS, ReasoningEffort.MAX, _L.HIGH, id="carbon_max_goes_down_to_high"),
            # Gemini 4 Hydrogen and Neon: no minimal, xhigh accepted
            pytest.param(_GEMINI_4_HYDROGEN_LEVELS, ReasoningEffort.MINIMAL, _L.LOW, id="hydrogen_minimal_goes_up_to_low"),
            pytest.param(_GEMINI_4_HYDROGEN_LEVELS, ReasoningEffort.XHIGH, _L.XHIGH, id="hydrogen_xhigh"),
            pytest.param(_GEMINI_4_HYDROGEN_LEVELS, ReasoningEffort.MAX, _L.XHIGH, id="hydrogen_max_is_xhigh"),
            # Gemini 3.8 Flash: neither minimal nor xhigh
            pytest.param(_GEMINI_3_8_FLASH_LEVELS, ReasoningEffort.MINIMAL, _L.LOW, id="flash_3_8_minimal_goes_up_to_low"),
            pytest.param(_GEMINI_3_8_FLASH_LEVELS, ReasoningEffort.XHIGH, _L.HIGH, id="flash_3_8_xhigh_goes_down_to_high"),
        ],
    )
    def test_an_adaptive_model_gets_a_level_it_accepts(
        self, reasoning_levels: list[str], effort: ReasoningEffort, expected_level: genai_types.ThinkingLevel
    ) -> None:
        inference_model = _make_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=reasoning_levels)
        assert _google_thinking_level(inference_model=inference_model, effort=effort) == expected_level

    @pytest.mark.parametrize(
        ("effort", "expected_level"),
        [
            (ReasoningEffort.MINIMAL, _L.MINIMAL),
            (ReasoningEffort.LOW, _L.LOW),
            (ReasoningEffort.MEDIUM, _L.MEDIUM),
            (ReasoningEffort.HIGH, _L.HIGH),
            (ReasoningEffort.XHIGH, _L.HIGH),
            (ReasoningEffort.MAX, _L.HIGH),
        ],
    )
    def test_a_model_declaring_no_levels_sends_what_it_always_sent(self, effort: ReasoningEffort, expected_level: genai_types.ThinkingLevel) -> None:
        inference_model = _make_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=None)
        assert _google_thinking_level(inference_model=inference_model, effort=effort) == expected_level

    def test_effort_none_still_turns_thinking_off(self) -> None:
        inference_model = _make_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=_GEMINI_4_CARBON_LEVELS)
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
        inference_model = _make_spec(
            sdk="google",
            thinking_mode=ThinkingMode.ADAPTIVE,
            reasoning_levels=_GEMINI_4_HYDROGEN_LEVELS,
            listed_constraints=[ListedConstraint.THINKING_CANNOT_BE_DISABLED],
        )
        with pytest.raises(LLMCapabilityError, match="cannot turn thinking off"):
            _google_thinking_level(inference_model=inference_model, effort=ReasoningEffort.NONE)

    @pytest.mark.parametrize(("effort", "thinks"), [(ReasoningEffort.NONE, False), (ReasoningEffort.MAX, True)])
    def test_a_manual_model_decides_whether_it_thinks_from_the_map_alone(self, mocker: MockerFixture, effort: ReasoningEffort, thinks: bool) -> None:
        """A manual model's levels are never sent, so its declared levels play no part in whether it thinks."""
        google_config = GoogleConfig.model_validate(_shipped_llm_config()["google"])
        llm_config = mocker.MagicMock(google=google_config, get_reasoning_budget=mocker.MagicMock(return_value=2048))
        mocker.patch(
            "pipelex.providers.google.google_llm_worker.get_config", return_value=mocker.MagicMock(inference=mocker.MagicMock(llm=llm_config))
        )
        inference_model = _make_spec(sdk="google", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=["high"])
        thinking_config = GoogleLLMWorker._build_thinking_config(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            inference_model=inference_model,
            job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
            max_tokens=None,
        )
        assert thinking_config is not None
        assert thinking_config.thinking_level is None
        assert (thinking_config.thinking_budget == 2048) is thinks

    def test_a_manual_model_thinks_on_its_budget_whatever_its_levels(self, mocker: MockerFixture) -> None:
        google_config = GoogleConfig.model_validate(_shipped_llm_config()["google"])
        llm_config = mocker.MagicMock(google=google_config, get_reasoning_budget=mocker.MagicMock(return_value=1024))
        mocker.patch(
            "pipelex.providers.google.google_llm_worker.get_config", return_value=mocker.MagicMock(inference=mocker.MagicMock(llm=llm_config))
        )
        inference_model = _make_spec(sdk="google", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=_GEMINI_4_CARBON_LEVELS)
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
        inference_model = _make_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=["low", "high", declared_level])
        with pytest.raises(LLMConfigError, match=f"declares reasoning_levels \\['{declared_level}'\\], which this provider has no level for"):
            _google_thinking_level(inference_model=inference_model, effort=ReasoningEffort.LOW)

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
        inference_model = _make_spec(sdk="google", thinking_mode=thinking_mode, reasoning_levels=["low", "max"])
        with pytest.raises(LLMConfigError, match=r"declares reasoning_levels \['max'\], which this provider has no level for"):
            GoogleLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=False)


@pytest.mark.usefixtures("shipped_openai_config")
class TestOpenAIReasoningLevels:
    @pytest.mark.parametrize(
        ("reasoning_levels", "effort", "expected_effort"),
        [
            # gpt-6.2-astra and gpt-6.2-sol: low to max
            pytest.param(_GPT_6_2_LEVELS, ReasoningEffort.NONE, "low", id="gpt_6_2_none_goes_up_to_low"),
            pytest.param(_GPT_6_2_LEVELS, ReasoningEffort.MINIMAL, "low", id="gpt_6_2_minimal_goes_up_to_low"),
            pytest.param(_GPT_6_2_LEVELS, ReasoningEffort.MEDIUM, "medium", id="gpt_6_2_medium"),
            pytest.param(_GPT_6_2_LEVELS, ReasoningEffort.XHIGH, "xhigh", id="gpt_6_2_xhigh"),
            pytest.param(_GPT_6_2_LEVELS, ReasoningEffort.MAX, "max", id="gpt_6_2_max"),
            # A model taking up to xhigh only
            pytest.param(["none", "low", "medium", "high", "xhigh"], ReasoningEffort.MAX, "xhigh", id="max_goes_down_to_xhigh"),
            pytest.param(["none", "low", "medium", "high", "xhigh"], ReasoningEffort.MINIMAL, "low", id="a_skipped_minimal_goes_up_to_low"),
        ],
    )
    def test_both_apis_send_a_level_the_model_accepts(self, reasoning_levels: list[str], effort: ReasoningEffort, expected_effort: str) -> None:
        inference_model = _make_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=reasoning_levels)
        assert _responses_effort(inference_model=inference_model, effort=effort) == expected_effort
        assert _completions_effort(inference_model=inference_model, effort=effort) == expected_effort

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
        inference_model = _make_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=None)
        assert _responses_effort(inference_model=inference_model, effort=effort) == expected_effort
        assert _completions_effort(inference_model=inference_model, effort=effort) == expected_effort

    def test_the_load_time_checks_pass_a_clamped_effort(self) -> None:
        """`none` on gpt-6.2 is not refused: it is sent as `low`, so neither API's check refuses the setting."""
        inference_model = _make_spec(sdk="openai_responses", thinking_mode=ThinkingMode.MANUAL, reasoning_levels=_GPT_6_2_LEVELS)
        job_params = LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.NONE)
        OpenAIResponsesLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=True)
        OpenAICompletionsLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=True)
