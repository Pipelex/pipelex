"""Model choice validation against the model deck with fuzzy suggestions."""

from typing import NoReturn

from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.doc_gen.doc_gen_setting import DocGenModelChoice, DocGenSetting
from pipelex.cogt.exceptions import ModelChoiceNotFoundError
from pipelex.cogt.extract.extract_setting import ExtractModelChoice, ExtractSetting
from pipelex.cogt.img_gen.img_gen_setting import ImgGenModelChoice, ImgGenSetting
from pipelex.cogt.judgment.judgment_setting import JudgmentModelChoice, JudgmentSetting
from pipelex.cogt.llm.llm_setting import LLMModelChoice, LLMSetting
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_deck import ModelDeck
from pipelex.cogt.models.model_reference import ModelReferenceKind, ensure_model_reference
from pipelex.cogt.models.model_suggestion import suggest_model_alternatives
from pipelex.cogt.search.search_setting import SearchModelChoice, SearchSetting
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenModelChoice, SpeechGenSetting
from pipelex.cogt.transcription.transcription_setting import TranscriptionModelChoice, TranscriptionSetting
from pipelex.runtime_hub import get_model_deck


def _raise_model_choice_not_found(
    msg: str,
    *,
    model_deck: ModelDeck,
    model_type: ModelType,
    raw_choice: str,
    name: str,
    reference_kind: ModelReferenceKind,
    available_options: list[str],
) -> NoReturn:
    """Compute fuzzy suggestions and raise ModelChoiceNotFoundError.

    A bare handle a catalog of this deployment declares as this type, which no enabled backend serves, names a model
    that exists, so its refusal is the deployment's, `model.unavailable` (reason `not_served`); a bare handle the deck
    serves only as other types names a model that exists too, so its refusal is the capability that model lacks,
    `model.capability_unsupported`; any other reference is `model.unknown`, with the deck's close matches.
    """
    suggestions, wrong_sigil_hints, cross_suggestions = suggest_model_alternatives(
        model_deck=model_deck, model_type=model_type, name=name, kind=reference_kind
    )
    not_found = ModelChoiceNotFoundError(
        message=msg,
        model_type=model_type,
        model_choice=raw_choice,
        reference_kind=reference_kind,
        available_options=available_options,
        suggestions=suggestions,
        wrong_sigil_hints=wrong_sigil_hints,
        cross_collection_suggestions=cross_suggestions,
    )
    match reference_kind:
        case ModelReferenceKind.HANDLE:
            if model_deck.is_cataloged_but_unserved(name=name, model_type=model_type):
                raise not_found.with_error_code(CoreCode.MODEL_UNAVAILABLE)
            if model_deck.is_served_only_as_other_types(name=name, model_type=model_type):
                raise not_found.with_error_code(CoreCode.MODEL_CAPABILITY_UNSUPPORTED)
            raise not_found
        case ModelReferenceKind.PRESET | ModelReferenceKind.ALIAS | ModelReferenceKind.WATERFALL:
            raise not_found


