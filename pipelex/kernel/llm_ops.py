"""LLM operator semantics: deck resolution, generation, memory write-back.

These are the functions the interpreter's `PipeLLM` and `PipeStructure` call, and the ones a
programmatic caller invokes on a `RuntimeBoot`-only process. They read the runtime hub for the
services a runtime boot stands up (the model deck, the content generator) — sanctioned kernel
internals — and take everything else as an explicit argument.

Two seams are deliberately *not* here, because they are the caller's job by construction:

- **Text-vs-object dispatch.** The two entry points below are that fork made explicit. Deciding
  which one a step wants is a question about the declared output concept, and answering it is what
  a loaded library is for.
- **Error context.** These functions raise the same cogt-level errors the code they were extracted
  from raised — `LLMCompletionError` from a generation call, `ValidationError` from constructing the
  output class. The interpreter re-wraps them into `PipeRunError` with the pipe stack, exactly as it
  always has; the kernel has no pipe to name.
"""

from functools import partial
from typing import Any, NamedTuple

from pipelex import log
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.exceptions import (
    LLMCapabilityError,
    LLMReasoningLevelsError,
    LLMSettingRefusedError,
    ModelChoiceNotFoundError,
    ModelNotFoundError,
)
from pipelex.cogt.llm.llm_prompt_trace import LLMPromptTrace
from pipelex.cogt.llm.llm_setting import LLMModelChoice, LLMSetting
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.unrendered_llm_prompt import UnrenderedLLMPrompt
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_deck import resolve_deck_choice
from pipelex.cogt.models.model_reference import ModelReferenceKind, ensure_model_reference
from pipelex.cogt.templating.template_rendering import render_template
from pipelex.config import get_config
from pipelex.core.concepts.concept import Concept
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.document_conversion_ops import readable_prompt_documents
from pipelex.kernel.llm_prompt_content import LlmPromptContent, prepare_llm_prompt
from pipelex.kernel.llm_results import LlmObjectResult, LlmTextResult, StructuringPath
from pipelex.kernel.memory_ops import store_result
from pipelex.runtime_hub import get_content_generator, get_inference_backend_registry, get_model_deck
from pipelex.system.exceptions import MissingDependencyError
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.telemetry.otel_constants import GenAISpanAttr
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.jinja2.template_owner import TemplateOwner
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.typing.structure_printer import StructurePrinter


def resolve_llm_setting_for_text(*, llm_choice: LLMModelChoice | None = None) -> LLMSetting:
    """The deck chain for a text output: the step's own choice, then the deck's override, then its default.

    A choice the step names that the deck does not resolve is the method's, `model.unknown`; the deck's own override
    or default is the deployment's, `ModelDeckChoiceUnresolvedError`.
    """
    model_deck = get_model_deck()
    if llm_choice:
        return model_deck.get_llm_setting(llm_choice=llm_choice)
    if override := model_deck.llm_choice_overrides.for_text:
        return resolve_deck_choice(deck_setting="llm.choice_overrides.for_text", resolve=partial(model_deck.get_llm_setting, llm_choice=override))
    return resolve_deck_choice(
        deck_setting="llm.choice_defaults.for_text",
        resolve=partial(model_deck.get_llm_setting, llm_choice=model_deck.llm_choice_defaults.for_text),
    )


