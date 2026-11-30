from enum import StrEnum
from typing import TYPE_CHECKING, cast

from pydantic import field_validator

from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.reasoning_config_base import (
    EffortToLevelMap,
    check_declared_reasoning_levels,
    resolve_reasoning_level_str,
    validate_effort_to_level_map,
)
from pipelex.system.configuration.config_model import ConfigModel, LaxEnum

if TYPE_CHECKING:
    # Deferred import: avoid pulling heavy SDK at module-load time
    from openai.types.chat import ChatCompletionReasoningEffort

    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec


class OpenAIReasoningLevel(StrEnum):
    NONE = "none"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


# The reasoning efforts the OpenAI workers send, which a model's `reasoning_levels` may name
OPENAI_REASONING_LEVELS: frozenset[str] = frozenset(level.value for level in OpenAIReasoningLevel)


class OpenAIConfig(ConfigModel):
    effort_to_level_map: EffortToLevelMap
    # The reasoning efforts a model is taken to accept when its spec declares no reasoning_levels
    default_reasoning_levels: list[LaxEnum[OpenAIReasoningLevel]]

    @field_validator("effort_to_level_map")
    @classmethod
    def validate_effort_map(cls, value: EffortToLevelMap) -> EffortToLevelMap:
        return validate_effort_to_level_map(value, config_name="openai_config", level_type=OpenAIReasoningLevel)

    @field_validator("default_reasoning_levels")
    @classmethod
    def validate_default_reasoning_levels(cls, value: list[OpenAIReasoningLevel]) -> list[OpenAIReasoningLevel]:
        if not value:
            msg = "openai_config.default_reasoning_levels must name at least one reasoning effort"
            raise ValueError(msg)
        return value

    def check_reasoning_levels(self, *, inference_model: "InferenceModelSpec") -> None:
        """Refuse a model whose `reasoning_levels` names a level OpenAI has no reasoning effort for, whatever the request's effort.

        Raises:
            LLMReasoningLevelsError: When the model declares a level OpenAI has no reasoning effort for.

        """
        check_declared_reasoning_levels(
            accepted_levels=inference_model.reasoning_levels, level_type=OpenAIReasoningLevel, model_desc=inference_model.desc
        )

    def get_reasoning_level(self, *, effort: ReasoningEffort, inference_model: "InferenceModelSpec") -> "ChatCompletionReasoningEffort | None":
        """Resolve a ReasoningEffort to the OpenAI reasoning effort value the model accepts.

        The effort's level is clamped to the levels the model declares in its `reasoning_levels` valued constraint,
        or to `default_reasoning_levels` when it declares none.

        Returns:
            The OpenAI effort value, or None if reasoning is disabled.

        Raises:
            LLMReasoningLevelsError: When the model declares a level OpenAI has no reasoning effort for.

        """
        level_str = resolve_reasoning_level_str(
            effort_to_level_map=self.effort_to_level_map,
            effort=effort,
            accepted_levels=inference_model.reasoning_levels,
            default_levels=self.default_reasoning_levels,
            level_type=OpenAIReasoningLevel,
            model_desc=inference_model.desc,
        )
        if level_str is None:
            return None
        openai_level = OpenAIReasoningLevel(level_str)
        # The SDK's literal stops at `xhigh`; `max` is sent all the same, the request's params being untyped on the wire
        return cast("ChatCompletionReasoningEffort", openai_level)
