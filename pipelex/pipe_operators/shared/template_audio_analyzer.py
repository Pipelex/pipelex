"""Find the template variables whose path reaches an `Audio`, which no model reads through a template.

No operator that renders a template for a model presents audio to it in this version of the standard (MTHDS
`mthds-format.md`, "No model listens to audio through a template"): a language model reads text, images and documents,
and a recording reaches it only as a transcript. So a template variable whose path reaches an `Audio`, a single value or
a list, is refused when the bundle loads, and the refusal points to PipeTranscribe. What is refused is the path, not the
root input: `$meeting.recording` is refused, while `$meeting.title` is read as text, and so is a field of the recording
itself that holds text, such as `$recording.title`.

A path is followed through what Jinja lets a template write for it: a loop variable stands for an item of the list it
iterates (`{% for meeting in meetings %}{{ meeting.recording }}` reads `meetings[].recording`), a constant subscript
for the field or the item it names (`meeting["recording"]`, `meetings[0].recording`), and a list field typed
`ListContent[Audio]` for its items. A subscript whose key is computed is not followed past it.

The analysis is written to be shared by every such operator, each calling `find_audio_variable_paths` on its templates
and raising its own factory error from the paths it returns. `PipeLLM` calls it today, on its prompt and on the system
prompt it renders, its own or its domain's; the other operators that render a template for a model do not call it yet.
"""

from typing import Any

from jinja2 import nodes
from jinja2.exceptions import TemplateSyntaxError, UndefinedError
from pydantic import BaseModel

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.annotation_shapes import list_item_annotation, strip_optional
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError, Jinja2StuffError
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_parsing import read_jinja2_template
from pipelex.tools.jinja2.jinja2_scopes import LIST_ITEM_SEGMENT, ScopeBindings, resolve_bound_path, walk_template_reads
from pipelex.tools.jinja2.template_category import TemplateCategory


def find_audio_variable_paths(
    *,
    template_source: str,
    input_specs: dict[str, str],
    domain_code: str,
    template_category: TemplateCategory = TemplateCategory.LLM_PROMPT,
) -> list[str]:
    """The paths of the template's variables that reach an `Audio`, single or a list, in the order they are read.

    Args:
        template_source: The authored template, sigils included.
        input_specs: Each input's concept spec, multiplicity and presence marker included (`{"recordings": "Audio[]"}`).
        domain_code: The domain the inputs' concepts resolve in.
        template_category: The category the template is parsed under.

    Returns:
        The paths that reach an `Audio`, each once, as the template writes them (`meeting.recording`, `item.recording`,
        `meetings[0].recording`).

    Raises:
        Jinja2DetectVariablesError: The template does not parse.
    """
    preprocessed = preprocess_template(template_source, declared_inputs=set(input_specs.keys()))
    jinja2_env = make_jinja2_env_without_loader(template_category=template_category)
    try:
        parsed_ast = read_jinja2_template(jinja2_env=jinja2_env, template_source=preprocessed)
    except (Jinja2StuffError, TemplateSyntaxError, UndefinedError) as parse_error:
        msg = f"Jinja2 detect Audio paths — the template does not parse: '{parse_error}', template_category: {template_category}"
        raise Jinja2DetectVariablesError(msg) from parse_error
    audio_paths: list[str] = []

    def collect_audio_path(*, node: nodes.Node, bindings: ScopeBindings) -> bool:
        if not isinstance(node, (nodes.Name, nodes.Getattr, nodes.Getitem)):
            return False
        chain = _read_chain(node=node)
        if chain is None:
            # A chain that starts from a call or a filter, or whose subscript is computed: its parts are walked into
            return False
        name, segments, written = chain
        path = resolve_bound_path(name=name, attributes=segments, bindings=bindings)
        if path is None or path[0] not in input_specs:
            return True
        root_concept = _resolve_concept(concept_spec=input_specs[path[0]], domain_code=domain_code)
        if _path_reaches_audio(segments=path[1:], root_concept=root_concept) and written not in audio_paths:
            audio_paths.append(written)
        return True

    walk_template_reads(template=parsed_ast, global_names=set(jinja2_env.globals), handle_read=collect_audio_path)
    return audio_paths


