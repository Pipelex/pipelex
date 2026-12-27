"""Service for analyzing templates to find document references.

This module provides the TemplateDocumentAnalyzer class which examines Jinja2 templates
to determine which variables reference documents (directly or as lists) and how they
should be extracted at runtime.

A dotted reference (`$claim.form`) is followed through the concept's structure to the field it names, as the
image analyzer follows one. It references a document only where the template prints the field: asking whether
the field is there, comparing it, counting it, looping over it or making another value of it with a filter such
as `map` prints no document, so a prompt listing the titles of a claim's annexes does not send the annexes.

The sources of a `SearchResult` are no reference wherever they are held: they are citations of web pages, typed as
documents to carry their address, title and snippet, and no model reads a web page as a file. A prompt that prints
them prints them as text.
"""

from typing import Any, cast, get_args, get_origin

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_field_search import list_content_item_types, types_reached
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.kernel.prompt_references import DocumentReference, DocumentReferenceKind
from pipelex.pipe_operators.shared.template_audio_analyzer import find_file_variable_paths
from pipelex.tools.jinja2.jinja2_required_variables import detect_jinja2_variable_references
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path

_SEARCH_SOURCES_FIELD = "sources"


class TemplateDocumentAnalyzer:
    """Analyzes templates to find document references and validate their usage.

    This class:
    1. Parses templates to find variable references with their filters
    2. Resolves each variable's type from declared inputs
    3. Determines which variables reference documents (directly or as lists)
    4. Returns a list of DocumentReference objects describing how to extract documents
    """

    @classmethod
    def analyze_template_for_documents(
        cls,
        template_source: str,
        *,
        input_specs: dict[str, str],
        domain_code: str,
        template_category: TemplateCategory = TemplateCategory.LLM_PROMPT,
    ) -> list[DocumentReference]:
        """Analyze a template to find document references.

        Args:
            template_source: The Jinja2 template source
            input_specs: Mapping of variable names to concept codes (e.g., {"doc": "Document"})
            domain_code: The domain code for resolving concepts
            template_category: The template category, a prompt's by default

        Returns:
            List of DocumentReference objects describing how to extract documents
        """
        # Preprocess template (convert @variable, $variable syntax)
        preprocessed = preprocess_template(template_source, declared_inputs=set(input_specs.keys()))

        # Parse template to get variable references with filters
        variable_refs = detect_jinja2_variable_references(
            template_category=template_category,
            template_source=preprocessed,
        )

        document_references: list[DocumentReference] = []
        # The paths the template prints a document through, found once a dotted reference needs them.
        printed_document_paths: list[str] | None = None

        for var_ref in variable_refs:
            # Get the root variable name (for dotted paths like "submission.pdf")
            root_var = get_root_from_dotted_path(var_ref.path)

            # Skip if the root variable is not in declared inputs
            if root_var not in input_specs:
                continue

            # Parse the input spec to get multiplicity info (e.g., "Document[]" -> concept="Document", multiplicity=True)
            input_spec = input_specs[root_var]
            parsed_input = parse_concept_with_multiplicity(input_spec)
            has_multiplicity = parsed_input.multiplicity is not None and parsed_input.multiplicity is not False

            if var_ref.path != root_var:
                if has_multiplicity:
                    # A template reads no field of a list, only of its items
                    continue
                if printed_document_paths is None:
                    printed_document_paths = find_file_variable_paths(
                        template_source=template_source,
                        input_specs=input_specs,
                        domain_code=domain_code,
                        template_category=template_category,
                        native_concept_code=NativeConceptCode.DOCUMENT,
                        content_class=DocumentContent,
                        is_printed_only=True,
                    )
                if var_ref.path not in printed_document_paths:
                    continue

            # Resolve the concept for this variable
            concept = cls._resolve_concept(input_spec, domain_code=domain_code)

            # Determine what type the variable path resolves to
            resolved_type_info = cls._resolve_variable_type(var_ref.path, root_var=root_var, root_concept=concept)
            if resolved_type_info is None:
                continue

            is_document_content, is_list_of_documents = resolved_type_info

            # If the input has multiplicity brackets (e.g., Document[]), treat single documents as lists
            if has_multiplicity and is_document_content:
                is_document_content = False
                is_list_of_documents = True

            if is_document_content:
                # Direct DocumentContent reference
                document_references.append(
                    DocumentReference(
                        variable_path=var_ref.path,
                        kind=DocumentReferenceKind.DIRECT,
                    )
                )
            elif is_list_of_documents:
                # Direct list[DocumentContent] reference
                document_references.append(
                    DocumentReference(
                        variable_path=var_ref.path,
                        kind=DocumentReferenceKind.DIRECT_LIST,
                    )
                )

        return document_references

    @classmethod
    def _resolve_concept(cls, concept_ref_or_code: str, *, domain_code: str) -> Concept:
        """Resolve a concept reference to a Concept object.

        Handles multiplicity brackets like Document[] or Document[3] by stripping them.
        """
        # Strip multiplicity brackets (e.g., "Document[]" -> "Document")
        parsed = parse_concept_with_multiplicity(concept_ref_or_code)
        clean_concept_ref = parsed.concept_ref_or_code

        domain_and_code = ConceptFactory.make_domain_and_concept_code_from_concept_ref_or_code(
            domain_code=domain_code,
            concept_ref_or_code=clean_concept_ref,
        )
        return get_required_concept(
            concept_ref=ConceptFactory.make_concept_ref_with_domain(
                domain_code=domain_and_code.domain_code,
                concept_code=domain_and_code.concept_code,
            ),
        )

    @classmethod
    def _resolve_variable_type(
        cls,
        var_path: str,
        *,
        root_var: str,
        root_concept: Concept,
    ) -> tuple[bool, bool] | None:
        """Resolve what type a variable path points to.

        Args:
            var_path: Full variable path (e.g., "doc", "submission.pdf")
            root_var: Root variable name (e.g., "doc", "submission")
            root_concept: The concept for the root variable

        Returns:
            Tuple of (is_document_content, is_list_of_documents)
            or None if type cannot be resolved
        """
        # A dynamic concept gets no static classification — same rule as the image analyzer:
        # `is_compatible` short-circuits to True on Dynamic, and reading that as "definitely a
        # document" would demand DocumentContent from a slot the runtime fills dynamically.
        if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code):
            return None

        native_document_concept = get_native_concept(NativeConceptCode.DOCUMENT)

        # For simple variable references (no dots after root)
        if var_path == root_var:
            # Check if it's directly a DocumentContent
            is_document = get_concept_library().is_compatible(
                tested_concept=root_concept,
                wanted_concept=native_document_concept,
                strict=True,
            )
            if is_document:
                return (True, False)

            # Document doesn't have nested documents concept, so no nested checking needed
            return None

        # For dotted paths (e.g., "claim.form"), follow the path through the structure to the types its field may hold.
        root_class = get_concept_library().get_structure_class(concept=root_concept)
        field_names = var_path[len(root_var) + 1 :].split(".")
        if _is_sources_of_a_search(root_class=root_class, field_names=field_names):
            return None
        reached_types = types_reached(content_class=root_class, field_names=field_names)
        if any(_is_document_type(field_type=reached_type) for reached_type in reached_types):
            return (True, False)
        if any(_is_document_list_type(field_type=reached_type) for reached_type in reached_types):
            return (False, True)
        return None


def _is_sources_of_a_search(*, root_class: type[StuffContent], field_names: list[str]) -> bool:
    """Whether the path ends at the `sources` of a `SearchResult`, the input itself, a field of it at any depth, or a concept refining it."""
    *holder_names, last_name = field_names
    if last_name != _SEARCH_SOURCES_FIELD:
        return False
    holder_types = types_reached(content_class=root_class, field_names=holder_names) if holder_names else [root_class]
    return any(isinstance(holder_type, type) and issubclass(holder_type, SearchResultContent) for holder_type in holder_types)


def _is_document_type(*, field_type: Any) -> bool:
    return isinstance(field_type, type) and issubclass(field_type, DocumentContent)


def _is_document_list_type(*, field_type: Any) -> bool:
    """Whether a field holding `field_type` holds a list of documents: `list[DocumentContent]` or a `ListContent` of them."""
    if get_origin(field_type) in {list, tuple}:
        item_types = get_args(field_type)
    elif isinstance(field_type, type) and issubclass(field_type, ListContent):
        item_types = list_content_item_types(list_content_type=cast("type[Any]", field_type))
    else:
        return False
    return any(_is_document_type(field_type=item_type) for item_type in item_types)
