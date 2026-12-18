from __future__ import annotations

from typing import TYPE_CHECKING

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.exceptions import ConceptStringError
from pipelex.core.concepts.validation import is_concept_ref_or_code_valid
from pipelex.core.qualified_ref import QualifiedRef

if TYPE_CHECKING:
    from pipelex.core.concepts.concept_blueprint import ConceptBlueprint


def get_structure_class_name_from_blueprint(
    blueprint_or_string_description: ConceptBlueprint | str,
    *,
    concept_ref_or_code: str,
) -> str:
    """Get the structure class name from a blueprint.

    The logic is:
    - If blueprint is a string (description only), class name is the concept_code
    - If blueprint.structure is a string, class name is that string (structure class reference)
    - If blueprint.structure is a dict or None, class name is the concept_code

    Args:
        blueprint_or_string_description: The concept blueprint or string description
        concept_ref_or_code: The concept reference (domain.ConceptCode) or concept code (ConceptCode)

    Returns:
        The structure class name to use

    Raises:
        ConceptStringError: If concept_ref_or_code is not a valid concept reference or code
    """
    if not is_concept_ref_or_code_valid(concept_ref_or_code):
        msg = f"Invalid concept_ref_or_code: '{concept_ref_or_code}'"
        raise ConceptStringError(msg)

    # Extract concept_code from concept_ref_or_code
    ref = QualifiedRef.parse_stripping_cross_package(concept_ref_or_code)
    concept_code = ref.local_code

    if isinstance(blueprint_or_string_description, str):
        return concept_code

    if isinstance(blueprint_or_string_description.structure, str):
        return blueprint_or_string_description.structure

    return concept_code


def strip_markers_from_concept_ref_or_code(concept_ref_or_code: str) -> str:
    """Strip multiplicity and presence markers from a concept string or code.

    Handles the full io-ref suffix grammar: an optional multiplicity suffix ("[]" or "[N]")
    followed by an optional presence marker ("?" or "!").

    Args:
        concept_ref_or_code: The concept string or code to strip markers from

    Returns:
        The concept string or code without multiplicity or presence markers
    """
    stripped = concept_ref_or_code.removesuffix("?").removesuffix("!")
    if "[" in stripped:
        return stripped.split("[", maxsplit=1)[0]
    return stripped


def normalize_structure_blueprint(structure_dict: dict[str, str | ConceptStructureBlueprint]) -> dict[str, ConceptStructureBlueprint]:
    """Convert a mixed structure dictionary to a proper ConceptStructureBlueprint dictionary.

    Args:
        structure_dict: Dictionary that may contain strings or ConceptStructureBlueprint objects

    Returns:
        Dictionary with all values as ConceptStructureBlueprint objects
    """
    normalized: dict[str, ConceptStructureBlueprint] = {}

    for field_name, field_value in structure_dict.items():
        if isinstance(field_value, str):
            # Simple string descriptions default to required=True (shorthand syntax implies required)
            normalized[field_name] = ConceptStructureBlueprint(
                description=field_value,
                type=ConceptStructureBlueprintFieldType.TEXT,
                required=True,
            )
        else:
            normalized[field_name] = field_value

    return normalized


def make_qualified_structure_class_name(*, domain_code: str, concept_code: str) -> str:
    """Build a domain-qualified class name for dynamically generated structure classes.

    The name is made of `[A-Za-z0-9_]` only. It is a Python identifier, and it is also what the inference
    providers are sent as the name of a tool or of a schema, where they refuse any other character.

    The domain and the concept code are joined by a double underscore. Each dot of a hierarchical domain becomes
    an underscore followed by the next segment with its first letter capitalized. Two domains never share a name:
    a domain segment starts with a lowercase letter and holds no uppercase one, so a capital in the domain part
    always marks a dot ("a.b" gives "a_B", where "a_b" stays "a_b").

    Args:
        domain_code: The domain code (e.g., "conflict_alpha" or "legal.contracts.shareholder")
        concept_code: The concept code (e.g., "Result")

    Returns:
        Domain-qualified class name (e.g., "conflict_alpha__Result" or "legal_Contracts_Shareholder__Result")
    """
    first_segment, *next_segments = domain_code.split(".")
    qualified_domain = "_".join([first_segment, *(segment[:1].upper() + segment[1:] for segment in next_segments)])
    return f"{qualified_domain}__{concept_code}"


def extract_concept_code_from_concept_ref_or_code(concept_ref_or_code: str) -> str:
    """Extract the concept code from a concept reference or code.

    Args:
        concept_ref_or_code: The concept reference (domain.ConceptCode) or concept code (ConceptCode)

    Returns:
        The concept code

    Raises:
        ConceptStringError: If concept_ref_or_code is not a valid concept reference or code
    """
    if not is_concept_ref_or_code_valid(concept_ref_or_code):
        msg = f"Invalid concept_ref_or_code: '{concept_ref_or_code}' for extracting concept code"
        raise ConceptStringError(msg)

    ref = QualifiedRef.parse_stripping_cross_package(concept_ref_or_code)
    return ref.local_code
