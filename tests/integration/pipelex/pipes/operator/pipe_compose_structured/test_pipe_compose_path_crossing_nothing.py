import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.system.pipe_run_mode import PipeRunMode


def _bundle(*, from_path: str) -> str:
    return f"""
domain      = "parcel_paths"
description = "Reading the town of an order's address"
main_pipe   = "write_label"

[concept.Address]
description = "An address"

[concept.Address.structure]
town = {{ type = "text", description = "The town", required = true }}

[concept.Order]
description = "An order"

[concept.Order.structure]
item    = {{ type = "text", description = "The item ordered", required = true }}
address = {{ type = "concept", concept_ref = "parcel_paths.Address", description = "The address, when it is known" }}

[concept.Label]
description = "A label"

[concept.Label.structure]
item = {{ type = "text", description = "The item ordered", required = true }}
town = {{ type = "text", description = "The town, when it is known" }}

[pipe.write_label]
type        = "PipeCompose"
description = "Write the label"
inputs      = {{ order = "Order" }}
output      = "Label"

[pipe.write_label.construct]
item = {{ from = "order.item" }}
town = {{ from = "{from_path}" }}
"""


@pytest.mark.asyncio(loop_scope="class")
class TestPipeComposePathCrossingNothing:
    async def test_a_run_whose_order_has_no_address_leaves_the_town_empty(self):
        response = await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(
            mthds_contents=[_bundle(from_path="order.address.town")], inputs={"order": {"item": "Enamel mug"}}
        )

        assert response.pipe_output.main_stuff.content.model_dump() == {"item": "Enamel mug", "town": None}

    @pytest.mark.parametrize("from_path", ["order.adress.town", "order.address.twon"])
    async def test_validation_refuses_a_misspelled_segment(self, from_path: str):
        """Validation's dry run fills every optional field, so a misspelled segment is met after an optional one too."""
        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_contents=[_bundle(from_path=from_path)])

        (problem_item,) = raised.value.to_problem(view=ProblemView.CALLER).errors or []
        assert problem_item.code == CoreCode.METHOD_FIELD_PATH_UNRESOLVED
