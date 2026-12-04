"""Parity guard for the parked deck variants under `pipelex/kit/deck_variants/`.

Nothing loads a variant at runtime, so nothing else would notice it rotting. This module loads
every variant through the same loader the runtime uses and holds it to the shipped deck two ways:

- the same alias, preset and waterfall names, per model family, except for the names the shipped
  deck deliberately dropped, which are listed here by variant;
- every model the variant names and the shipped deck does not is still declared by one of the
  kit's backend files, as the model type of the family that names it, because handle retirement is
  how a parked deck actually goes stale. A handle names one model per model type, so a handle
  declared only as another type does not count.

The second check is scoped to the models only the variant names. A handle the shipped deck names
too is not held to them here: it is already exercised at boot, and the shipped deck's default
aliases have their own guard in `test_shipped_deck_defaults.py`.
"""

from collections.abc import Mapping
from pathlib import Path

import pytest

from pipelex.cogt.doc_gen.doc_gen_setting import DocGenModelChoice, DocGenSetting
from pipelex.cogt.extract.extract_setting import ExtractModelChoice, ExtractSetting
from pipelex.cogt.img_gen.img_gen_setting import ImgGenModelChoice, ImgGenSetting
from pipelex.cogt.judgment.judgment_setting import JudgmentModelChoice, JudgmentSetting
from pipelex.cogt.llm.llm_setting import LLMModelChoice, LLMSetting
from pipelex.cogt.model_backends.model_spec_document import list_declared_model_specs
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.deck_manifest import KitManagedArea, kit_deck_dir, list_managed_kit_files
from pipelex.cogt.models.model_deck import (
    DocGenDeckBlueprint,
    ExtractDeckBlueprint,
    ImgGenDeckBlueprint,
    JudgmentDeckBlueprint,
    LLMDeckBlueprint,
    ModelDeckBlueprint,
    SearchDeckBlueprint,
    SpeechGenDeckBlueprint,
    TranscriptionDeckBlueprint,
)
from pipelex.cogt.models.model_deck_loader import load_model_deck_blueprint
from pipelex.cogt.models.model_reference import ModelReference, ModelReferenceKind
from pipelex.cogt.search.search_setting import SearchModelChoice, SearchSetting
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenModelChoice, SpeechGenSetting
from pipelex.cogt.transcription.transcription_setting import TranscriptionModelChoice, TranscriptionSetting
from pipelex.kit.paths import get_kit_configs_dir, get_kit_deck_variants_dir
from pipelex.tools.misc.toml_utils import load_toml_from_path

# A vocabulary coordinate: the model family, then the kind of name within it.
DeckFamilyBlueprint = (
    LLMDeckBlueprint
    | ExtractDeckBlueprint
    | ImgGenDeckBlueprint
    | SearchDeckBlueprint
    | DocGenDeckBlueprint
    | JudgmentDeckBlueprint
    | TranscriptionDeckBlueprint
    | SpeechGenDeckBlueprint
)
# A model a deck names or a backend declares: a handle names one model per model type, so the pair is the identity.
DeclaredModel = tuple[ModelType, str]

# The model type each family of the deck asks its models for.
FAMILY_MODEL_TYPES: dict[str, ModelType] = {
    "llm": ModelType.LLM,
    "extract": ModelType.TEXT_EXTRACTOR,
    "img_gen": ModelType.IMG_GEN,
    "search": ModelType.SEARCH,
    "doc_gen": ModelType.DOC_GEN,
    "judgment": ModelType.JUDGMENT,
    "transcription": ModelType.TRANSCRIPTION,
    "speech_gen": ModelType.SPEECH_GEN,
}
VocabularyKey = tuple[str, str]
Vocabulary = dict[VocabularyKey, set[str]]
PermittedDrops = Mapping[VocabularyKey, frozenset[str]]

# Names the shipped deck deliberately no longer defines, per variant directory. Each one must be
# present in the variant and absent from the shipped deck, so an entry that goes stale fails too.
# A variant absent from this mapping is held to strict equality.
PERMITTED_DROPS_BY_VARIANT: dict[str, PermittedDrops] = {
    "multi_provider": {
        ("llm", "aliases"): frozenset({"best-claude", "best-mistral"}),
    },
}


def list_variant_dirs() -> list[Path]:
    """Every parked variant directory, sorted, skipping Python cruft."""
    variants_root = Path(str(get_kit_deck_variants_dir()))
    return sorted(entry for entry in variants_root.iterdir() if entry.is_dir() and not entry.name.startswith("__"))