def resolve_llm_setting_for_object(*, llm_choice: LLMModelChoice | None = None, llm_choice_for_text: LLMModelChoice | None = None) -> LLMSetting:
    """The deck chain for a structured output.

    One rung longer than the text chain, and the extra rung is the point: a step that names a model
    for text only still generates its objects with that model, so `llm_choice_for_text` is consulted
    before the deck's own object override. A caller with no text choice (a step that only ever
    produces objects) leaves it unset and gets the plain override-then-default chain.

    Either choice of the step's that the deck does not resolve is the method's, `model.unknown`; the deck's own
    override or default is the deployment's, `ModelDeckChoiceUnresolvedError`.
    """
    model_deck = get_model_deck()
    if step_choice := llm_choice or llm_choice_for_text:
        return model_deck.get_llm_setting(llm_choice=step_choice)
    if override := model_deck.llm_choice_overrides.for_object:
        return resolve_deck_choice(deck_setting="llm.choice_overrides.for_object", resolve=partial(model_deck.get_llm_setting, llm_choice=override))
    return resolve_deck_choice(
        deck_setting="llm.choice_defaults.for_object",
        resolve=partial(model_deck.get_llm_setting, llm_choice=model_deck.llm_choice_defaults.for_object),
    )


def served_llm_model(*, model_handle: str) -> InferenceModelSpec | None:
    """The spec of the LLM a handle resolves to on this boot, `None` when no backend serves one.

    An alias resolves to its target, a waterfall to its first member the deck serves, exactly as a run
    resolves them. The deck answers `None` for a handle it does not serve, but raises for a waterfall
    none of whose models it serves, or whose fallbacks are disabled: here the two mean the same thing.
    """
    try:
        return get_model_deck().get_optional_inference_model(model_handle=model_handle, model_type=ModelType.LLM)
    except ModelNotFoundError:
        return None


def check_llm_setting_with_served_model(*, llm_setting: LLMSetting, is_structured: bool) -> None:
    """Refuse an LLM setting the model it resolves to refuses, before a run spends anything.

    The model's spec is checked by the request check its backend registered, which is the check its
    worker runs before every call, with the job params the setting gives once the model's constraints
    are applied: a reasoning setting the model's thinking mode refuses, a reasoning budget where it takes
    only an effort, a thinking budget its max_tokens cannot hold, or a structured output its worker cannot
    generate. A backend that registered no check is held to the rule every worker shares. A model no
    backend serves on this boot, or whose backend's SDK is not installed, is left to the run, whose
    refusal names it.

    Args:
        llm_setting: The setting a step generates with, its model a handle, an alias or a waterfall.
        is_structured: Whether the step generates a structured output rather than text.

    Raises:
        LLMSettingRefusedError: A built-in worker's refusal, naming the model by its deck handle and what it refuses, or a
            model whose backend file declares a reasoning level its provider has no word for.
        LLMCapabilityError: An external plugin's refusal, as the plugin raised it.

    """
    inference_model = served_llm_model(model_handle=llm_setting.model)
    if inference_model is None:
        return
    job_params = llm_setting.make_llm_job_params()
    job_params = LLMWorkerAbstract.constrained_job_params(inference_model=inference_model, job_params=job_params) or job_params
    registered_check = get_inference_backend_registry().lookup_llm_request_check(sdk=inference_model.sdk)
    check_request = registered_check.check if registered_check else LLMWorkerAbstract.check_request
    try:
        check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)
    except MissingDependencyError:
        # The backend's SDK is not installed here, so no worker for the model can be built: the run says so
        log.verbose(
            "The model's settings were not checked: its backend's SDK is not installed",
            fields={
                "model_handle": inference_model.name,
                "backend_name": inference_model.backend_name,
                "sdk": inference_model.sdk,
                # The model keys of the LLM span and of the fixed-temperature warning, with the same meanings
                GenAISpanAttr.REQUEST_MODEL: inference_model.model_id,
                GenAISpanAttr.RESPONSE_MODEL: inference_model.model_id,
            },
        )
    except LLMReasoningLevelsError as misdeclared:
        # The model's backend file names a reasoning level its provider has no word for: the step's setting is not at
        # fault, but the step cannot run on the model, so it is refused as the model's, by its handle, with the remedy.
        msg = f"{str(misdeclared).replace(inference_model.desc, inference_model.name)}. Correct `reasoning_levels` in the model's backend file"
        raise LLMSettingRefusedError(msg).with_params(model=inference_model.name, capability="reasoning_levels") from misdeclared
    except LLMCapabilityError as refusal:
        if registered_check and not registered_check.is_builtin:
            # An external plugin's text may carry what it keeps private: it rides only the operator's diagnostics
            raise
        # A built-in worker names the model by its description, which carries the SDK, the backend and the
        # provider's model id: the caller who wrote the setting knows the model by its deck handle alone.
        msg = str(refusal).replace(inference_model.desc, inference_model.name)
        # The model by its handle, and the capability the worker's refusal named, which a caller reads alike.
        capability = refusal.given_params.get("capability")
        raise LLMSettingRefusedError(msg).with_params(model=inference_model.name, capability=capability) from refusal


