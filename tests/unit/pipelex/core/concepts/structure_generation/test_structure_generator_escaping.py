"""Unit tests for string escaping in StructureGenerator.

This module tests that field descriptions and default values containing special
characters (quotes, backslashes, newlines, etc.) are properly escaped in the
generated Python code.

Note: E501 (line too long) is disabled for this file because we test exact
string matching against generator output, which produces long lines for long
descriptions.
"""

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.structure_generation.generator import StructureGenerator
from pipelex.core.stuffs.structured_content import StructuredContent
from tests.unit.pipelex.core.concepts.structure_generation.class_shape import assert_same_class


class TestStructureGeneratorEscaping:
    """Test string escaping in structure generation."""

    def test_multiple_fields_with_various_escaping_needs(self):
        """Test a realistic scenario with multiple fields needing different escaping."""
        blueprint = {
            "animal_type": ConceptStructureBlueprint(
                type=ConceptStructureBlueprintFieldType.TEXT,
                description='The species or type of animal (e.g., "fox", "penguin", "octopus")',
                required=True,
            ),
            "owner_name": ConceptStructureBlueprint(
                type=ConceptStructureBlueprintFieldType.TEXT,
                description="The owner's full name",
                required=False,
            ),
            "file_path": ConceptStructureBlueprint(
                type=ConceptStructureBlueprintFieldType.TEXT,
                description=r"Location on disk (e.g., C:\Animals\data.txt)",
                required=False,
                default_value=r"C:\default\path",
            ),
            "notes": ConceptStructureBlueprint(
                type=ConceptStructureBlueprintFieldType.TEXT,
                description='Notes with "quotes" and\nnewlines',
                required=False,
            ),
        }

        generator = StructureGenerator()
        generated_class = generator.generate_from_structure_blueprint(class_name="AnimalRecord", structure_blueprint=blueprint)

        expected_code = '''\
class AnimalRecord(StructuredContent):
    """Generated AnimalRecord class"""

    animal_type: str = Field(..., description='The species or type of animal (e.g., "fox", "penguin", "octopus")')
    owner_name: str | None = Field(default=None, description="The owner\'s full name")
    file_path: str = Field(default="C:\\\\default\\\\path", description="Location on disk (e.g., C:\\\\Animals\\\\data.txt)")
    notes: str | None = Field(default=None, description='Notes with "quotes" and\\nnewlines')
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)
        instance = generated_class(animal_type="dog", owner_name="John Smith", file_path=r"C:\custom\location", notes="Some notes here")  # pyright: ignore[reportCallIssue]
        assert instance.animal_type == "dog"  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
        assert instance.owner_name == "John Smith"  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
        assert instance.file_path == r"C:\custom\location"  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
        assert instance.notes == "Some notes here"  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]

        # Verify instantiation with only required fields
        instance2 = generated_class(animal_type="cat")  # pyright: ignore[reportCallIssue]
        assert instance2.animal_type == "cat"  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
        assert instance2.file_path == r"C:\default\path"  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
