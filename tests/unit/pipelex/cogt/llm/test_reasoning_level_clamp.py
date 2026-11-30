"""A reasoning level a model does not accept is clamped to the nearest level it accepts, on the shared reasoning scale.

The scale runs `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, the words of `ReasoningEffort` in their
order. A level below the lowest accepted one goes up to it, a level above the highest goes down to it, and a level
inside the accepted range that the model skips goes up to the next accepted one.
"""

from enum import StrEnum

import pytest

from pipelex.cogt.exceptions import LLMConfigError, LLMReasoningLevelsError
from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.reasoning_config_base import REASONING_LEVEL_SCALE, clamp_reasoning_level, resolve_reasoning_level_str
from pipelex.providers.google.google_config import GoogleThinkingLevel
from pipelex.providers.openai.openai_config import OpenAIReasoningLevel

_GEMINI_4_CARBON_LEVELS = ("low", "medium", "high")
_GEMINI_4_HYDROGEN_LEVELS = ("low", "medium", "high", "xhigh")
_GPT_6_2_LEVELS = ("low", "medium", "high", "xhigh", "max")

_IDENTITY_MAP: dict[str, str] = {effort.value: effort.value for effort in ReasoningEffort}


class _ProviderLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class TestReasoningLevelScale:
    def test_the_scale_is_the_reasoning_effort_words_in_order(self) -> None:
        assert REASONING_LEVEL_SCALE == ("none", "minimal", "low", "medium", "high", "xhigh", "max")

    @pytest.mark.parametrize("level_type", [GoogleThinkingLevel, OpenAIReasoningLevel])
    def test_every_provider_level_is_on_the_scale(self, level_type: type[StrEnum]) -> None:
        assert {member.value for member in level_type} <= set(REASONING_LEVEL_SCALE)


class TestClampReasoningLevel:
    @pytest.mark.parametrize(
        ("level", "accepted_levels", "expected"),
        [
            pytest.param("medium", _GEMINI_4_CARBON_LEVELS, "medium", id="accepted_level_is_kept"),
            pytest.param("minimal", _GEMINI_4_CARBON_LEVELS, "low", id="below_the_lowest_goes_up"),
            pytest.param("none", _GPT_6_2_LEVELS, "low", id="none_goes_up_to_the_lowest"),
            pytest.param("minimal", _GPT_6_2_LEVELS, "low", id="minimal_goes_up_to_the_lowest"),
            pytest.param("xhigh", _GEMINI_4_CARBON_LEVELS, "high", id="above_the_highest_goes_down"),
            pytest.param("max", _GEMINI_4_HYDROGEN_LEVELS, "xhigh", id="max_goes_down_to_the_highest"),
            pytest.param("max", _GPT_6_2_LEVELS, "max", id="max_is_kept_where_accepted"),
            pytest.param("medium", ("low", "high"), "high", id="a_skipped_level_goes_up_to_the_next"),
            pytest.param("max", ("high",), "high", id="a_single_level_takes_everything"),
        ],
    )
    def test_clamp(self, level: str, accepted_levels: tuple[str, ...], expected: str) -> None:
        assert clamp_reasoning_level(level=level, accepted_levels=accepted_levels) == expected

    def test_the_order_of_the_declaration_does_not_matter(self) -> None:
        assert clamp_reasoning_level(level="minimal", accepted_levels=("high", "low", "medium")) == "low"


class TestResolveReasoningLevelStr:
    def test_a_disabled_effort_stays_disabled(self) -> None:
        level_map = {**_IDENTITY_MAP, "none": "disabled"}
        resolved = resolve_reasoning_level_str(
            effort_to_level_map=level_map,
            effort=ReasoningEffort.NONE,
            accepted_levels=_GEMINI_4_CARBON_LEVELS,
            default_levels=_GEMINI_4_CARBON_LEVELS,
            level_type=_ProviderLevel,
            model_desc="test-model",
        )
        assert resolved is None

    def test_the_model_levels_win_over_the_default(self) -> None:
        resolved = resolve_reasoning_level_str(
            effort_to_level_map=_IDENTITY_MAP,
            effort=ReasoningEffort.MAX,
            accepted_levels=("low", "medium"),
            default_levels=_GEMINI_4_CARBON_LEVELS,
            level_type=_ProviderLevel,
            model_desc="test-model",
        )
        assert resolved == "medium"

    def test_the_default_applies_to_a_model_declaring_none(self) -> None:
        resolved = resolve_reasoning_level_str(
            effort_to_level_map=_IDENTITY_MAP,
            effort=ReasoningEffort.MAX,
            accepted_levels=None,
            default_levels=_GEMINI_4_CARBON_LEVELS,
            level_type=_ProviderLevel,
            model_desc="test-model",
        )
        assert resolved == "high"

    def test_a_declared_level_the_provider_does_not_know_is_refused(self) -> None:
        with pytest.raises(LLMReasoningLevelsError, match=r"declares reasoning_levels \['max'\], which this provider has no level for"):
            resolve_reasoning_level_str(
                effort_to_level_map=_IDENTITY_MAP,
                effort=ReasoningEffort.LOW,
                accepted_levels=("low", "max"),
                default_levels=_GEMINI_4_CARBON_LEVELS,
                level_type=_ProviderLevel,
                model_desc="test-model",
            )

    def test_a_disabled_effort_does_not_let_an_unknown_declared_level_pass(self) -> None:
        level_map = {**_IDENTITY_MAP, "none": "disabled"}
        with pytest.raises(LLMConfigError, match=r"declares reasoning_levels \['max'\], which this provider has no level for"):
            resolve_reasoning_level_str(
                effort_to_level_map=level_map,
                effort=ReasoningEffort.NONE,
                accepted_levels=("low", "max"),
                default_levels=_GEMINI_4_CARBON_LEVELS,
                level_type=_ProviderLevel,
                model_desc="test-model",
            )
