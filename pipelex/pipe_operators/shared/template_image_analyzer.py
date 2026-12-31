"""Service for analyzing templates to find image references.

This module provides the TemplateImageAnalyzer class which examines Jinja2 templates
to determine which variables reference images (directly or nested) and how they
should be extracted at runtime.

A dotted reference (`$page.page_view`) is followed through the concept's structure to the field it names, a single
image or a list of them. As for a document, it references an image only where the template prints the field: asking
whether the field is there, counting it, looping over it or making another value of it sends no image.
"""

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.image_field_search import NestedImageSearch, is_list_of_contents_type, structure_class_of, types_reached
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind
from pipelex.pipe_operators.shared.exceptions import WithImagesFilterError
from pipelex.pipe_operators.shared.template_printed_paths import find_printed_dotted_paths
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
        # The dotted paths the template prints, found once a dotted reference needs them.
        printed_paths: set[str] | None = None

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
            # Check if | with_images filter is used: only then are the image fields it reaches counted, and bounded
            has_with_images_filter = Jinja2FilterName.WITH_IMAGES in var_ref.filters
            resolved_type_info = cls._resolve_variable_type(
                var_ref.path,
                root_var=root_var,
                root_concept=concept,
                image_search=image_search,
                is_counting_image_fields=has_with_images_filter,
            )
            if resolved_type_info is None:
                continue

            is_image_content, is_list_of_images, has_nested_images = resolved_type_info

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
                    )
                )
                continue

            if var_ref.path != root_var and (is_image_content or is_list_of_images):
                if printed_paths is None:
                    printed_paths = find_printed_dotted_paths(
                        template_source=template_source, input_names=set(input_specs), template_category=template_category
                    )
                if var_ref.path not in printed_paths:
                    continue

            if is_image_content:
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
        is_counting_image_fields: bool,
    ) -> tuple[bool, bool, bool] | None:
        """Resolve what type a variable path points to.

        Args:
            var_path: Full variable path (e.g., "doc.cover", "pages")
            root_var: Root variable name (e.g., "doc", "pages")
            root_concept: The concept for the root variable
            image_search: The template's search for image fields, which remembers each structure it searched
            is_counting_image_fields: Whether the reference carries `| with_images`: only then are the image fields it reaches
                counted, and bounded; otherwise whether the structure holds an image is answered without counting them

        Returns:
            Tuple of (is_image_content, is_list_of_images, has_nested_images)
            or None if type cannot be resolved

        Raises:
            NestedImagePathLimitError: A `| with_images` reference reaches a structure holding more image fields than this
                runtime analyzes.
        """
        # A dynamic concept gets no static classification: the question here is "is this
        # definitely an image", and Dynamic's universal compatibility answers a different
        # question — `is_compatible` short-circuits to True on it before any structural tier.
        # Its text renders through the template, and a file it holds is refused when the prompt
        # is rendered (`pipelex.kernel.undeclared_prompt_files`): an author who wants image attachment
        # declares Image (or a refining concept).
        if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code):
            return (False, False, False)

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
                return (True, False, False)

            if not root_concept.declares_a_structure_class:
                # A concept with no structure class, such as Anything, has no fields to search
                return (False, False, False)

            # The search answers alone whether the structure holds an image: it opens lists and nested structures, at any depth
            root_class = get_concept_library().get_structure_class(concept=root_concept)
            if is_counting_image_fields:
                has_nested = image_search.image_path_count(content_class=root_class) > 0
            else:
                has_nested = image_search.holds_image(content_class=root_class)

            return (False, False, has_nested)

        # For dotted paths (e.g., "doc.cover"), follow the path's own fields through the structure: the field it reaches is
        # an image or a list of images when its type says so, and holds nested images when it is a structure holding some, or
        # a list of such structures.
        if not var_path.startswith(f"{root_var}."):
            return None
        field_names = var_path[len(root_var) + 1 :].split(".")
        root_class = get_concept_library().get_structure_class(concept=root_concept)
        reached_types = types_reached(content_class=root_class, field_names=field_names)
        if any(isinstance(reached_type, type) and issubclass(reached_type, ImageContent) for reached_type in reached_types):
            return (True, False, False)
        if any(is_list_of_contents_type(field_type=reached_type, content_class=ImageContent) for reached_type in reached_types):
            return (False, True, False)
        reached_classes = [
            reached_class for reached_type in reached_types if (reached_class := structure_class_of(member_type=reached_type)) is not None
        ]
        if is_counting_image_fields:
            # Every class is counted, so each is held to the limit, whether or not one before it holds an image.
            image_field_counts = [image_search.image_path_count(content_class=reached_class) for reached_class in reached_classes]
            has_nested = any(image_field_counts)
        else:
            has_nested = any(image_search.holds_image(content_class=reached_class) for reached_class in reached_classes)
        # A list of structures holding images is itself one image field to the search, which opens lists.
        has_nested = has_nested or any(image_search.is_image_field_type(member_type=reached_type) for reached_type in reached_types)
        return (False, False, True) if has_nested else None
