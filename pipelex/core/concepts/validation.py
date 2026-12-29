from pipelex.core.concepts.exceptions import ConceptCodeError, ConceptStringError
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.qualified_ref_exceptions import QualifiedRefError
from pipelex.tools.misc.string_utils import is_pascal_case


def is_concept_code_valid(concept_code: str) -> bool:
    return is_pascal_case(concept_code)


def validate_concept_code(concept_code: str) -> None:
    if not is_concept_code_valid(concept_code=concept_code):
        msg = f"Concept code '{concept_code}' is not a valid concept code. It should be in PascalCase."
        raise ConceptCodeError(msg)


def is_concept_ref_valid(concept_ref: str) -> bool:
    """Check if a concept reference (domain.ConceptCode) is valid.

    Supports hierarchical domains: "legal.contracts.NonCompeteClause" is valid.
    Supports cross-package refs: "alias->domain.ConceptCode" is valid, with one "->" and an alias that is a plain alias
    or a package address.
    """
    in_package_ref = QualifiedRef.strip_valid_package_prefix(raw=concept_ref)
    if in_package_ref is None:
        return False
    try:
        ref = QualifiedRef.parse_concept_ref(in_package_ref)
    except QualifiedRefError:
        return False
    return ref.is_qualified


def validate_concept_ref(concept_ref: str) -> None:
    if not is_concept_ref_valid(concept_ref=concept_ref):
        msg = (
            f"Concept string '{concept_ref}' is not a valid concept string. It must be in the format 'domain.ConceptCode': "
            " - domain: a valid domain code (snake_case, possibly hierarchical like legal.contracts), "
            " - ConceptCode: a valid concept code (PascalCase)"
        )
        raise ConceptStringError(msg)


def is_concept_ref_or_code_valid(concept_ref_or_code: str) -> bool:
    """Check if a concept reference or bare code is valid.

    Supports hierarchical domains: "legal.contracts.NonCompeteClause" is valid.
    Bare codes must be PascalCase: "NonCompeteClause" is valid.
    Supports cross-package refs: "alias->domain.ConceptCode" is valid, with one "->" and an alias that is a plain alias
    or a package address.
    """
    if not concept_ref_or_code:
        return False
    in_package_ref = QualifiedRef.strip_valid_package_prefix(raw=concept_ref_or_code)
    if in_package_ref is None:
        return False
    if "." in in_package_ref:
        return is_concept_ref_valid(concept_ref=in_package_ref)
    return is_concept_code_valid(concept_code=in_package_ref)


def validate_concept_ref_or_code(concept_ref_or_code: str) -> None:
    if not is_concept_ref_or_code_valid(concept_ref_or_code=concept_ref_or_code):
        msg = f"Concept string or code '{concept_ref_or_code}' is not a valid concept string or code."
        raise ConceptStringError(msg)
