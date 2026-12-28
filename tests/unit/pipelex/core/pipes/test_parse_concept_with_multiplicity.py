import pytest

from pipelex.core.pipes.variable_multiplicity import AuthoredPresence, parse_concept_with_multiplicity

PLAIN = AuthoredPresence.PLAIN
OPTIONAL = AuthoredPresence.OPTIONAL
FORCE = AuthoredPresence.FORCE

VALID_SPEC_CASES: list[tuple[str, str, int | bool | None, AuthoredPresence]] = [
    ("Text", "Text", None, PLAIN),
    ("Text[]", "Text", True, PLAIN),
    ("Text[5]", "Text", 5, PLAIN),
    ("domain.Concept", "domain.Concept", None, PLAIN),
    ("native.Text[]", "native.Text", True, PLAIN),
    ("custom.Item[3]", "custom.Item", 3, PLAIN),
    # Concepts starting with an underscore are valid
    ("_PrivateConcept", "_PrivateConcept", None, PLAIN),
    ("_internal.Data[]", "_internal.Data", True, PLAIN),
    # Hierarchical domains (several dot segments)
    ("legal.contracts.NonCompeteClause", "legal.contracts.NonCompeteClause", None, PLAIN),
    ("legal.contracts.NonCompeteClause[]", "legal.contracts.NonCompeteClause", True, PLAIN),
    ("legal.contracts.NonCompeteClause[5]", "legal.contracts.NonCompeteClause", 5, PLAIN),
    ("a.b.c.d.Entity[]", "a.b.c.d.Entity", True, PLAIN),
    # Presence markers
    ("Text?", "Text", None, OPTIONAL),
    ("Text!", "Text", None, FORCE),
    ("domain.Concept?", "domain.Concept", None, OPTIONAL),
    ("domain.Concept!", "domain.Concept", None, FORCE),
    ("legal.contracts.PenaltyClause?", "legal.contracts.PenaltyClause", None, OPTIONAL),
    ("_PrivateConcept?", "_PrivateConcept", None, OPTIONAL),
    # The parser accepts marker + multiplicity combinations (multiplicity then presence,
    # e.g. "X[]?"); the D1 mutual-exclusion rule is enforced at the blueprint/spec layer
    # where the context (input vs output) is known.
    ("Text[]?", "Text", True, OPTIONAL),
    ("Text[3]?", "Text", 3, OPTIONAL),
    ("Text[]!", "Text", True, FORCE),
]


class TestParseConceptWithMultiplicity:
    """Test parsing of concept specifications with bracket notation."""

    def test_fixed_count_of_one_is_the_single_form(self):
        """`Concept[1]` declares the same slot as `Concept`, so the parser never yields the value 1.

        The count is authored syntax, not a distinct multiplicity: collapsing it here is what makes
        `1` unrepresentable downstream, so no consumer can frame a `[1]` slot as a one-item list.
        """
        result = parse_concept_with_multiplicity("Text[1]")
        assert result.concept_ref_or_code == "Text"
        assert result.multiplicity is None

        assert parse_concept_with_multiplicity("domain.Concept[1]").multiplicity is None

    def test_fixed_count_of_one_keeps_its_presence_marker(self):
        """The count collapses; the marker beside it does not."""
        result = parse_concept_with_multiplicity("Text[1]?")
        assert result.multiplicity is None
        assert result.presence == AuthoredPresence.OPTIONAL

    def test_invalid_zero_multiplicity(self):
        """Test that zero multiplicity is rejected since a pipe must produce at least one output."""
        with pytest.raises(ValueError, match="multiplicity must be at least 1"):
            parse_concept_with_multiplicity("Text[0]")

        with pytest.raises(ValueError, match="multiplicity must be at least 1"):
            parse_concept_with_multiplicity("domain.Concept[0]")

    @pytest.mark.parametrize(
        ("spec", "expected_concept", "expected_multiplicity", "expected_presence"),
        VALID_SPEC_CASES,
        ids=[case[0] for case in VALID_SPEC_CASES],
    )
    def test_valid_spec_parsing(
        self,
        spec: str,
        expected_concept: str,
        expected_multiplicity: int | bool | None,
        expected_presence: AuthoredPresence,
    ):
        """Concept, multiplicity and presence marker parse together; `[]` is `True`, never `1`."""
        result = parse_concept_with_multiplicity(spec)
        assert result.concept_ref_or_code == expected_concept
        assert result.multiplicity == expected_multiplicity
        assert type(result.multiplicity) is type(expected_multiplicity)
        assert result.presence == expected_presence

    @pytest.mark.parametrize(
        "spec",
        [
            pytest.param("123Invalid[]", id="starts-with-a-digit"),
            pytest.param("foo-bar[2]", id="hyphen"),
            pytest.param("!@#$%", id="special-chars"),
            pytest.param("", id="empty"),
            pytest.param("[]", id="only-brackets"),
            pytest.param("Text[-1]", id="negative-count"),
            pytest.param("domain.Concept[-5]", id="qualified-negative-count"),
            "Text???",
            "Text??!",
            "??Text",
            "Text??[]",
            "Text?!",
            "Text!?",
            "Text!!",
            # `Text?[]` is the one form with a marker before the brackets, the items of its list being the absent ones
            "Text?[3]",
            "Text??[3]",
            "Text![]",
            "Text![3]",
            "?Text",
            "!Text",
            "?",
            "!",
        ],
    )
    def test_invalid_spec_syntax(self, spec: str):
        """Malformed concept names, negative counts, doubled markers, marker-before-brackets and bare markers are syntax errors."""
        with pytest.raises(ValueError, match="Invalid concept specification syntax"):
            parse_concept_with_multiplicity(spec)
