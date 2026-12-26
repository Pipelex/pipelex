"""Tests for extract_concept_code_from_concept_ref_or_code."""

import pytest

from pipelex.core.concepts.exceptions import ConceptStringError
from pipelex.core.concepts.helpers import extract_concept_code_from_concept_ref_or_code


class TestExtractConceptCodeFromConceptRefOrCode:
    """A concept named by its code or by its reference gives its code, and anything else is refused."""

    @pytest.mark.parametrize(
        ("concept_ref_or_code", "expected_code"),
        [
            pytest.param("MyConceptName", "MyConceptName", id="bare_code"),
            pytest.param("domain.MyConceptName", "MyConceptName", id="domain"),
            pytest.param("my_domain.MyConceptName", "MyConceptName", id="domain_with_an_underscore"),
            pytest.param("domain.subdomain.ConceptName", "ConceptName", id="hierarchical_domain"),
        ],
    )
    def test_the_code_is_extracted(self, concept_ref_or_code: str, expected_code: str):
        assert extract_concept_code_from_concept_ref_or_code(concept_ref_or_code) == expected_code

    @pytest.mark.parametrize("concept_ref_or_code", ["invalid_lowercase_code", ""])
    def test_an_invalid_reference_or_code_is_refused(self, concept_ref_or_code: str):
        with pytest.raises(ConceptStringError, match="Invalid concept_ref_or_code"):
            extract_concept_code_from_concept_ref_or_code(concept_ref_or_code)