def extract_vocabulary(blueprint: ModelDeckBlueprint) -> Vocabulary:
    """The alias, preset and waterfall names a deck defines, per model family."""
    family_blueprints: dict[str, DeckFamilyBlueprint] = {
        "llm": blueprint.llm,
        "extract": blueprint.extract,
        "img_gen": blueprint.img_gen,
        "search": blueprint.search,
        "doc_gen": blueprint.doc_gen,
        "judgment": blueprint.judgment,
        "transcription": blueprint.transcription,
        "speech_gen": blueprint.speech_gen,
    }
    vocabulary: Vocabulary = {}
    for family, family_blueprint in family_blueprints.items():
        vocabulary[family, "aliases"] = set(family_blueprint.aliases)
        vocabulary[family, "presets"] = set(family_blueprint.presets)
        vocabulary[family, "waterfalls"] = set(family_blueprint.waterfalls)
    return vocabulary


def compare_vocabularies(*, shipped: Vocabulary, variant: Vocabulary, permitted_drops: PermittedDrops) -> list[str]:
    """Every way the variant's vocabulary differs from the shipped deck's, as readable sentences."""
    differences: list[str] = []
    for key in sorted(shipped.keys() | variant.keys()):
        family, kind = key
        shipped_names = shipped.get(key, set())
        variant_names = variant.get(key, set())
        dropped = permitted_drops.get(key, frozenset())

        for name in sorted(dropped):
            if name not in variant_names:
                differences.append(f"{family}.{kind}: '{name}' is a permitted drop but the variant does not define it")
            if name in shipped_names:
                differences.append(f"{family}.{kind}: '{name}' is a permitted drop but the shipped deck still defines it")
        for name in sorted(shipped_names - variant_names):
            differences.append(f"{family}.{kind}: '{name}' is in the shipped deck but missing from the variant")
        for name in sorted(variant_names - shipped_names - dropped):
            differences.append(f"{family}.{kind}: '{name}' is in the variant but not in the shipped deck, and is not a permitted drop")
    return differences


def load_deck_from_dir(deck_dir: Path, *, filenames: list[str]) -> ModelDeckBlueprint:
    """Load the named deck files from a directory, the way the runtime loads a deck."""
    return load_model_deck_blueprint([str(deck_dir / filename) for filename in sorted(filenames)])


def list_declared_backend_models() -> set[DeclaredModel]:
    """Every model the kit's backend files declare, as its model type and its handle, read as the loader reads a file."""
    backends_dir = Path(str(get_kit_configs_dir())) / "inference" / "backends"
    declared_models: set[DeclaredModel] = set()
    for backend_path in sorted(backends_dir.glob("*.toml")):
        backend_dict = load_toml_from_path(str(backend_path))
        declared_models.update((ModelType(declared.model_type), declared.handle) for declared in list_declared_model_specs(document=backend_dict))
    return declared_models


def list_choice_default_references(blueprint: ModelDeckBlueprint) -> list[tuple[ModelType, str]]:
    """The reference each family's default choice names, with that family's model type: a setting's model, or the reference the deck wrote."""
    choices: list[
        tuple[
            ModelType,
            LLMModelChoice
            | ExtractModelChoice
            | ImgGenModelChoice
            | SearchModelChoice
            | DocGenModelChoice
            | JudgmentModelChoice
            | TranscriptionModelChoice
            | SpeechGenModelChoice,
        ]
    ] = [
        (ModelType.LLM, blueprint.llm.choice_defaults.for_text),
        (ModelType.LLM, blueprint.llm.choice_defaults.for_object),
        (ModelType.TEXT_EXTRACTOR, blueprint.extract.choice_default),
        (ModelType.IMG_GEN, blueprint.img_gen.choice_default),
        (ModelType.SEARCH, blueprint.search.choice_default),
        *((ModelType.DOC_GEN, choice) for choice in blueprint.doc_gen.choice_defaults.values()),
    ]
    # The judgment, transcription and speech generation families may have no default, since none of their models is served out of the box.
    if blueprint.judgment.choice_default is not None:
        choices.append((ModelType.JUDGMENT, blueprint.judgment.choice_default))
    if blueprint.transcription.choice_default is not None:
        choices.append((ModelType.TRANSCRIPTION, blueprint.transcription.choice_default))
    if blueprint.speech_gen.choice_default is not None:
        choices.append((ModelType.SPEECH_GEN, blueprint.speech_gen.choice_default))
    references: list[tuple[ModelType, str]] = []
    for model_type, choice in choices:
        match choice:
            case (
                LLMSetting()
                | ExtractSetting()
                | ImgGenSetting()
                | SearchSetting()
                | DocGenSetting()
                | JudgmentSetting()
                | TranscriptionSetting()
                | SpeechGenSetting()
            ):
                references.append((model_type, choice.model))
            case ModelReference():
                references.append((model_type, choice.raw))
            case str():
                references.append((model_type, choice))
    return references


