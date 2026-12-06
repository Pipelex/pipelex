"""Service for analyzing templates to find image references.

This module provides the TemplateImageAnalyzer class which examines Jinja2 templates
to determine which variables reference images (directly or nested) and how they
should be extracted at runtime.
"""

from typing import Any

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.image_field_search import NestedImageSearch, field_member_types, structure_class_of
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind
from pipelex.pipe_operators.shared.exceptions import WithImagesFilterError
from pipelex.tools.jinja2.jinja2_models import Jinja2FilterName
from pipelex.tools.jinja2.jinja2_required_variables import detect_jinja2_variable_references
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path


class TemplateImageAnalyzer:
    """Analyzes templates to find image references and validate their usage.

    This class:
    1. Parses templates to find variable references with their filters
    2. Resolves each variable's type from declared inputs
    3. Determines which variables reference images (directly or via | with_images)
    4. Validates that | with_images is only used on types with nested images
    5. Returns a list of ImageReference objects describing how to extract images
    """

    @classmethod
    def analyze_template_for_images(
        cls,
        template_source: str,
        *,
        input_specs: dict[str, str],
        domain_code: str,
        template_category: TemplateCategory = TemplateCategory.LLM_PROMPT,
    ) -> list[ImageReference]:
        """Analyze a template to find image references.

        Args:
            template_source: The Jinja2 template source
            input_specs: Mapping of variable names to concept codes (e.g., {"page": "Page"})
            domain_code: The domain code for resolving concepts
            template_category: The template category (defaults to LLM_PROMPT for backwards compatibility)

        Returns:
            List of ImageReference objects describing how to extract images

        Raises:
            WithImagesFilterError: If | with_images is used on a type without nested images
        """
        # Preprocess template (convert @variable, $variable syntax)
        preprocessed = preprocess_template(template_source, declared_inputs=set(input_specs.keys()))

        # Parse template to get variable references with filters
        variable_refs = detect_jinja2_variable_references(
            template_category=template_category,
            template_source=preprocessed,
        )

        image_references: list[ImageReference] = []
        # One search for the whole template, so a structure that several references reach is searched once.
        image_search = NestedImageSearch()

        for var_ref in variable_refs:
            # Get the root variable name (for dotted paths like "doc.cover")
            root_var = get_root_from_dotted_path(var_ref.path)

            # Skip if the root variable is not in declared inputs
            if root_var not in input_specs:
                continue

            # Parse the input spec to get multiplicity info (e.g., "Image[]" -> concept="Image", multiplicity=True)
            input_spec = input_specs[root_var]
            parsed_input = parse_concept_with_multiplicity(input_spec)
            has_multiplicity = parsed_input.multiplicity is not None and parsed_input.multiplicity is not False

            # Resolve the concept for this variable
            concept = cls._resolve_concept(input_spec, domain_code=domain_code)

            # Determine what type the variable path resolves to
            # For nested paths like "doc.cover", we need to traverse the structure
            # Check if | with_images filter is used: only then are the image fields it reaches listed, and their count bounded
            has_with_images_filter = Jinja2FilterName.WITH_IMAGES in var_ref.filters
            resolved_type_info = cls._resolve_variable_type(
                var_ref.path,
                root_var=root_var,
                root_concept=concept,
                image_search=image_search,
                is_listing_nested_paths=has_with_images_filter,
            )
            if resolved_type_info is None:
                continue

            is_image_content, is_list_of_images, has_nested_images, nested_paths = resolved_type_info

            # If the input has multiplicity brackets (e.g., Image[]), treat single images as lists
            if has_multiplicity and is_image_content:
                is_image_content = False
                is_list_of_images = True

            if has_with_images_filter:
                # Validate: | with_images should only be used on types with nested images
                if not has_nested_images:
                    msg = (
                        f"Filter '| with_images' used on variable '{var_ref.path}' "
                        f"but the type has no nested images. Remove the filter or use a type with nested images."
                    )
                    raise WithImagesFilterError(msg)

                image_references.append(
                    ImageReference(
                        variable_path=var_ref.path,
                        kind=ImageReferenceKind.NESTED,
                        nested_image_paths=nested_paths,
                    )
                )
            elif is_image_content:
                # Direct ImageContent reference
                image_references.append(
                    ImageReference(
                        variable_path=var_ref.path,
                        kind=ImageReferenceKind.DIRECT,
                    )
                )
            elif is_list_of_images:
                # Direct list[ImageContent] reference
                image_references.append(
                    ImageReference(
                        variable_path=var_ref.path,
                        kind=ImageReferenceKind.DIRECT_LIST,
                    )
                )
            # If the variable has nested images but no | with_images filter,
            # we don't include them (text-only rendering)

        return image_references

    @classmethod
    def _resolve_concept(cls, concept_ref_or_code: str, *, domain_code: str) -> Concept:
        """Resolve a concept reference to a Concept object.

        Handles multiplicity brackets like Image[] or Text[3] by stripping them.
        """
        # Strip multiplicity brackets (e.g., "Image[]" -> "Image")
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
        image_search: NestedImageSearch,
        is_listing_nested_paths: bool,
    ) -> tuple[bool, bool, bool, list[str] | None] | None:
        """Resolve what type a variable path points to.

        Args:
            var_path: Full variable path (e.g., "doc.cover", "pages")
            root_var: Root variable name (e.g., "doc", "pages")
            root_concept: The concept for the root variable
            image_search: The template's search for image fields, which remembers each structure it searched
            is_listing_nested_paths: Whether the reference carries `| with_images`, the one reader of the nested paths: only
                then are they listed, and bounded; otherwise whether the structure holds an image is answered without them

        Returns:
            Tuple of (is_image_content, is_list_of_images, has_nested_images, nested_paths)
            or None if type cannot be resolved

        Raises:
            NestedImagePathLimitError: A `| with_images` reference reaches a structure holding more image fields than this
                runtime analyzes.
        """
        # A dynamic concept gets no static classification: the question here is "is this
        # definitely an image", and Dynamic's universal compatibility answers a different
        # question — `is_compatible` short-circuits to True on it before any structural tier.
        # It renders as text through the template; an author who wants image attachment
        # declares Image (or a refining concept).
        if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code):
            return (False, False, False, None)

        native_image_concept = get_native_concept(NativeConceptCode.IMAGE)

        # For simple variable references (no dots after root)
        if var_path == root_var:
            # Check if it's directly an ImageContent
            is_image = get_concept_library().is_compatible(
                tested_concept=root_concept,
                wanted_concept=native_image_concept,
                strict=True,
            )
            if is_image:
                return (True, False, False, None)

            # Check if it has nested images (loose compatibility)
            has_nested = get_concept_library().is_compatible(
                tested_concept=root_concept,
                wanted_concept=native_image_concept,
                strict=False,
            )
            nested_paths: list[str] | None = None
            if has_nested:
                root_class = get_concept_library().get_structure_class(concept=root_concept)
                if is_listing_nested_paths:
                    nested_paths = list(image_search.image_paths(content_class=root_class))
                    has_nested = bool(nested_paths)
                else:
                    has_nested = image_search.holds_image(content_class=root_class)

            return (False, False, has_nested, nested_paths)

        # For dotted paths (e.g., "doc.cover"), follow the path's own fields through the structure: the field it reaches is
        # an image when it is an image field itself, and holds nested images when it is a structure holding some.
        if not var_path.startswith(f"{root_var}."):
            return None
        field_names = var_path[len(root_var) + 1 :].split(".")
        root_class = get_concept_library().get_structure_class(concept=root_concept)
        reached_types = _types_reached(content_class=root_class, field_names=field_names)
        if any(image_search.is_image_field_type(member_type=reached_type) for reached_type in reached_types):
            return (True, False, False, None)
        reached_classes = [
            reached_class for reached_type in reached_types if (reached_class := structure_class_of(member_type=reached_type)) is not None
        ]
        if not is_listing_nested_paths:
            if any(image_search.holds_image(content_class=reached_class) for reached_class in reached_classes):
                return (False, False, True, None)
            return None
        sub_paths: list[str] = []
        for reached_class in reached_classes:
            for sub_path in image_search.image_paths(content_class=reached_class):
                if sub_path not in sub_paths:
                    sub_paths.append(sub_path)
        if sub_paths:
            return (False, False, True, sub_paths)
        return None


def _types_reached(*, content_class: type[StuffContent], field_names: list[str]) -> list[Any]:
    """The types the field at the end of `field_names` may hold, following each field through the structures it nests.

    A union field is followed through each of its members, and a path stops at a list or an image, whose image fields a
    template reads as a whole: no path continues past one.
    """
    current_classes: list[type[StuffContent]] = [content_class]
    reached_types: list[Any] = []
    for index_field, field_name in enumerate(field_names):
        is_last_field = index_field == len(field_names) - 1
        next_classes: list[type[StuffContent]] = []
        for current_class in current_classes:
            field_info = current_class.model_fields.get(field_name)
            if field_info is None:
                continue
            for member_type in field_member_types(field_type=field_info.annotation):
                if is_last_field:
                    reached_types.append(member_type)
                    continue
                nested_class = structure_class_of(member_type=member_type)
                if nested_class is not None:
                    next_classes.append(nested_class)
        current_classes = next_classes
    return reached_types
