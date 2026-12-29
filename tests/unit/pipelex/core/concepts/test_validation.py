"""Tests for concept validation functions."""

import pytest

from pipelex.core.concepts.validation import (
    is_concept_code_valid,
    is_concept_ref_or_code_valid,
    is_concept_ref_valid,
)
from pipelex.core.domains.validation import is_domain_code_valid


class TestConceptValidation:
    """Test concept validation functions."""

    @pytest.mark.parametrize(
        ("concept_code", "expected"),
        [
            ("Text", True),
            ("MyCustomConcept", True),
            ("A", True),
            ("AB", True),
            ("text", False),
            ("myCustomConcept", False),
            ("my_custom_concept", False),
            ("MY_CUSTOM_CONCEPT", False),
            ("123Concept", False),
            ("Text\n", False),
            ("", False),
        ],
    )
    def test_is_concept_code_valid(self, concept_code: str, expected: bool):
        """Test is_concept_code_valid validates PascalCase concept codes."""
        assert is_concept_code_valid(concept_code=concept_code) == expected

    @pytest.mark.parametrize(
        ("concept_ref", "expected"),
        [
            ("native.Text", True),
            ("myapp.BaseEntity", True),
            ("crm.Customer", True),
            ("my_app.Entity", True),
            ("domain.A", True),
            # Hierarchical domains
            ("legal.contracts.NonCompeteClause", True),
            ("legal.contracts.shareholder.Agreement", True),
            ("a.b.c.D", True),
            # Invalid
            ("native.text", False),
            ("NATIVE.Text", False),
            ("my-app.Entity", False),
            ("domain.lowercase", False),
            (".Text", False),
            ("domain.", False),
            # Cross-package refs: one prefix, whose alias is a plain alias or an address
            ("scoring_lib->scoring.WeightedScore", True),
            ("github.com/acme/scoring-lib/scoring->scoring.WeightedScore", True),
            ("github.com/acme/scoring-lib/scoring@v1.2.0->scoring.WeightedScore", True),
            ("https://github.com/acme/scoring-lib/scoring->legal.contracts.Clause", True),
            ("https://github.com/acme/scoring-lib/tree/feature+scores/scoring->scoring.WeightedScore", True),
            ("https://github.com/acme/scoring-lib/tree/release(2026)/scoring->scoring.WeightedScore", True),
            ("https://github.com/acme/scoring-lib/tree/my branch/scoring->scoring.WeightedScore", False),
            ("lib->other->scoring.WeightedScore", False),
            ("->scoring.WeightedScore", False),
            ("lib->", False),
            ("my lib->scoring.WeightedScore", False),
            ("'lib'->scoring.WeightedScore", False),
            ('"lib"->scoring.WeightedScore', False),
            ("lib\n->scoring.WeightedScore", False),
            ("lib->scoring.WeightedScore\n", False),
            ("lib(1)->scoring.WeightedScore", False),
        ],
    )
    def test_is_concept_ref_valid(self, concept_ref: str, expected: bool):
        """Test is_concept_ref_valid validates domain.ConceptCode format."""
        assert is_concept_ref_valid(concept_ref=concept_ref) == expected

    @pytest.mark.parametrize(
        ("concept_ref_or_code", "expected"),
        [
            # Valid concept codes (PascalCase)
            ("Text", True),
            ("MyCustomConcept", True),
            ("Image", True),
            # Valid concept refs (domain.ConceptCode)
            ("native.Text", True),
            ("myapp.BaseEntity", True),
            ("crm.Customer", True),
            ("my_app.Entity", True),
            # Valid - hierarchical domain refs (now supported)
            ("org.dept.team.Entity", True),
            ("a.b.c.D", True),
            ("legal.contracts.NonCompeteClause", True),
            # Invalid - lowercase bare code
            ("somecustomconcept", False),
            ("text", False),
            # Invalid - hyphenated domain
            ("my-app.Entity", False),
            # Invalid - empty string
            ("", False),
            # A bare code searched in one package
            ("scoring_lib->WeightedScore", True),
            ("lib->other->WeightedScore", False),
            # Cross-package refs: one prefix, whose alias is a plain alias or an address
            ("scoring_lib->scoring.WeightedScore", True),
            ("github.com/acme/scoring-lib/scoring->scoring.WeightedScore", True),
            ("github.com/acme/scoring-lib/scoring@v1.2.0->scoring.WeightedScore", True),
            ("https://github.com/acme/scoring-lib/scoring->legal.contracts.Clause", True),
            ("lib->other->scoring.WeightedScore", False),
            ("->scoring.WeightedScore", False),
            ("lib->", False),
            ("my lib->scoring.WeightedScore", False),
            ("'lib'->scoring.WeightedScore", False),
            ('"lib"->scoring.WeightedScore', False),
            ("lib\n->scoring.WeightedScore", False),
            ("lib->scoring.WeightedScore\n", False),
            ("lib(1)->scoring.WeightedScore", False),
        ],
    )
    def test_is_concept_ref_or_code_valid(self, concept_ref_or_code: str, expected: bool):
        """Test is_concept_ref_or_code_valid validates both formats."""
        assert is_concept_ref_or_code_valid(concept_ref_or_code=concept_ref_or_code) == expected

    def test_a_reference_of_many_prefixes_is_answered_at_once(self):
        """The answer does not depend on how many prefixes follow the first, however many there are."""
        many_prefixes = "lib->" * 5000
        assert not is_concept_ref_valid(concept_ref=f"{many_prefixes}scoring.WeightedScore")
        assert not is_concept_ref_or_code_valid(concept_ref_or_code=f"{many_prefixes}WeightedScore")
        assert not is_domain_code_valid(code=f"{many_prefixes}scoring")