def extract_named_models(blueprint: ModelDeckBlueprint) -> set[DeclaredModel]:
    """Every concrete model a deck names, from its alias targets, its waterfall entries, its presets' models and its default choices.

    Each handle comes with the model type of the family that names it, which is the type a lookup asks
    for. A reference naming an alias, a preset or a waterfall carries no handle of its own: it resolves
    through one of the collections this function reads directly. A waterfall's own entries do carry
    handles, which is why they are read here and not only through whatever names the waterfall, and so
    does a default choice that names a model directly.
    """
    family_blueprints: list[tuple[ModelType, DeckFamilyBlueprint]] = [
        (ModelType.LLM, blueprint.llm),
        (ModelType.TEXT_EXTRACTOR, blueprint.extract),
        (ModelType.IMG_GEN, blueprint.img_gen),
        (ModelType.SEARCH, blueprint.search),
        (ModelType.DOC_GEN, blueprint.doc_gen),
        (ModelType.JUDGMENT, blueprint.judgment),
        (ModelType.TRANSCRIPTION, blueprint.transcription),
        (ModelType.SPEECH_GEN, blueprint.speech_gen),
    ]
    references: list[tuple[ModelType, str]] = []
    for model_type, family_blueprint in family_blueprints:
        references.extend((model_type, target) for target in family_blueprint.aliases.values())
        for waterfall_entries in family_blueprint.waterfalls.values():
            references.extend((model_type, entry) for entry in waterfall_entries)
        references.extend((model_type, setting.model) for setting in family_blueprint.presets.values())
    references.extend(list_choice_default_references(blueprint))
    named_models: set[DeclaredModel] = set()
    for model_type, reference in references:
        parsed = ModelReference.parse(reference)
        match parsed.kind:
            case ModelReferenceKind.HANDLE:
                named_models.add((model_type, parsed.name))
            case ModelReferenceKind.ALIAS | ModelReferenceKind.WATERFALL | ModelReferenceKind.PRESET:
                continue
    return named_models


def make_vocabulary(*, aliases: set[str], presets: set[str]) -> Vocabulary:
    """A minimal single-family vocabulary, for the comparator's own tests."""
    return {("llm", "aliases"): aliases, ("llm", "presets"): presets, ("llm", "waterfalls"): set()}


