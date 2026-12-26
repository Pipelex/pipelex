# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownParameterType=false, reportUnknownArgumentType=false
"""Thin typed wrapper around semantic_version for semver constraint evaluation.

Provides version parsing and constraint matching for the MTHDS package
dependency system.

Note: semantic_version has no type stubs, so Pyright unknown-type checks are
disabled at file level for this wrapper module.
"""

from semantic_version import SimpleSpec, Version  # type: ignore[import-untyped]

from pipelex.tools.misc.exceptions import SemVerError


def parse_version(version_str: str) -> Version:
    """Parse a version string into a semantic_version.Version.

    Strips a leading 'v' prefix if present (common in git tags like v1.2.3).

    Args:
        version_str: The version string to parse (e.g. "1.2.3" or "v1.2.3").

    Returns:
        The parsed Version object.

    Raises:
        SemVerError: If the version string is not valid semver.
    """
    cleaned = version_str.lstrip("v") if version_str.startswith("v") else version_str
    try:
        return Version(cleaned)
    except ValueError as exc:
        msg = f"Invalid semver version: {version_str!r}"
        raise SemVerError(msg) from exc


def parse_constraint(constraint_str: str) -> SimpleSpec:
    """Parse a constraint string into a semantic_version.SimpleSpec.

    The MTHDS grammar ANDs the clauses of a compound constraint with a comma and writes
    that form with a space after it (`>=1.0.0, <2.0.0` — the "Compound" row of the spec's
    version-constraint table, whose syntax column is literally ``constraint ", " constraint``).
    ``SimpleSpec`` splits on the comma but does not strip the clauses, so it rejects the
    documented form on the leading space alone. Normalizing the whitespace around each
    clause is what makes the two spellings the same constraint, as they are in the grammar.

    An empty clause is deliberately left empty rather than dropped, so `>=1.0.0,,<2.0.0`
    stays a parse error instead of being silently repaired.

    Args:
        constraint_str: The constraint string to parse (e.g. "^1.2.3", ">=1.0.0, <2.0.0").

    Returns:
        The parsed SimpleSpec object.

    Raises:
        SemVerError: If the constraint string is not valid.
    """
    normalized = ",".join(clause.strip() for clause in constraint_str.split(","))
    try:
        return SimpleSpec(normalized)
    except ValueError as exc:
        msg = f"Invalid semver constraint: {constraint_str!r}"
        raise SemVerError(msg) from exc


def version_satisfies(version: Version, *, constraint: SimpleSpec) -> bool:
    """Check whether a version satisfies a constraint.

    Args:
        version: The version to check.
        constraint: The constraint to check against.

    Returns:
        True if the version satisfies the constraint.
    """
    result: bool = constraint.match(version)
    return result
