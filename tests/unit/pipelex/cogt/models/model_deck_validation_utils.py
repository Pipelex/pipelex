"""Shared validation utilities for model deck testing.

These utilities validate model deck references (aliases, presets, waterfalls)
and are used by multiple test modules.
"""

from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_reference import ModelReference, ModelReferenceKind

# Deck aliases that knowingly name a model no backend file of the kit declares as their family's type,
# because the backend that would serve it on the user's own keys does not exist yet, each with the reason.
# The deck's own comment beside the alias says the same to the person reading the deck. The shipped deck's
# default guard holds each entry to staying unserved, so it ends with the gap it explains.
ALIASES_AWAITING_A_KIT_BACKEND: dict[tuple[ModelType, str], str] = {
    (ModelType.JUDGMENT, "default-judgment-vision"): "gpt-6-luna judges through OpenAI's Decisions API, which the openai plugin does not call yet",
}

# Model families no backend file of the kit serves at all: their models come from an inference backend plugin, so
# the shipped deck's aliases for them name the handles a plugin's backend declares, and nothing the kit declares.
# The shipped deck's default guard holds each family to staying unserved by the kit, so an entry ends with the gap.
FAMILIES_SERVED_ONLY_BY_PLUGINS: dict[ModelType, str] = {
    ModelType.TRANSCRIPTION: "a transcription model is served by an inference backend plugin, never by a backend file of the kit",
    ModelType.SPEECH_GEN: "a speech generation model is served by an inference backend plugin, never by a backend file of the kit",
}


def find_invalid_alias_targets(
    aliases: dict[str, str],
    all_aliases: dict[str, str],
    all_waterfalls: dict[str, list[str]],
    known_model_handles: dict[str, set[ModelType]],
    expected_model_type: ModelType,
) -> list[tuple[str, str, str]]:
    """Find aliases that reference invalid targets.

    Args:
        aliases: The aliases dict to validate
        all_aliases: All available aliases for this model type
        all_waterfalls: All available waterfalls for this model type
        known_model_handles: Mapping of model handle -> the model types the backends declare it as
        expected_model_type: The expected model type for this deck (LLM, TEXT_EXTRACTOR, IMG_GEN)

    Returns:
        List of (alias_name, target_value, reason) tuples for invalid references
    """
    invalid_refs: list[tuple[str, str, str]] = []

    for alias_name, target_value in aliases.items():
        ref = ModelReference.parse(target_value)

        match ref.kind:
            case ModelReferenceKind.ALIAS:
                if ref.name not in all_aliases:
                    invalid_refs.append((alias_name, target_value, f"alias '{ref.name}' not found"))
            case ModelReferenceKind.WATERFALL:
                if ref.name not in all_waterfalls:
                    invalid_refs.append((alias_name, target_value, f"waterfall '{ref.name}' not found"))
            case ModelReferenceKind.PRESET:
                invalid_refs.append((alias_name, target_value, "aliases cannot reference presets ($ prefix)"))
            case ModelReferenceKind.HANDLE:
                if ref.name not in known_model_handles:
                    invalid_refs.append((alias_name, target_value, f"model handle '{ref.name}' not found in backends"))
                elif expected_model_type not in known_model_handles[ref.name]:
                    actual_types = ", ".join(f"'{actual_type}'" for actual_type in sorted(known_model_handles[ref.name]))
                    invalid_refs.append(
                        (alias_name, target_value, f"model handle '{ref.name}' has type {actual_types} but expected '{expected_model_type}'")
                    )

    return invalid_refs


def find_invalid_waterfall_entries(
    waterfalls: dict[str, list[str]],
    all_aliases: dict[str, str],
    known_model_handles: dict[str, set[ModelType]],
    expected_model_type: ModelType,
) -> list[tuple[str, int, str, str]]:
    """Find waterfall entries that reference invalid targets.

    Args:
        waterfalls: The waterfalls dict to validate
        all_aliases: All available aliases for this model type
        known_model_handles: Mapping of model handle -> the model types the backends declare it as
        expected_model_type: The expected model type for this deck (LLM, TEXT_EXTRACTOR, IMG_GEN)

    Returns:
        List of (waterfall_name, index, entry_value, reason) tuples for invalid entries
    """
    invalid_refs: list[tuple[str, int, str, str]] = []

    for waterfall_name, entries in waterfalls.items():
        # Empty waterfalls cause IndexError at runtime (fallback_list[0])
        if not entries:
            invalid_refs.append((waterfall_name, -1, "", "waterfall cannot be empty"))
            continue

        for index, entry_value in enumerate(entries):
            ref = ModelReference.parse(entry_value)

            match ref.kind:
                case ModelReferenceKind.ALIAS:
                    if ref.name not in all_aliases:
                        invalid_refs.append((waterfall_name, index, entry_value, f"alias '{ref.name}' not found"))
                case ModelReferenceKind.WATERFALL:
                    invalid_refs.append((waterfall_name, index, entry_value, "waterfalls cannot contain other waterfalls (~ prefix)"))
                case ModelReferenceKind.PRESET:
                    invalid_refs.append((waterfall_name, index, entry_value, "waterfalls cannot contain presets ($ prefix)"))
                case ModelReferenceKind.HANDLE:
                    if ref.name not in known_model_handles:
                        invalid_refs.append((waterfall_name, index, entry_value, f"model handle '{ref.name}' not found in backends"))
                    elif expected_model_type not in known_model_handles[ref.name]:
                        actual_types = ", ".join(f"'{actual_type}'" for actual_type in sorted(known_model_handles[ref.name]))
                        invalid_refs.append(
                            (
                                waterfall_name,
                                index,
                                entry_value,
                                f"model handle '{ref.name}' has type {actual_types} but expected '{expected_model_type}'",
                            )
                        )

    return invalid_refs


def find_circular_aliases(
    aliases: dict[str, str],
) -> list[tuple[str, list[str]]]:
    """Find circular alias chains.

    Args:
        aliases: The aliases dict to check for cycles

    Returns:
        List of (starting_alias, cycle_path) tuples for detected cycles
    """
    cycles: list[tuple[str, list[str]]] = []

    for start_alias in aliases:
        visited: list[str] = []
        current = start_alias

        while current in aliases:
            if current in visited:
                cycle_start_idx = visited.index(current)
                cycle_path = [*visited[cycle_start_idx:], current]
                if start_alias in cycle_path:
                    cycles.append((start_alias, cycle_path))
                break

            visited.append(current)
            target = aliases[current]
            ref = ModelReference.parse(target)

            match ref.kind:
                case ModelReferenceKind.ALIAS:
                    # Explicit alias reference (@name or alias:name)
                    current = ref.name
                case ModelReferenceKind.HANDLE:
                    # Unprefixed reference - follow if it's an alias key (matches runtime behavior)
                    if ref.name in aliases:
                        current = ref.name
                    else:
                        break
                case ModelReferenceKind.WATERFALL | ModelReferenceKind.PRESET:
                    # Waterfalls and presets don't continue the alias chain
                    break

    unique_cycles: list[tuple[str, list[str]]] = []
    seen_cycles: set[frozenset[str]] = set()

    for start_alias, cycle_path in cycles:
        cycle_set = frozenset(cycle_path)
        if cycle_set not in seen_cycles:
            seen_cycles.add(cycle_set)
            unique_cycles.append((start_alias, cycle_path))

    return unique_cycles
