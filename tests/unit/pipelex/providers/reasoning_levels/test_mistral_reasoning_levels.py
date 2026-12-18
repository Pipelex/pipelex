"""The Mistral worker sends only a reasoning effort the model accepts, clamping the one the effort maps to.

The fixtures mirror what Mistral's API accepted when it was probed on 2026-12-18: Mistral 5 Flash and Nano take `low`,
`high` and `max`, Mistral Large 4 takes `low`, `medium` and `high`, and both refuse `none`; Mistral Small 4 and Mistral
Medium take only `none` and `high`, so they declare no `reasoning_levels` and are held to `default_reasoning_levels`.
The provider config is read from the shipped `pipelex/pipelex.toml`, so the shipped map and default are what these tests check.
"""

import tomllib
from typing import Any

import pytest
from mistralai.client.types import UNSET

from pipelex.cogt.exceptions import LLMCapabilityError, LLMConfigError
from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.kit.paths import get_kit_configs_dir
from pipelex.providers.mistral.mistral_llm_worker import MistralLLMWorker
from tests.helpers.reasoning_levels import MISTRAL_5_LEVELS, MISTRAL_LARGE_4_LEVELS, make_llm_spec


def _make_spec(*, reasoning_levels: list[str] | None, always_thinks: bool = False) -> InferenceModelSpec:
    return make_llm_spec(
        sdk="mistral",
        thinking_mode=ThinkingMode.MANUAL,
        reasoning_levels=reasoning_levels,
        listed_constraints=[ListedConstraint.THINKING_CANNOT_BE_DISABLED] if always_thinks else None,
    )


def _mistral_effort(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> Any:
    return MistralLLMWorker._resolve_reasoning_effort(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
    )


@pytest.mark.usefixtures("shipped_mistral_config")
class TestMistralReasoningLevels:
    @pytest.mark.parametrize(
        ("reasoning_levels", "effort", "expected_effort"),
        [
            pytest.param(MISTRAL_5_LEVELS, ReasoningEffort.MINIMAL, "low", id="mistral_5_minimal"),
            pytest.param(MISTRAL_5_LEVELS, ReasoningEffort.LOW, "low", id="mistral_5_low"),
            pytest.param(MISTRAL_5_LEVELS, ReasoningEffort.MEDIUM, "high", id="mistral_5_skipped_medium_goes_up_to_high"),
            pytest.param(MISTRAL_5_LEVELS, ReasoningEffort.HIGH, "high", id="mistral_5_high"),
            pytest.param(MISTRAL_5_LEVELS, ReasoningEffort.XHIGH, "max", id="mistral_5_xhigh"),
            pytest.param(MISTRAL_5_LEVELS, ReasoningEffort.MAX, "max", id="mistral_5_max"),
            pytest.param(MISTRAL_LARGE_4_LEVELS, ReasoningEffort.MINIMAL, "low", id="large_4_minimal"),
            pytest.param(MISTRAL_LARGE_4_LEVELS, ReasoningEffort.MEDIUM, "medium", id="large_4_medium"),
            pytest.param(MISTRAL_LARGE_4_LEVELS, ReasoningEffort.MAX, "high", id="large_4_max_goes_down_to_high"),
        ],
    )
    def test_a_level_the_model_accepts_is_sent(self, reasoning_levels: list[str], effort: ReasoningEffort, expected_effort: str) -> None:
        inference_model = _make_spec(reasoning_levels=reasoning_levels, always_thinks=True)
        assert _mistral_effort(inference_model=inference_model, effort=effort) == expected_effort

    @pytest.mark.parametrize("effort", [effort for effort in ReasoningEffort if effort != ReasoningEffort.NONE])
    def test_a_model_declaring_no_levels_is_sent_high(self, effort: ReasoningEffort) -> None:
        """Mistral Small 4 and Mistral Medium refuse `low` and `medium`, and take `max` without reasoning."""
        assert _mistral_effort(inference_model=_make_spec(reasoning_levels=None), effort=effort) == "high"

    def test_none_is_left_out_and_never_clamped_to_a_level(self) -> None:
        assert _mistral_effort(inference_model=_make_spec(reasoning_levels=["low", "high"]), effort=ReasoningEffort.NONE) is UNSET

    @pytest.mark.parametrize("reasoning_levels", [MISTRAL_5_LEVELS, MISTRAL_LARGE_4_LEVELS])
    def test_none_is_refused_on_a_model_that_always_thinks(self, reasoning_levels: list[str]) -> None:
        with pytest.raises(LLMCapabilityError, match="cannot turn thinking off"):
            _mistral_effort(inference_model=_make_spec(reasoning_levels=reasoning_levels, always_thinks=True), effort=ReasoningEffort.NONE)

    def test_a_declared_level_mistral_has_no_effort_for_is_refused_whatever_the_setting(self) -> None:
        with pytest.raises(LLMConfigError, match=r"declares reasoning_levels \['xhigh'\], which this provider has no level for"):
            MistralLLMWorker.check_request(
                inference_model=_make_spec(reasoning_levels=["low", "xhigh"]), job_params=LLMJobParams(temperature=0.5), is_structured=False
            )

    @pytest.mark.parametrize(
        ("handle", "expected_levels"),
        [
            ("mistral-5-flash", MISTRAL_5_LEVELS),
            ("mistral-5-nano", MISTRAL_5_LEVELS),
            ("mistral-large-4", MISTRAL_LARGE_4_LEVELS),
            ("mistral-large", MISTRAL_LARGE_4_LEVELS),
        ],
    )
    def test_the_kit_models_that_always_think_declare_their_levels(self, handle: str, expected_levels: list[str]) -> None:
        backend_file = get_kit_configs_dir() / "inference" / "backends" / "mistral.toml"
        model_table: dict[str, Any] = tomllib.loads(backend_file.read_text(encoding="utf-8"))[handle]
        assert model_table["valued_constraints"]["reasoning_levels"] == expected_levels
        assert model_table["listed_constraints"] == ["thinking_cannot_be_disabled"]
