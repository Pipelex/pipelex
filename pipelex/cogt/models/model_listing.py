"""The model listing: the deck's presets, aliases and waterfalls, by category.

Behind `pipelex-agent models` and the runner's model listing.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_deck import ModelDeck
from pipelex.runtime_hub import get_model_deck


# TODO: get this from somewhere else, not hardcoded here.
class ModelCategory(StrEnum):
    LLM = "llm"
    EXTRACT = "extract"
    IMG_GEN = "img_gen"
    SEARCH = "search"
    JUDGMENT = "judgment"
    TRANSCRIPTION = "transcription"
    SPEECH_GEN = "speech_gen"


CATEGORY_TO_MODEL_TYPE: dict[ModelCategory, ModelType] = {
    ModelCategory.LLM: ModelType.LLM,
    ModelCategory.EXTRACT: ModelType.TEXT_EXTRACTOR,
    ModelCategory.IMG_GEN: ModelType.IMG_GEN,
    ModelCategory.SEARCH: ModelType.SEARCH,
    ModelCategory.JUDGMENT: ModelType.JUDGMENT,
    ModelCategory.TRANSCRIPTION: ModelType.TRANSCRIPTION,
    ModelCategory.SPEECH_GEN: ModelType.SPEECH_GEN,
}


def _should_include(category: ModelCategory, *, categories: list[ModelCategory] | None) -> bool:
    """Check whether a category should be included given the filter list.

    Returns True when no filter is set (None or empty) or when the category is in the filter list.
    """
    return categories is None or len(categories) == 0 or category in categories


def _resolve_preset_backend(
    *,
    model_deck: ModelDeck,
    model_handle: str,
    model_type: ModelType,
) -> InferenceModelSpec | None:
    """Resolve a preset's model handle to an InferenceModelSpec, returning None if unresolvable.

    A listing reads the deck without a run's side effects, and a waterfall that would raise in a run is unresolvable here.
    """
    return model_deck.peek_inference_model(model_handle=model_handle, model_type=model_type)


def _filter_presets_by_backend(
    presets_list: list[dict[str, Any]],
    *,
    presets_dict: Mapping[str, Any],
    model_deck: ModelDeck,
    model_type: ModelType,
    backend: str,
) -> list[dict[str, Any]]:
    """Filter a presets list to only include presets whose model resolves to the given backend."""
    filtered: list[dict[str, Any]] = []
    for preset_entry in presets_list:
        preset_name = preset_entry["name"]
        setting = presets_dict.get(preset_name)
        if setting is None:
            continue
        spec = _resolve_preset_backend(model_deck=model_deck, model_handle=setting.model, model_type=model_type)
        if spec is not None and spec.backend_name == backend:
            filtered.append(preset_entry)
    return filtered


def _filter_aliases_by_backend(
    aliases: dict[str, str],
    *,
    model_deck: ModelDeck,
    model_type: ModelType,
    backend: str,
) -> dict[str, str]:
    """Filter aliases to only include those whose target resolves to the given backend."""
    filtered: dict[str, str] = {}
    for alias_name, alias_target in aliases.items():
        spec = model_deck.peek_inference_model(model_handle=alias_target, model_type=model_type)
        if spec is not None and spec.backend_name == backend:
            filtered[alias_name] = alias_target
    return filtered


def _filter_waterfalls_by_backend(
    waterfalls: dict[str, list[str]],
    *,
    model_deck: ModelDeck,
    model_type: ModelType,
    backend: str,
) -> dict[str, list[str]]:
    """Filter waterfalls to only include those where at least one fallback resolves to the given backend."""
    filtered: dict[str, list[str]] = {}
    for waterfall_name, fallback_list in waterfalls.items():
        for fallback in fallback_list:
            spec = model_deck.peek_inference_model(model_handle=fallback, model_type=model_type)
            if spec is not None and spec.backend_name == backend:
                filtered[waterfall_name] = fallback_list
                break
    return filtered


def _build_presets_for_category(
    *,
    model_deck: ModelDeck,
    category: ModelCategory,
    backend: str | None,
) -> list[dict[str, Any]]:
    """Build the presets list for a given category, optionally filtered by backend."""
    model_type = CATEGORY_TO_MODEL_TYPE[category]
    presets_dict = model_deck.get_presets_for_type(model_type=model_type)

    presets_list: list[dict[str, Any]] = []
    for preset_name, setting in presets_dict.items():
        entry: dict[str, Any] = {"name": preset_name}
        if setting.description is not None:
            entry["description"] = setting.description
        presets_list.append(entry)

    if backend is not None:
        presets_list = _filter_presets_by_backend(
            presets_list, presets_dict=presets_dict, model_deck=model_deck, model_type=model_type, backend=backend
        )

    return presets_list


def _build_aliases_for_category(
    *,
    model_deck: ModelDeck,
    category: ModelCategory,
    backend: str | None,
) -> dict[str, str]:
    """Build the aliases dict for a given category, optionally filtered by backend."""
    model_type = CATEGORY_TO_MODEL_TYPE[category]
    aliases, _ = model_deck.get_aliases_and_waterfalls_for_type(model_type)

    if backend is not None:
        aliases = _filter_aliases_by_backend(aliases, model_deck=model_deck, model_type=model_type, backend=backend)

    return aliases


def _build_waterfalls_for_category(
    *,
    model_deck: ModelDeck,
    category: ModelCategory,
    backend: str | None,
) -> dict[str, list[str]]:
    """Build the waterfalls dict for a given category, optionally filtered by backend."""
    model_type = CATEGORY_TO_MODEL_TYPE[category]
    _, waterfalls = model_deck.get_aliases_and_waterfalls_for_type(model_type)

    if backend is not None:
        waterfalls = _filter_waterfalls_by_backend(waterfalls, model_deck=model_deck, model_type=model_type, backend=backend)

    return waterfalls


def list_models(
    *,
    categories: list[ModelCategory] | None = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """List available model presets, aliases, and waterfalls.

    Args:
        categories: Filter by model category. None or empty means all categories.
        backend: Filter by backend name. None means no filtering.

    Returns:
        Dict with presets, aliases, and waterfalls keyed by category.
    """
    model_deck = get_model_deck()

    presets: dict[str, list[dict[str, Any]]] = {}
    aliases: dict[str, dict[str, str]] = {}
    waterfalls: dict[str, dict[str, list[str]]] = {}

    if _should_include(ModelCategory.LLM, categories=categories):
        presets["llm"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.LLM, backend=backend)
        aliases["llm"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.LLM, backend=backend)
        waterfalls["llm"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.LLM, backend=backend)

    if _should_include(ModelCategory.IMG_GEN, categories=categories):
        presets["img_gen"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.IMG_GEN, backend=backend)
        aliases["img_gen"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.IMG_GEN, backend=backend)
        waterfalls["img_gen"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.IMG_GEN, backend=backend)

    if _should_include(ModelCategory.EXTRACT, categories=categories):
        presets["extract"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.EXTRACT, backend=backend)
        aliases["extract"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.EXTRACT, backend=backend)
        waterfalls["extract"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.EXTRACT, backend=backend)

    if _should_include(ModelCategory.SEARCH, categories=categories):
        presets["search"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.SEARCH, backend=backend)
        aliases["search"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.SEARCH, backend=backend)
        waterfalls["search"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.SEARCH, backend=backend)
    if _should_include(ModelCategory.JUDGMENT, categories=categories):
        presets["judgment"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.JUDGMENT, backend=backend)
        aliases["judgment"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.JUDGMENT, backend=backend)
        waterfalls["judgment"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.JUDGMENT, backend=backend)
    if _should_include(ModelCategory.TRANSCRIPTION, categories=categories):
        presets["transcription"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.TRANSCRIPTION, backend=backend)
        aliases["transcription"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.TRANSCRIPTION, backend=backend)
        waterfalls["transcription"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.TRANSCRIPTION, backend=backend)
    if _should_include(ModelCategory.SPEECH_GEN, categories=categories):
        presets["speech_gen"] = _build_presets_for_category(model_deck=model_deck, category=ModelCategory.SPEECH_GEN, backend=backend)
        aliases["speech_gen"] = _build_aliases_for_category(model_deck=model_deck, category=ModelCategory.SPEECH_GEN, backend=backend)
        waterfalls["speech_gen"] = _build_waterfalls_for_category(model_deck=model_deck, category=ModelCategory.SPEECH_GEN, backend=backend)

    return {
        "presets": presets,
        "aliases": aliases,
        "waterfalls": waterfalls,
    }


CATEGORY_DISPLAY_NAMES: dict[str, str] = {
    "llm": "LLM",
    "img_gen": "Image Generation",
    "extract": "Extract",
    "search": "Search",
    "judgment": "Judgment",
    "transcription": "Transcription",
    "speech_gen": "Speech Generation",
}


def format_models_markdown(result: dict[str, Any]) -> str:
    """Format the models result dict as markdown with bullet points."""
    lines: list[str] = ["# Available Models"]

    presets: dict[str, list[dict[str, Any]]] = result["presets"]
    aliases: dict[str, dict[str, str]] = result["aliases"]
    waterfalls: dict[str, dict[str, list[str]]] = result["waterfalls"]

    for category_key, display_name in CATEGORY_DISPLAY_NAMES.items():
        cat_presets = presets.get(category_key, [])
        cat_aliases = aliases.get(category_key, {})
        cat_waterfalls = waterfalls.get(category_key, {})

        if not cat_presets and not cat_aliases and not cat_waterfalls:
            continue

        lines.append(f"\n## {display_name}")

        if cat_presets:
            lines.append("\n### Presets")
            lines.append("\nPresets are the preferred way to specify models — each preset bundles a model with relevant settings.\n")
            for preset in cat_presets:
                description = preset.get("description", "")
                if description:
                    lines.append(f"- ${preset['name']}: {description}")
                else:
                    lines.append(f"- ${preset['name']}")

        if cat_aliases:
            lines.append("\n### Aliases")
            lines.append(
                "\nAliases provide stable names that can be retargeted when new models come out, so pipelines stay up to date without edits.\n"
            )
            for alias_name, alias_target in cat_aliases.items():
                lines.append(f"- @{alias_name} \u2192 {alias_target}")

        if cat_waterfalls:
            lines.append("\n### Waterfalls")
            lines.append("\nWaterfalls define ordered fallback chains — if the first model is unavailable, the next one is tried automatically.\n")
            for waterfall_name, fallback_list in cat_waterfalls.items():
                chain = " \u2192 ".join(fallback_list)
                lines.append(f"- ~{waterfall_name}: {chain}")

    return "\n".join(lines)