# A resolution chain is at most a handful of hops (preset -> alias -> handle); this only
# has to stop a malformed deck that points an alias back at itself.
_MAX_MODEL_RESOLUTION_HOPS = 8


def concrete_llm_model_handle(model: str) -> str:
    """Resolve an LLM model reference down to a concrete handle, for display.

    ``ModelDeck.get_llm_setting`` advances exactly ONE hop, and a preset's own model
    field is frequently another alias — `$writing-factual` yields `@default-premium`,
    not `claude-4.7-opus`. That is invisible during a real run, where the remaining hops
    happen inside the call, but it means a DRY run can only ever report a half-resolved
    handle. Following the chain here makes the answer to "which model does this pipe
    use" identical whether or not the pipe ran.

    A WATERFALL is returned as-is and deliberately so: which of its models serves a call
    depends on availability at that moment, so there is no answer to give in advance —
    and inventing one would be worse than naming the waterfall.

    Never raises: an unknown reference is returned unchanged. This feeds an
    observability field, and a graph must not fail to assemble because a deck entry is
    missing.
    """
    model_deck = get_model_deck()
    seen: set[str] = set()
    current = model
    for _hop in range(_MAX_MODEL_RESOLUTION_HOPS):
        reference = ensure_model_reference(current)
        match reference.kind:
            case ModelReferenceKind.PRESET | ModelReferenceKind.ALIAS:
                if current in seen:
                    # DEBUG, not WARNING: this only feeds a display field, and a run that uses the reference meets
                    # the same deck through the model deck's own resolution, which reports it there
                    log.debug(
                        "A model reference leads back to itself, so it is reported unresolved",
                        fields={"model_handle": model, "revisited_model_handle": current},
                    )
                    return current
                seen.add(current)
                try:
                    setting = model_deck.get_llm_setting(llm_choice=current)
                except ModelChoiceNotFoundError:
                    return current
                if setting.model == current:
                    return current
                current = setting.model
            case ModelReferenceKind.WATERFALL | ModelReferenceKind.HANDLE:
                return current
    log.debug(
        "A model reference did not resolve within the hop limit, so it is reported unresolved",
        fields={"model_handle": model, "hop_count": _MAX_MODEL_RESOLUTION_HOPS},
    )
    return current


async def derive_structure_prompt(*, output_class: type[StuffContent], templating_style: TemplatingStyle) -> str | None:
    """Render the structure-description prompt for an output class.

    Derived from the class in hand — no concept-to-class registry hop, because the caller already
    holds the class. Returns `None` when structure prompts are disabled in config, or when the class
    has no printable structure (a bare text content has none).

    It renders under a style like every other prompt fragment: the shipped template uses no tagging
    filter, but the template is config-editable, and one that reached this render style-less could
    not use one at all. The template is Pipelex's own, not the method's, so a failure to render it is
    ours, ``runtime.unexpected``, never the method's ``method.template_invalid``.
    """
    llm_config = get_config().inference.llm
    if not llm_config.is_structure_prompt_enabled:
        return None
    class_structure = StructurePrinter().get_type_structure(tp=output_class, base_class=StuffContent)
    if not class_structure:
        return None
    return await render_template(
        template=llm_config.get_template(template_name="output_structure_prompt"),
        category=TemplateCategory.LLM_PROMPT,
        context={"class_structure_str": "\n".join(class_structure)},
        templating_style=templating_style,
        template_owner=TemplateOwner.PIPELEX,
    )