class TestDeckVariants:
    def test_at_least_one_variant_exists(self):
        """Without this, the parametrized parity test would pass by running zero cases."""
        assert list_variant_dirs(), "No deck variant found under pipelex/kit/deck_variants/"

    @pytest.mark.parametrize("variant_dir", list_variant_dirs(), ids=lambda path: path.name)
    def test_variant_ships_the_same_deck_files(self, variant_dir: Path):
        variant_filenames = {entry.name for entry in variant_dir.iterdir() if entry.is_file() and entry.suffix == ".toml"}
        assert variant_filenames == set(list_managed_kit_files(area=KitManagedArea.DECK)), (
            f"Variant '{variant_dir.name}' does not hold the same numbered deck files as the kit's shipped deck"
        )

    @pytest.mark.parametrize("variant_dir", list_variant_dirs(), ids=lambda path: path.name)
    def test_variant_matches_the_shipped_vocabulary(self, variant_dir: Path):
        managed_filenames = list(list_managed_kit_files(area=KitManagedArea.DECK))
        shipped_blueprint = load_deck_from_dir(kit_deck_dir(), filenames=managed_filenames)
        variant_blueprint = load_deck_from_dir(variant_dir, filenames=managed_filenames)

        differences = compare_vocabularies(
            shipped=extract_vocabulary(shipped_blueprint),
            variant=extract_vocabulary(variant_blueprint),
            permitted_drops=PERMITTED_DROPS_BY_VARIANT.get(variant_dir.name, {}),
        )
        assert not differences, f"Variant '{variant_dir.name}' has drifted from the shipped deck:\n" + "\n".join(differences)

    @pytest.mark.parametrize("variant_dir", list_variant_dirs(), ids=lambda path: path.name)
    def test_variant_only_handles_are_still_declared_by_a_backend(self, variant_dir: Path):
        """Name parity says nothing about a handle that was retired from the backends underneath it."""
        managed_filenames = list(list_managed_kit_files(area=KitManagedArea.DECK))
        shipped_models = extract_named_models(load_deck_from_dir(kit_deck_dir(), filenames=managed_filenames))
        variant_models = extract_named_models(load_deck_from_dir(variant_dir, filenames=managed_filenames))

        variant_only_models = variant_models - shipped_models
        assert variant_only_models, f"Variant '{variant_dir.name}' names no handle of its own, which makes this guard vacuous"

        declared_models = list_declared_backend_models()
        undeclared = sorted(f"{handle} ({model_type})" for model_type, handle in variant_only_models if (model_type, handle) not in declared_models)
        assert not undeclared, f"Variant '{variant_dir.name}' names models no backend file declares any more: {', '.join(undeclared)}"

    def test_a_handle_declared_as_another_type_only_does_not_count(self):
        """A handle names one model per model type: an image model's name does not serve an LLM lookup."""
        declared_models = list_declared_backend_models()
        img_gen_handles = sorted(handle for model_type, handle in declared_models if model_type == ModelType.IMG_GEN)
        img_gen_only_handle = next(handle for handle in img_gen_handles if (ModelType.LLM, handle) not in declared_models)

        assert (ModelType.IMG_GEN, img_gen_only_handle) in declared_models
        assert (ModelType.LLM, img_gen_only_handle) not in declared_models

    def test_handle_collection_reads_waterfall_entries(self):
        """A handle a deck names only inside a waterfall must still reach the retirement check above.

        Nothing else in this module would notice the collector skipping them, and the guard would
        go quietly blind to every handle a variant names only inside a waterfall.
        """
        blueprint = load_deck_from_dir(kit_deck_dir(), filenames=list(list_managed_kit_files(area=KitManagedArea.DECK)))
        probe_model = (ModelType.LLM, "handle-named-only-by-a-waterfall")
        assert probe_model not in extract_named_models(blueprint)

        blueprint.llm.waterfalls["waterfall-parity-probe"] = [probe_model[1]]
        assert probe_model in extract_named_models(blueprint), "A handle named inside a waterfall escaped the handle collection"

    def test_handle_collection_reads_default_choices(self):
        """A handle a deck names only as a family's default choice must still reach the retirement check above."""
        blueprint = load_deck_from_dir(kit_deck_dir(), filenames=list(list_managed_kit_files(area=KitManagedArea.DECK)))
        probe_model = (ModelType.DOC_GEN, "handle-named-only-by-a-default")
        assert probe_model not in extract_named_models(blueprint)

        blueprint.doc_gen.choice_defaults["xlsx.layout"] = ModelReference.parse(probe_model[1])
        assert probe_model in extract_named_models(blueprint), "A handle named as a default choice escaped the handle collection"

    def test_handle_collection_reads_the_judgment_family(self):
        """A handle a deck names only as a judgment alias must still reach the retirement check above, as a judgment model."""
        blueprint = load_deck_from_dir(kit_deck_dir(), filenames=list(list_managed_kit_files(area=KitManagedArea.DECK)))
        probe_model = (ModelType.JUDGMENT, "handle-named-only-by-a-judgment-alias")
        assert probe_model not in extract_named_models(blueprint)

        blueprint.judgment.aliases["judgment-parity-probe"] = probe_model[1]
        assert probe_model in extract_named_models(blueprint), "A handle named by a judgment alias escaped the handle collection"
        assert ("judgment", "aliases") in extract_vocabulary(blueprint)

    def test_comparator_reports_a_preset_the_variant_is_missing(self):
        differences = compare_vocabularies(
            shipped=make_vocabulary(aliases={"default-general"}, presets={"writing-factual", "vision"}),
            variant=make_vocabulary(aliases={"default-general"}, presets={"writing-factual"}),
            permitted_drops={},
        )
        assert differences == ["llm.presets: 'vision' is in the shipped deck but missing from the variant"]

    def test_comparator_reports_an_alias_only_the_variant_has(self):
        differences = compare_vocabularies(
            shipped=make_vocabulary(aliases={"default-general"}, presets=set()),
            variant=make_vocabulary(aliases={"default-general", "best-claude"}, presets=set()),
            permitted_drops={},
        )
        assert differences == ["llm.aliases: 'best-claude' is in the variant but not in the shipped deck, and is not a permitted drop"]

    def test_comparator_accepts_a_declared_drop(self):
        differences = compare_vocabularies(
            shipped=make_vocabulary(aliases={"default-general"}, presets=set()),
            variant=make_vocabulary(aliases={"default-general", "best-claude"}, presets=set()),
            permitted_drops={("llm", "aliases"): frozenset({"best-claude"})},
        )
        assert differences == []

    def test_comparator_reports_a_drop_the_shipped_deck_still_defines(self):
        differences = compare_vocabularies(
            shipped=make_vocabulary(aliases={"default-general", "best-claude"}, presets=set()),
            variant=make_vocabulary(aliases={"default-general", "best-claude"}, presets=set()),
            permitted_drops={("llm", "aliases"): frozenset({"best-claude"})},
        )
        assert differences == ["llm.aliases: 'best-claude' is a permitted drop but the shipped deck still defines it"]

    def test_comparator_reports_a_drop_the_variant_does_not_define(self):
        differences = compare_vocabularies(
            shipped=make_vocabulary(aliases={"default-general"}, presets=set()),
            variant=make_vocabulary(aliases={"default-general"}, presets=set()),
            permitted_drops={("llm", "aliases"): frozenset({"best-mistral"})},
        )
        assert differences == ["llm.aliases: 'best-mistral' is a permitted drop but the variant does not define it"]
