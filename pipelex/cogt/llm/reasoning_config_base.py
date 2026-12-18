from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Final, TypeVar

from pipelex.cogt.exceptions import LLMConfigError
from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.system.exceptions import ConfigValidationError

EffortToLevelMap = dict[str, str]
# A provider may type its map's values as its own level enum, whose members are strings, so the map is read as any mapping to strings
EffortToLevelMapType = TypeVar("EffortToLevelMapType", bound=Mapping[str, str])
DISABLED_LEVEL = "disabled"

# The reasoning scale, from the least reasoning to the most: the words of `ReasoningEffort` in their order. Every
# provider's reasoning levels are words of this scale, so the levels a model accepts, its `reasoning_levels` valued
# constraint or its provider's `default_reasoning_levels`, are spelled and ordered on it.
REASONING_LEVEL_SCALE: Final[tuple[str, ...]] = tuple(effort.value for effort in ReasoningEffort)


def validate_effort_to_level_map(
    effort_to_level_map: EffortToLevelMapType,
    *,
    config_name: str,
    level_type: type[StrEnum] | None = None,
) -> EffortToLevelMapType:
    """Check all ReasoningEffort values are present as keys, and optionally validate level values."""
    valid_efforts = {effort.value for effort in ReasoningEffort}
    missing_efforts = valid_efforts - set(effort_to_level_map.keys())
    invalid_efforts = set(effort_to_level_map.keys()) - valid_efforts
    if missing_efforts and invalid_efforts:
        msg = f"Missing ({missing_efforts}) and invalid ({invalid_efforts}) reasoning effort levels in {config_name}"
        raise ConfigValidationError(msg)
    if missing_efforts:
        msg = f"Missing reasoning effort levels in {config_name}: {missing_efforts}"
        raise ConfigValidationError(msg)
    if invalid_efforts:
        msg = f"Invalid reasoning effort levels in {config_name}: {invalid_efforts}"
        raise ConfigValidationError(msg)
    if level_type is not None:
        for effort_key, level_value in effort_to_level_map.items():
            if level_value != DISABLED_LEVEL:
                try:
                    level_type(level_value)
                except ValueError as exc:
                    valid_values = [member.value for member in level_type]
                    msg = f"Invalid level value '{level_value}' for effort '{effort_key}' in {config_name}. Valid levels: {valid_values}"
                    raise ConfigValidationError(msg) from exc
    return effort_to_level_map


def get_reasoning_level_str(*, effort_to_level_map: Mapping[str, str], effort: ReasoningEffort) -> str | None:
    """Look up effort in the map, return None for 'disabled'."""
    level = effort_to_level_map.get(effort)
    if level is None:
        msg = f"No level found for reasoning effort '{effort}'"
        raise ConfigValidationError(msg)
    if level == DISABLED_LEVEL:
        return None
    return level


def clamp_reasoning_level(*, level: str, accepted_levels: Collection[str]) -> str:
    """Return the level itself when the model accepts it, else the next accepted level up, or the highest when none is above.

    A level below the lowest accepted one goes up to it, a level above the highest goes down to it, and a level
    inside the accepted range that the model skips goes up to the next accepted one, so a request never gets less
    reasoning than it asked for unless the model cannot reason that much.

    Args:
        level: The provider level the effort maps to, a word of the reasoning scale.
        accepted_levels: The levels the model accepts, words of the reasoning scale, at least one.

    Returns:
        The level to send.

    """
    if level in accepted_levels:
        return level
    level_rank = REASONING_LEVEL_SCALE.index(level)
    ranked_levels = sorted(accepted_levels, key=REASONING_LEVEL_SCALE.index)
    for accepted_level in ranked_levels:
        if REASONING_LEVEL_SCALE.index(accepted_level) > level_rank:
            return accepted_level
    return ranked_levels[-1]


def check_declared_reasoning_levels(*, accepted_levels: Collection[str] | None, level_type: type[StrEnum], model_desc: str) -> None:
    """Refuse a `reasoning_levels` declaration naming a level the model's provider has no word for.

    Args:
        accepted_levels: The levels the model's spec declares in its `reasoning_levels` valued constraint, or None.
        level_type: The provider's level enum, whose words are the only levels a model of that provider may declare.
        model_desc: The model's description, for the error message.

    Raises:
        LLMConfigError: When the model declares a level its provider has no word for.

    """
    if accepted_levels is None:
        return
    provider_levels = {member.value for member in level_type}
    unknown_levels = [accepted_level for accepted_level in accepted_levels if accepted_level not in provider_levels]
    if unknown_levels:
        msg = (
            f"Model '{model_desc}' declares reasoning_levels {unknown_levels}, which this provider has no level for: "
            f"its levels are {[member.value for member in level_type]}"
        )
        raise LLMConfigError(msg)


def resolve_reasoning_level_str(
    *,
    effort_to_level_map: Mapping[str, str],
    effort: ReasoningEffort,
    accepted_levels: Collection[str] | None,
    default_levels: Collection[str],
    level_type: type[StrEnum],
    model_desc: str,
) -> str | None:
    """Map an effort to the provider level to send to a model, clamped to the levels the model accepts.

    The declaration is checked against the provider's levels first, whatever the effort, so an effort the map
    disables does not let a declaration naming a level the provider lacks pass.

    Args:
        effort_to_level_map: The provider's map from each effort to its level, or to `disabled`.
        effort: The requested reasoning effort.
        accepted_levels: The levels the model's spec declares in its `reasoning_levels` valued constraint, or None.
        default_levels: The provider's `default_reasoning_levels`, which a model declaring no levels is held to.
        level_type: The provider's level enum, whose words are the only levels a model of that provider may declare.
        model_desc: The model's description, for the error message.

    Returns:
        The level to send, or None when the map disables reasoning for the effort.

    Raises:
        LLMConfigError: When the model declares a level its provider has no word for.

    """
    check_declared_reasoning_levels(accepted_levels=accepted_levels, level_type=level_type, model_desc=model_desc)
    level = get_reasoning_level_str(effort_to_level_map=effort_to_level_map, effort=effort)
    if level is None:
        return None
    return clamp_reasoning_level(level=level, accepted_levels=default_levels if accepted_levels is None else accepted_levels)
