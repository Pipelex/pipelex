import pytest

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.structure_generation.generator import StructureGenerator
from tests.unit.pipelex.core.concepts.structure_generation.statement_probe import RUN_STATEMENT, STATEMENTS_RUN


@pytest.mark.usefixtures("clear_statements_run")
class TestStructureGeneratorLongDescriptions:
    @pytest.mark.parametrize(
        "long_description",
        [
            pytest.param(
                "First paragraph of a long field description that runs past the wrapping width on its own line.\n\n"
                "Second paragraph:\n\t- a tabbed item   with a run of spaces\n  - an indented item\n" + "trailing words " * 12 + "  ",
                id="newlines-tabs-and-space-runs",
            ),
            pytest.param("x" * 200 + " " + "y" * 200, id="words-longer-than-a-line"),
            pytest.param(" " * 130 + "leading spaces then words " * 6, id="leading-spaces"),
            pytest.param('A "quoted" word, a \\ backslash and an apostrophe\'s mark. ' * 4, id="quotes-and-backslashes"),
            pytest.param(f'");{RUN_STATEMENT};("' * 3, id="a-statement-between-quotes"),
            # Short descriptions holding what a string literal would have to escape.
            pytest.param('The species or type of animal (e.g., "fox", "penguin", "octopus")', id="double-quotes"),
            pytest.param("This is John's description with a single quote", id="single-quote"),
            pytest.param("""He said "it's working!" with excitement""", id="mixed-quotes"),
            pytest.param(r"Path separator: C:\Users\Documents\file.txt", id="backslashes"),
            pytest.param("Line 1\nLine 2\nLine 3", id="newlines"),
            pytest.param("Column1\tColumn2\tColumn3", id="tabs"),
            pytest.param("Line 1\r\nLine 2\r\nLine 3", id="carriage-returns"),
            pytest.param(
                r"""Complex: "quoted", 'single', backslash\, tab	, newline
and more!""",
                id="quotes-backslash-tab-and-newline-combined",
            ),
            pytest.param('Notes with "quotes" and\nnewlines', id="quotes-and-a-newline"),
            pytest.param("", id="empty"),
            pytest.param(
                "This is a very long description that contains many words and also has "
                'some "quoted sections" that need to be properly escaped. It goes on and on '
                "with more details about the field, including examples like "
                '"example1", "example2", and "example3". The description continues with '
                "even more information to test the robustness of the escaping mechanism.",
                id="long-with-quotes",
            ),
            pytest.param("Unicode characters: café, naïve, 日本語, emoji 🎉", id="unicode"),
        ],
    )
    def test_long_field_description_reads_back_exactly(self, long_description: str):
        """A field description, long or holding what a string literal would escape, reads back exactly.

        It is the field's description and its schema description, character for character.
        """
        blueprint = {
            "notes": ConceptStructureBlueprint(description=long_description, type=ConceptStructureBlueprintFieldType.TEXT, required=True),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="Annotated", structure_blueprint=blueprint)

        assert STATEMENTS_RUN == []
        assert generated_class.model_fields["notes"].description == long_description
        assert generated_class.model_json_schema()["properties"]["notes"]["description"] == long_description
