from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import field_validator

from pipelex.cogt.llm.reasoning_config_base import (
    EffortToLevelMap,
    check_declared_reasoning_levels,
    resolve_reasoning_level_str,
    validate_effort_to_level_map,
)
from pipelex.system.configuration.config_model import ConfigModel, LaxEnum

if TYPE_CHECKING:
    from google.genai import types as genai_types

    from pipelex.cogt.llm.llm_job_components import ReasoningEffort
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec


class GoogleThinkingLevel(StrEnum):
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


# The thinking levels the Google worker sends, which a model's `reasoning_levels` may name
GOOGLE_THINKING_LEVELS: frozenset[str] = frozenset(level.value for level in GoogleThinkingLevel)


class GoogleConfig(ConfigModel):
    effort_to_level_map: EffortToLevelMap
    # The thinking levels a model is taken to accept when its spec declares no reasoning_levels
    default_reasoning_levels: list[LaxEnum[GoogleThinkingLevel]]

    @field_validator("effort_to_level_map")
    @classmethod
    def validate_effort_map(cls, value: EffortToLevelMap) -> EffortToLevelMap:
        return validate_effort_to_level_map(value, config_name="google_config", level_type=GoogleThinkingLevel)

    @field_validator("default_reasoning_levels")
    @classmethod
    def validate_default_reasoning_levels(cls, value: list[GoogleThinkingLevel]) -> list[GoogleThinkingLevel]:
        if not value:
            msg = "google_config.default_reasoning_levels must name at least one thinking level"
            raise ValueError(msg)
        return value

    def check_reasoning_levels(self, *, inference_model: InferenceModelSpec) -> None:
        """Refuse a model whose `reasoning_levels` names a level Gemini has no thinking level for, whatever the request's effort.

        Raises:
            LLMReasoningLevelsError: When the model declares a level Gemini has no thinking level for.

        """
        check_declared_reasoning_levels(
            accepted_levels=inference_model.reasoning_levels, level_type=GoogleThinkingLevel, model_desc=inference_model.desc
        )

    def get_reasoning_level(self, *, effort: ReasoningEffort, inference_model: InferenceModelSpec) -> genai_types.ThinkingLevel | None:
        """Resolve a ReasoningEffort to the Google ThinkingLevel the model accepts.

        The effort's level is clamped to the levels the model declares in its `reasoning_levels` valued constraint,
        or to `default_reasoning_levels` when it declares none.

        Returns:
            The Google ThinkingLevel enum, or None if reasoning is disabled.

        Raises:
            LLMReasoningLevelsError: When the model declares a level Gemini has no thinking level for.

        """
        from google.genai import types as genai_types  # ruff: ignore[import-outside-top-level]

        level_str = resolve_reasoning_level_str(
            effort_to_level_map=self.effort_to_level_map,
            effort=effort,
            accepted_levels=inference_model.reasoning_levels,
            default_levels=self.default_reasoning_levels,
            level_type=GoogleThinkingLevel,
            model_desc=inference_model.desc,
        )
        if level_str is None:
            return None
        google_level = GoogleThinkingLevel(level_str)
        match google_level:
            case GoogleThinkingLevel.MINIMAL:
                return genai_types.ThinkingLevel.MINIMAL
            case GoogleThinkingLevel.LOW:
                return genai_types.ThinkingLevel.LOW
            case GoogleThinkingLevel.MEDIUM:
                return genai_types.ThinkingLevel.MEDIUM
            case GoogleThinkingLevel.HIGH:
                return genai_types.ThinkingLevel.HIGH
            case GoogleThinkingLevel.XHIGH:
                return genai_types.ThinkingLevel.XHIGH
