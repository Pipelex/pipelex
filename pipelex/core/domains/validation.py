from typing import Any

from pipelex.core.domains.exceptions import DomainCodeError
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.tools.misc.string_utils import is_snake_case


def is_domain_code_valid(code: Any) -> bool:
    """Check if a domain code is valid.

    Accepts single-segment (e.g. "legal") and hierarchical dotted paths
    (e.g. "legal.contracts", "legal.contracts.shareholder").
    Each segment must be snake_case.
    Supports cross-package domain codes (e.g. "alias->scoring"), with one "->" and an alias that is a plain alias or a
    package address.
    """
    if not isinstance(code, str):
        return False
    in_package_code = QualifiedRef.strip_valid_package_prefix(raw=code)
    if in_package_code is None:
        return False
    return all(is_snake_case(segment) for segment in in_package_code.split("."))


def validate_domain_code(code: str) -> None:
    if not is_domain_code_valid(code=code):
        msg = f"Domain code '{code}' is not a valid domain code. It should be in snake_case (segments separated by dots for hierarchical domains)."
        raise DomainCodeError(msg)


def validate_declared_domain_code(*, code: str) -> None:
    """Validate the domain a bundle declares as its own, which is never another package's: it carries no `alias->` prefix."""
    if isinstance(code, str) and QualifiedRef.has_cross_package_prefix(code):  # pyright: ignore[reportUnnecessaryIsInstance]
        msg = f"Domain code '{code}' is not a valid domain code to declare: a bundle declares a domain of its own package, with no '->' prefix."
        raise DomainCodeError(msg)
    validate_domain_code(code=code)
