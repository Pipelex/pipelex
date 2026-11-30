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