def check_llm_choice_with_deck(llm_choice: LLMModelChoice) -> None:
    if isinstance(llm_choice, LLMSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(llm_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.llm_presets:
                return
            msg = f"LLM preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.LLM,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.llm_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.llm_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.LLM,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.llm_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.llm_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.LLM,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.llm_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.LLM):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.LLM)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.LLM,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.LLM),
            )


def check_extract_choice_with_deck(extract_choice: ExtractModelChoice) -> None:
    if isinstance(extract_choice, ExtractSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(extract_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.extract_presets:
                return
            msg = f"Extract preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TEXT_EXTRACTOR,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.extract_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.extract_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TEXT_EXTRACTOR,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.extract_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.extract_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TEXT_EXTRACTOR,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.extract_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.TEXT_EXTRACTOR):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.TEXT_EXTRACTOR)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TEXT_EXTRACTOR,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.TEXT_EXTRACTOR),
            )


def check_search_choice_with_deck(search_choice: SearchModelChoice) -> None:
    if isinstance(search_choice, SearchSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(search_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.search_presets:
                return
            msg = f"Search preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SEARCH,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.search_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.search_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SEARCH,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.search_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.search_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SEARCH,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.search_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.SEARCH):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.SEARCH)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SEARCH,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.SEARCH),
            )


def check_doc_gen_choice_with_deck(*, doc_gen_choice: DocGenModelChoice) -> None:
    if isinstance(doc_gen_choice, DocGenSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(doc_gen_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.doc_gen_presets:
                return
            msg = f"Doc gen preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.DOC_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.doc_gen_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.doc_gen_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.DOC_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.doc_gen_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.doc_gen_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.DOC_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.doc_gen_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.DOC_GEN):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.DOC_GEN)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.DOC_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.DOC_GEN),
            )


def check_judgment_choice_with_deck(judgment_choice: JudgmentModelChoice) -> None:
    if isinstance(judgment_choice, JudgmentSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(judgment_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.judgment_presets:
                return
            msg = f"Judgment preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.JUDGMENT,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.judgment_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.judgment_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.JUDGMENT,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.judgment_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.judgment_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.JUDGMENT,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.judgment_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.JUDGMENT):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.JUDGMENT)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.JUDGMENT,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.JUDGMENT),
            )


def check_transcription_choice_with_deck(transcription_choice: TranscriptionModelChoice) -> None:
    if isinstance(transcription_choice, TranscriptionSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(transcription_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.transcription_presets:
                return
            msg = f"Transcription preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TRANSCRIPTION,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.transcription_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.transcription_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TRANSCRIPTION,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.transcription_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.transcription_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TRANSCRIPTION,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.transcription_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.TRANSCRIPTION):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.TRANSCRIPTION)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.TRANSCRIPTION,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.TRANSCRIPTION),
            )


def check_speech_gen_choice_with_deck(speech_gen_choice: SpeechGenModelChoice) -> None:
    if isinstance(speech_gen_choice, SpeechGenSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(speech_gen_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.speech_gen_presets:
                return
            msg = f"Speech generation preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SPEECH_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.speech_gen_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.speech_gen_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SPEECH_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.speech_gen_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.speech_gen_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SPEECH_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.speech_gen_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.SPEECH_GEN):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.SPEECH_GEN)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.SPEECH_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.SPEECH_GEN),
            )


def check_img_gen_choice_with_deck(img_gen_choice: ImgGenModelChoice) -> None:
    if isinstance(img_gen_choice, ImgGenSetting):
        return

    model_deck = get_model_deck()
    ref = ensure_model_reference(img_gen_choice)

    match ref.kind:
        case ModelReferenceKind.PRESET:
            if ref.name in model_deck.img_gen_presets:
                return
            msg = f"Image generation preset '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.IMG_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.PRESET,
                available_options=list(model_deck.img_gen_presets.keys()),
            )
        case ModelReferenceKind.ALIAS:
            if ref.name in model_deck.img_gen_aliases:
                return
            msg = f"Alias '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.IMG_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.ALIAS,
                available_options=list(model_deck.img_gen_aliases.keys()),
            )
        case ModelReferenceKind.WATERFALL:
            if ref.name in model_deck.img_gen_waterfalls:
                return
            msg = f"Waterfall '{ref.name}' was not found in the model deck"
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.IMG_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.WATERFALL,
                available_options=list(model_deck.img_gen_waterfalls.keys()),
            )
        case ModelReferenceKind.HANDLE:
            if model_deck.is_bare_handle_resolvable(name=ref.name, model_type=ModelType.IMG_GEN):
                return
            msg = model_deck.unresolved_handle_sentence(name=ref.name, model_type=ModelType.IMG_GEN)
            _raise_model_choice_not_found(
                msg,
                model_deck=model_deck,
                model_type=ModelType.IMG_GEN,
                raw_choice=ref.raw,
                name=ref.name,
                reference_kind=ModelReferenceKind.HANDLE,
                available_options=model_deck.inference_models.handles_of_type(model_type=ModelType.IMG_GEN),
            )
