"""Find the template variables whose path reaches an `Audio`, which no model reads through a template.

No operator that renders a template for a model presents audio to it in this version of the standard (MTHDS
`mthds-format.md`, "No model listens to audio through a template"): a language model reads text, images and documents,
and a recording reaches it only as a transcript. So a template variable whose path reaches an `Audio`, a single value or
a list, is refused when the bundle loads, and the refusal points to PipeTranscribe. What is refused is the path, not the
root input: `$meeting.recording` is refused, while `$meeting.title` is read as text, and so is a field of the recording
itself that holds text, such as `$recording.title`.

The analysis is written to be shared by every such operator, each calling `find_audio_variable_paths` on its templates
and raising its own factory error from the paths it returns. `PipeLLM` calls it today, on its prompt and on the system
prompt it renders, its own or its domain's; the other operators that render a template for a model do not call it yet.
"""

from typing import Any

from pydantic import BaseModel

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.annotation_shapes import list_item_annotation, strip_optional
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.tools.jinja2.jinja2_required_variables import detect_jinja2_variable_references
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path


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
        The dotted variable paths that reach an `Audio`, each once.
    """
    preprocessed = preprocess_template(template_source, declared_inputs=set(input_specs.keys()))
    variable_refs = detect_jinja2_variable_references(
        template_category=template_category,
        template_source=preprocessed,
    )
    audio_paths: list[str] = []
    for variable_ref in variable_refs:
        root_variable = get_root_from_dotted_path(variable_ref.path)
        if root_variable not in input_specs:
            continue
        root_concept = _resolve_concept(concept_spec=input_specs[root_variable], domain_code=domain_code)
        if _path_reaches_audio(variable_path=variable_ref.path, root_variable=root_variable, root_concept=root_concept):
            if variable_ref.path not in audio_paths:
                audio_paths.append(variable_ref.path)
    return audio_paths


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


def _path_reaches_audio(*, variable_path: str, root_variable: str, root_concept: Concept) -> bool:
    # A dynamic concept is compatible with everything, which says nothing about what its value holds: it renders as
    # text, and an author who means a recording declares Audio.
    if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code):
        return False
    concept_library = get_concept_library()
    if variable_path == root_variable:
        # Multiplicity does not matter here: a list of recordings is refused as one recording is.
        return concept_library.is_compatible(
            tested_concept=root_concept,
            wanted_concept=get_native_concept(NativeConceptCode.AUDIO),
            strict=True,
        )
    field_names = variable_path.split(".")[1:]
    annotation: Any = concept_library.get_structure_class(concept=root_concept)
    for field_name in field_names:
        model_class = _model_class_of(annotation=annotation)
        if model_class is None or field_name not in model_class.model_fields:
            return False
        annotation = model_class.model_fields[field_name].annotation
    reached_class = _model_class_of(annotation=annotation)
    return reached_class is not None and issubclass(reached_class, AudioContent)


def _model_class_of(*, annotation: Any) -> type[BaseModel] | None:
    """The model class an annotation holds, through an `X | None` and a list; `None` when it holds no model."""
    inner, _ = strip_optional(annotation=annotation)
    if isinstance(inner, type) and issubclass(inner, BaseModel):
        return inner
    if isinstance(inner, type) and issubclass(inner, list):
        return None
    item_annotation = list_item_annotation(annotation=inner)
    if isinstance(item_annotation, type) and issubclass(item_annotation, BaseModel):
        return item_annotation
    return None
