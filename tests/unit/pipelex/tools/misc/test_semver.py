# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
import pytest
from semantic_version import Version  # type: ignore[import-untyped]

from pipelex.tools.misc.exceptions import SemVerError
from pipelex.tools.misc.semver import (
    parse_constraint,
    parse_version,
    version_satisfies,
)


class TestSemver:
    """Tests for the semver constraint evaluation engine."""

    @pytest.mark.parametrize(
        "version_str",
        [
            "1.0.0",
            "0.1.0",
            "1.2.3-alpha",
            "1.2.3-alpha.1",
            "1.2.3+build",
            "1.2.3-beta.1+build.123",
        ],
    )
    def test_parse_version_valid(self, version_str: str) -> None:
        """Valid semver strings parse without error."""
        result = parse_version(version_str)
        assert isinstance(result, Version)

    @pytest.mark.parametrize(
        "version_str",
        [
            "abc",
            "",
            "1.0.0.0",
            "release-20240101",
            "latest",
        ],
    )
    def test_parse_version_invalid(self, version_str: str) -> None:
        """Invalid semver strings raise SemVerError."""
        with pytest.raises(SemVerError):
            parse_version(version_str)

    def test_parse_version_strips_v_prefix(self) -> None:
        """A leading 'v' prefix is stripped before parsing."""
        result = parse_version("v1.2.3")
        assert result == Version("1.2.3")

    @pytest.mark.parametrize(
        ("lower", "higher"),
        [
            ("1.0.0", "2.0.0"),
            ("1.0.0", "1.1.0"),
            ("1.0.0", "1.0.1"),
            ("1.0.0-alpha", "1.0.0"),
            ("1.0.0-alpha", "1.0.0-beta"),
        ],
    )
    def test_version_comparison_ordering(self, lower: str, higher: str) -> None:
        """Versions compare in the correct semver order."""
        assert parse_version(lower) < parse_version(higher)

    @pytest.mark.parametrize(
        ("constraint_str", "version_str", "expected"),
        [
            # Caret constraints allow compatible updates within the same major (or minor for 0.x)
            ("^1.2.3", "1.2.3", True),
            ("^1.2.3", "1.9.9", True),
            ("^1.2.3", "2.0.0", False),
            ("^1.2.3", "1.2.2", False),
            ("^0.2.3", "0.2.3", True),
            ("^0.2.3", "0.2.9", True),
            ("^0.2.3", "0.3.0", False),
            ("^0.2.3", "0.2.2", False),
            # Tilde constraints allow patch-level updates only
            ("~1.2.3", "1.2.3", True),
            ("~1.2.3", "1.2.9", True),
            ("~1.2.3", "1.3.0", False),
            ("~1.2.3", "1.2.2", False),
            # Comparison operators
            (">=1.0.0", "1.0.0", True),
            (">=1.0.0", "0.9.9", False),
            (">1.0.0", "1.0.1", True),
            (">1.0.0", "1.0.0", False),
            ("<=2.0.0", "2.0.0", True),
            ("<=2.0.0", "2.0.1", False),
            ("<2.0.0", "1.9.9", True),
            ("<2.0.0", "2.0.0", False),
            ("==1.0.0", "1.0.0", True),
            ("==1.0.0", "1.0.1", False),
            ("!=1.0.0", "1.0.1", True),
            ("!=1.0.0", "1.0.0", False),
            # Wildcard constraints match any version (or within a major range)
            ("*", "1.0.0", True),
            ("*", "99.99.99", True),
            ("==1.*", "1.0.0", True),
            ("==1.*", "1.9.9", True),
            ("==1.*", "2.0.0", False),
            # Compound constraints (AND of multiple sub-constraints)
            (">=1.0.0,<2.0.0", "1.5.0", True),
            (">=1.0.0,<2.0.0", "0.9.0", False),
            (">=1.0.0,<2.0.0", "2.0.0", False),
            # A bare version string (no operator) means exact match
            ("1.0.0", "1.0.0", True),
            ("1.0.0", "1.0.1", False),
        ],
    )
    def test_version_satisfies(self, constraint_str: str, version_str: str, expected: bool) -> None:
        """Each family of constraint accepts the versions it should and no other."""
        constraint = parse_constraint(constraint_str)
        version = parse_version(version_str)
        assert version_satisfies(version, constraint=constraint) is expected