class GeneratedObjectContent(NamedTuple):
    """The object a step generated, and the trace of the prompt its leaf rendered to generate it."""

    content: StuffContent
    rendered_prompt: LLMPromptTrace


async def generate_object_content(
    *,
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
    unrendered_prompt: UnrenderedLLMPrompt,
    llm_setting: LLMSetting,
    output_class: type[StuffContent],
    is_multiple_output: bool = False,
    fixed_nb_output: int | None = None,
) -> GeneratedObjectContent:
    """Generate one object, or a `ListContent` of them when several were asked for, from a prompt its leaf renders.

    Takes the concrete class rather than a name: it is threaded straight through to the content
    generator, so nothing rebuilds a class from a schema when the class already exists. The schema
    round-trip further down still serves the distributed-activity boundary and is untouched.
    """
    with job_metadata.log_context():
        content_generator = get_content_generator()
        if is_multiple_output:
            object_list_generation = await content_generator.make_object_list(
                job_metadata=job_metadata,
                cogt_run_params=cogt_run_params,
                object_class=output_class,
                unrendered_prompt=unrendered_prompt,
                llm_setting_for_object_list=llm_setting,
                nb_items=fixed_nb_output,
            )
            return GeneratedObjectContent(
                content=ListContent(items=object_list_generation.generated_objects),
                rendered_prompt=object_list_generation.rendered_prompt,
            )

        object_generation = await content_generator.make_object(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            object_class=output_class,
            unrendered_prompt=unrendered_prompt,
            llm_setting_for_object=llm_setting,
        )
        return GeneratedObjectContent(content=object_generation.generated_object, rendered_prompt=object_generation.rendered_prompt)


def output_content_of_generated_text(*, output_class: type[StuffContent], text_content: TextContent) -> StuffContent:
    """The step's output content holding a generated text as the leaf returned it: inline, or its stored reference.

    `model_validate` rather than `output_class(text=...)`: the class arrives typed as `type[StuffContent]`, whose declared
    fields do not include `text`, the subclasses that a Text-compatible concept resolves to carry it. Validation, and the
    `ValidationError` a mismatch raises, are identical either way. A text the leaf stored in this process is still loaded,
    and stays so in the output content, so a reader here reads it without loading it again.

    Raises:
        ValidationError: The output class does not take the generated text.
    """
    content = output_class.model_validate(text_content.model_dump())
    if isinstance(content, TextContent) and text_content.is_stored and text_content.is_loaded:
        content.accept_loaded_text(text=text_content.require_text())
    return content


async def run_llm_text(
    *,
    memory: WorkingMemory,
    prompt_content: LlmPromptContent,
    llm_setting: LLMSetting,
    concept: Concept,
    output_class: type[StuffContent],
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
    templating_style: TemplatingStyle,
    extra_params: dict[str, Any] | None = None,
    result_name: str | None = None,
    result_code: str | None = None,
) -> LlmTextResult:
    """A whole LLM step with a text output: assemble, generate, store, report.

    `templating_style` is an argument because the style is an authoring decision the caller holds —
    what the step declared, resolved against the runtime default — not something derivable here.

    The prompt is prepared here and rendered in the content-generation leaf, which loads the stored
    values it reads: the rendered prompt in the result is the one the leaf returned.
    """
    with job_metadata.log_context():
        unrendered_prompt = prepare_llm_prompt(
            prompt_content=prompt_content,
            memory=memory,
            output_structure_prompt=None,
            extra_params=extra_params,
            templating_style=templating_style,
        )
        unrendered_prompt = await _with_readable_documents(
            unrendered_prompt=unrendered_prompt, llm_setting=llm_setting, job_metadata=job_metadata, cogt_run_params=cogt_run_params
        )
        text_generation = await get_content_generator().make_llm_text(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            unrendered_prompt=unrendered_prompt,
            llm_setting_main=llm_setting,
            output_mime_type=output_class.stored_mime_type if issubclass(output_class, TextContent) else TextContent.stored_mime_type,
        )
        content = output_content_of_generated_text(output_class=output_class, text_content=text_generation.text_content)
        return LlmTextResult(
            memory=store_result(memory=memory, concept=concept, content=content, result_name=result_name, result_code=result_code),
            content=content,
            rendered_prompt=text_generation.rendered_prompt,
            llm_setting=llm_setting,
            structuring_path=StructuringPath.TEXT,
        )


