"""Find the images or documents a template prints from the items of a list, through a loop variable.

`{% for claim in claims %}{{ claim.form }}` prints the form of each claim, so it reads the path `claims[].form`, which the
prompt assembly follows into the value to find the files. As for a field read directly, only what the template prints
counts: a loop reading a text field of a document, or asking whether there is one, reads no file.

A loop over an input that is itself a list of files (`{% for photo in photos %}`) is not found here: the input is referenced
as a whole, and its items print their own tokens.
"""

from typing import NamedTuple

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.image_field_search import is_list_of_contents_type, types_reached
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_concept_library, get_required_concept
from pipelex.pipe_operators.shared.template_printed_paths import find_printed_paths
from pipelex.tools.jinja2.item_paths import LIST_ITEM_SEGMENT, join_path_segments
from pipelex.tools.jinja2.template_category import TemplateCategory

_SEARCH_SOURCES_FIELD = "sources"


class ItemFilePath(NamedTuple):
    path: str
    """The path, `claims[].form`."""
    is_list: bool
    """Whether each value at the path is a list of files, rather than one file."""


def find_item_file_paths(
    *,
    template_source: str,
    input_specs: dict[str, str],
    domain_code: str,
    template_category: TemplateCategory,
    content_class: type[ImageContent | DocumentContent],
) -> list[ItemFilePath]:
    """The paths crossing a list whose values, files of the given kind or lists of them, the template prints.

    Raises:
        Jinja2DetectVariablesError: The template does not parse.
    """
    item_file_paths: list[ItemFilePath] = []
    for segments in find_printed_paths(template_source=template_source, input_names=set(input_specs), template_category=template_category):
        if LIST_ITEM_SEGMENT not in segments:
            continue
        root_name, *segments_in_root = segments
        input_spec = input_specs[root_name]
        multiplicity = parse_concept_with_multiplicity(input_spec).multiplicity
        if multiplicity is not None and multiplicity is not False:
            # The concept is the one of an item. The item itself, when it is a file, is referenced with the whole list.
            if segments_in_root[0] != LIST_ITEM_SEGMENT or len(segments_in_root) == 1:
                continue
            segments_in_root = segments_in_root[1:]
        root_concept = resolve_input_concept(concept_spec=input_spec, domain_code=domain_code)
        if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code) or not root_concept.declares_a_structure_class:
            continue
        root_class = get_concept_library().get_structure_class(concept=root_concept)
        if is_sources_of_a_search(root_class=root_class, segments=segments_in_root):
            continue
        reached_types = types_reached(content_class=root_class, field_names=segments_in_root)
        if any(isinstance(reached_type, type) and issubclass(reached_type, content_class) for reached_type in reached_types):
            item_file_paths.append(ItemFilePath(path=join_path_segments(segments=segments), is_list=False))
        # Not an `elif`: a field typed by a union may hold one file in an item and a list of them in the next.
        if any(is_list_of_contents_type(field_type=reached_type, content_class=content_class) for reached_type in reached_types):
            item_file_paths.append(ItemFilePath(path=join_path_segments(segments=segments), is_list=True))
    return item_file_paths


def resolve_input_concept(*, concept_spec: str, domain_code: str) -> Concept:
    """The concept an input is declared as, its multiplicity and presence markers left aside (`Document[]`, `Page?`)."""
    domain_and_code = ConceptFactory.make_domain_and_concept_code_from_concept_ref_or_code(
        domain_code=domain_code,
        concept_ref_or_code=parse_concept_with_multiplicity(concept_spec).concept_ref_or_code,
    )
    return get_required_concept(
        concept_ref=ConceptFactory.make_concept_ref_with_domain(
            domain_code=domain_and_code.domain_code,
            concept_code=domain_and_code.concept_code,
        ),
    )


def is_sources_of_a_search(*, root_class: type[StuffContent], segments: list[str]) -> bool:
    """Whether the path ends at the `sources` of a `SearchResult`, or at one of them: in the input itself, in a field of it at
    any depth, or in a concept refining it. They cite web pages, which no model reads as files.
    """
    holder_segments = segments[:-1] if segments[-1] == LIST_ITEM_SEGMENT else segments
    if not holder_segments or holder_segments[-1] != _SEARCH_SOURCES_FIELD:
        return False
    holder_names = holder_segments[:-1]
    holder_types = types_reached(content_class=root_class, field_names=holder_names) if holder_names else [root_class]
    return any(isinstance(holder_type, type) and issubclass(holder_type, SearchResultContent) for holder_type in holder_types)
