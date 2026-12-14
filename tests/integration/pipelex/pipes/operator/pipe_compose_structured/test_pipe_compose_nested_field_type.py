import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle


def _bundle(*, parts_field: str, parts_source: str, complaint_concept: str = "Text") -> str:
    return f"""
domain      = "bike_repair_tickets"
description = "Writing the ticket of a bike repair"
main_pipe   = "write_ticket"

[concept.Parts]
description = "The parts to replace"

[concept.Parts.structure]
front = {{ type = "text", description = "The part at the front" }}

[concept.Ticket]
description = "The ticket of a repair"

[concept.Ticket.structure]
bike  = {{ type = "text", description = "The bike", required = true }}
parts = {{ {parts_field}, description = "The parts to replace" }}

[pipe.write_ticket]
type        = "PipeCompose"
description = "Writes the ticket"
inputs      = {{ bike = "Text", complaint = "{complaint_concept}" }}
output      = "Ticket"

[pipe.write_ticket.construct]
bike  = {{ template = "$bike{{% if complaint %}}, $complaint{{% endif %}}" }}
parts = {parts_source}
"""


_DICT_FIELD = 'type = "dict", key_type = "text", value_type = "text"'
_STRUCTURE_FIELD = 'type = "concept", concept_ref = "bike_repair_tickets.Parts"'


@pytest.mark.asyncio(loop_scope="class")
class TestPipeComposeNestedFieldType:
    @pytest.mark.parametrize(
        ("topic", "parts_field", "shown_type"),
        [
            ("dict", _DICT_FIELD, "dict[str, str]"),
            ("list", 'type = "list", item_type = "text"', "list[str]"),
            ("text", 'type = "text"', "str"),
            ("anything", 'type = "concept", concept_ref = "native.Anything"', "Any"),
        ],
    )
    @pytest.mark.parametrize("parts_source", ['{ front = { from = "complaint" } }', '{ front = "wheel" }'])
    async def test_a_nested_table_under_another_type_gets_an_invalid_verdict(self, topic: str, parts_field: str, shown_type: str, parts_source: str):
        """The verdict an author reads names the field, its type and the way out, whatever the table holds."""
        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_contents=[_bundle(parts_field=parts_field, parts_source=parts_source)])

        (problem_item,) = raised.value.to_problem(view=ProblemView.CALLER).errors or []
        assert problem_item.code == CoreCode.METHOD_SCHEMA_VIOLATION, topic
        assert problem_item.location is not None, topic
        assert problem_item.location.pipe == "write_ticket", topic
        for readable in (problem_item.detail, raised.value.message):
            assert readable is not None, topic
            assert "'pipe.write_ticket.construct.parts'" in readable, topic
            assert f"the field is a `{shown_type}`" in readable, topic
            assert "a concept whose structure" in readable, topic

    async def test_a_nested_table_under_a_dict_is_refused_with_an_optional_input_too(self):
        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(
                mthds_contents=[_bundle(parts_field=_DICT_FIELD, parts_source='{ front = { from = "complaint" } }', complaint_concept="Text?")]
            )

        (problem_item,) = raised.value.to_problem(view=ProblemView.CALLER).errors or []
        assert problem_item.code == CoreCode.METHOD_SCHEMA_VIOLATION

    async def test_the_same_table_under_a_structure_is_valid(self):
        result = await validate_bundle(mthds_contents=[_bundle(parts_field=_STRUCTURE_FIELD, parts_source='{ front = { from = "complaint" } }')])

        assert result.pipes