async def run_llm_object(
    *,
    memory: WorkingMemory,
    prompt_content: LlmPromptContent,
    llm_setting: LLMSetting,
    concept: Concept,
    output_class: type[StuffContent],
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
    structure_prompt: str | None = None,
    is_multiple_output: bool = False,
    fixed_nb_output: int | None = None,
    templating_style: TemplatingStyle,
    extra_params: dict[str, Any] | None = None,
    result_name: str | None = None,
    result_code: str | None = None,
) -> LlmObjectResult:
    """A whole LLM step with a structured output: assemble, generate, store, report.

    `structure_prompt` overrides the description the kernel would otherwise derive from
    `output_class`. Leaving it unset is the normal path and is what keeps both callers producing the
    same prompt by default — a prompt supplied only from outside would have left the derivation at
    each caller and let the two defaults fork.
    """
    with job_metadata.log_context():
        output_structure_prompt = (
            structure_prompt
            if structure_prompt is not None
            else await derive_structure_prompt(output_class=output_class, templating_style=templating_style)
        )
        unrendered_prompt = prepare_llm_prompt(
            prompt_content=prompt_content,
            memory=memory,
            output_structure_prompt=output_structure_prompt,
            extra_params=extra_params,
            templating_style=templating_style,
        )
        unrendered_prompt = await _with_readable_documents(
            unrendered_prompt=unrendered_prompt, llm_setting=llm_setting, job_metadata=job_metadata, cogt_run_params=cogt_run_params
        )
        generated = await generate_object_content(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            unrendered_prompt=unrendered_prompt,
            llm_setting=llm_setting,
            output_class=output_class,
            is_multiple_output=is_multiple_output,
            fixed_nb_output=fixed_nb_output,
        )
        return LlmObjectResult(
            memory=store_result(memory=memory, concept=concept, content=generated.content, result_name=result_name, result_code=result_code),
            content=generated.content,
            rendered_prompt=generated.rendered_prompt,
            llm_setting=llm_setting,
            structuring_path=StructuringPath.OBJECT_LIST if is_multiple_output else StructuringPath.OBJECT_DIRECT,
        )


async def _with_readable_documents(
    *, unrendered_prompt: UnrenderedLLMPrompt, llm_setting: LLMSetting, job_metadata: JobMetadata, cogt_run_params: CogtRunParams
) -> UnrenderedLLMPrompt:
    """The prompt with each Office file a model that may serve it cannot read replaced by the file's PDF.

    Every document keeps its place and its token; only what the model input carries changes, never the working memory.
    It runs before the prompt is handed to its leaf, since the conversion is a leaf of its own.
    """
    with job_metadata.log_context():
        registered_documents = list(unrendered_prompt.files.documents.values())
        if not registered_documents:
            return unrendered_prompt
        readable_documents = await readable_prompt_documents(
            documents=registered_documents,
            model_reference=llm_setting.model,
            model_type=ModelType.LLM,
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
        )
        return unrendered_prompt.model_copy(update={"files": unrendered_prompt.files.with_documents(documents=readable_documents)})
