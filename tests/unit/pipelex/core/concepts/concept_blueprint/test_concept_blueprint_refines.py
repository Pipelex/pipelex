"""Tests for ConceptBlueprint refines field validation."""

import pytest
from pydantic import ValidationError

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint


class TestConceptBlueprintRefinesValidation:
    """Test ConceptBlueprint refines field validation."""

    def test_refines_mutually_exclusive_with_structure(self):
        """Test that refines and structure cannot both be set."""
        with pytest.raises(ValidationError, match="cannot have both 'refines' and 'structure'"):
            ConceptBlueprint(
                description="A concept with both refines and structure",
                refines="native.Text",
                structure={
                    "field1": "A field description",
                },
            )

    @pytest.mark.parametrize("refines", ["invalid", "native.text", "Not A Concept", ""])
    def test_refines_that_is_no_concept_reference_is_refused(self, refines: str):
        """Test that refines must be a concept ref or a concept code."""
        with pytest.raises(ValidationError, match="must be a valid concept ref"):
            ConceptBlueprint(description="A concept with invalid refines", refines=refines)