def _read_chain(*, node: nodes.Node) -> tuple[str, list[str], str] | None:
    """The name, the segments and the written form of a chain of attributes and constant subscripts.

    A string subscript names a field, as an attribute does; an integer subscript names an item of a list, the
    `[]` segment. Any other shape, a computed subscript, a call or a filter, gives None.
    """
    segments: list[str] = []
    written_parts: list[str] = []
    current = node
    while isinstance(current, (nodes.Getattr, nodes.Getitem)):
        if isinstance(current, nodes.Getattr):
            segments.append(current.attr)
            written_parts.append(f".{current.attr}")
        elif isinstance(current.arg, nodes.Const) and isinstance(current.arg.value, str):
            segments.append(current.arg.value)
            written_parts.append(f".{current.arg.value}")
        elif isinstance(current.arg, nodes.Const) and isinstance(current.arg.value, int):
            segments.append(LIST_ITEM_SEGMENT)
            written_parts.append(f"[{current.arg.value}]")
        else:
            return None
        current = current.node
    if not isinstance(current, nodes.Name):
        return None
    segments.reverse()
    written_parts.reverse()
    return current.name, segments, current.name + "".join(written_parts)


def describe_audio_variable_finding(*, variable_path: str) -> str:
    """The finding of a refusal: it names the variable and points to PipeTranscribe."""
    return (
        f"the variable '{variable_path}' reaches an Audio, which no model reads through a template: "
        "transcribe the recording with a PipeTranscribe and read its Transcript instead"
    )


def _resolve_concept(*, concept_spec: str, domain_code: str) -> Concept:
    parsed_spec = parse_concept_with_multiplicity(concept_spec)
    domain_and_code = ConceptFactory.make_domain_and_concept_code_from_concept_ref_or_code(
        domain_code=domain_code,
        concept_ref_or_code=parsed_spec.concept_ref_or_code,
    )
    return get_required_concept(
        concept_ref=ConceptFactory.make_concept_ref_with_domain(
            domain_code=domain_and_code.domain_code,
            concept_code=domain_and_code.concept_code,
        ),
    )


def _path_reaches_audio(*, segments: tuple[str, ...], root_concept: Concept) -> bool:
    # A dynamic concept is compatible with everything, which says nothing about what its value holds: it renders as
    # text, and an author who means a recording declares Audio.
    if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code):
        return False
    concept_library = get_concept_library()
    # Multiplicity does not matter: an item of a list of recordings is refused as the list is, so the item segments
    # drop out, and a list field's annotation is unwrapped to its item's model below.
    field_names = [segment for segment in segments if segment != LIST_ITEM_SEGMENT]
    if not field_names:
        return concept_library.is_compatible(
            tested_concept=root_concept,
            wanted_concept=get_native_concept(NativeConceptCode.AUDIO),
            strict=True,
        )
    if not root_concept.declares_a_structure_class:
        # A concept with no structure class, such as Anything, has no fields to follow: a field read from it is no Audio.
        return False
    annotation: Any = concept_library.get_structure_class(concept=root_concept)
    for field_name in field_names:
        model_class = _model_class_of(annotation=annotation)
        if model_class is None or field_name not in model_class.model_fields:
            return False
        annotation = model_class.model_fields[field_name].annotation
    reached_class = _model_class_of(annotation=annotation)
    return reached_class is not None and issubclass(reached_class, AudioContent)


def _model_class_of(*, annotation: Any) -> type[BaseModel] | None:
    """The model class an annotation holds, through an `X | None`, a list and a `ListContent`; `None` when it holds no model."""
    inner, _ = strip_optional(annotation=annotation)
    if isinstance(inner, type) and issubclass(inner, ListContent):
        return _model_class_of(annotation=inner.model_fields["items"].annotation)
    if isinstance(inner, type) and issubclass(inner, BaseModel):
        return inner
    if isinstance(inner, type) and issubclass(inner, list):
        return None
    item_annotation = list_item_annotation(annotation=inner)
    if isinstance(item_annotation, type) and issubclass(item_annotation, BaseModel):
        return item_annotation
    return None
