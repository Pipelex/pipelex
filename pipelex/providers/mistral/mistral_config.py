from enum import StrEnum
from typing import TYPE_CHECKING, Literal, TypeAlias, cast

from pydantic import field_validator

from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.reasoning_config_base import (
    check_declared_reasoning_levels,
    resolve_reasoning_level_str,
    validate_effort_to_level_map,
)
from pipelex.system.configuration.config_model import ConfigModel, LaxEnum

if TYPE_CHECKING:
    # Deferred import: avoid pulling heavy SDK at module-load time
    from mistralai.client.models import ReasoningEffort as MistralReasoningEffort

    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec


class MistralReasoningLevel(StrEnum):
    """The `reasoning_effort` values that make a Mistral model reason.

    Mistral's `none` is not one of them: effort `none` maps to `disabled`, which leaves the parameter out of the request.
    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    MAX = "max"


# The reasoning efforts the Mistral worker sends, which a model's `reasoning_levels` may name
MISTRAL_REASONING_LEVELS: frozenset[str] = frozenset(level.value for level in MistralReasoningLevel)

# Typed rather than a free string, so the schema itself refuses a level that is gone and `pipelex migrate` can rewrite it:
# the migration ledger applies a value remap only on an enumerated path (docs/migration-ledger.md)
MistralEffortToLevelMap: TypeAlias = dict[str, LaxEnum[MistralReasoningLevel] | Literal["disabled"]]


class MistralConfig(ConfigModel):
    effort_to_level_map: MistralEffortToLevelMap
    # The reasoning efforts a model is taken to accept when its spec declares no reasoning_levels
    default_reasoning_levels: list[LaxEnum[MistralReasoningLevel]]

    @field_validator("effort_to_level_map")
    @classmethod
    def validate_effort_map(cls, value: MistralEffortToLevelMap) -> MistralEffortToLevelMap:
        return validate_effort_to_level_map(value, config_name="mistral_config", level_type=MistralReasoningLevel)

    @field_validator("default_reasoning_levels")
    @classmethod
    def validate_default_reasoning_levels(cls, value: list[MistralReasoningLevel]) -> list[MistralReasoningLevel]:
        if not value:
            msg = "mistral_config.default_reasoning_levels must name at least one reasoning effort"
            raise ValueError(msg)
        return value

    def check_reasoning_levels(self, *, inference_model: "InferenceModelSpec") -> None:
        """Refuse a model whose `reasoning_levels` names a level Mistral has no reasoning effort for, whatever the request's effort.

        Raises:
            LLMConfigError: When the model declares a level Mistral has no reasoning effort for.

        """
        check_declared_reasoning_levels(
            accepted_levels=inference_model.reasoning_levels, level_type=MistralReasoningLevel, model_desc=inference_model.desc
        )

    def get_reasoning_level(self, *, effort: ReasoningEffort, inference_model: "InferenceModelSpec") -> "MistralReasoningEffort | None":
        """Resolve a ReasoningEffort to the Mistral `reasoning_effort` value the model accepts.

        The effort's level is clamped to the levels the model declares in its `reasoning_levels` valued constraint,
        or to `default_reasoning_levels` when it declares none.

        Returns:
            The Mistral reasoning effort, or None if reasoning is disabled.

        Raises:
            LLMConfigError: When the model declares a level Mistral has no reasoning effort for.

        """
        level_str = resolve_reasoning_level_str(
            effort_to_level_map=self.effort_to_level_map,
            effort=effort,
            accepted_levels=inference_model.reasoning_levels,
            default_levels=self.default_reasoning_levels,
            level_type=MistralReasoningLevel,
            model_desc=inference_model.desc,
        )
        if level_str is None:
            return None
        # Every level is a value the SDK's type names: one it does not name would be left out of the request, without an error
        return cast("MistralReasoningEffort", MistralReasoningLevel(level_str).value)
