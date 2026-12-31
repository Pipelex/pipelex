import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle

_STRUCTURED_CUSTOMER = """
[concept.Customer]
description = "A customer"

[concept.Customer.structure]
full_name = { type = "text", description = "The full name", required = true }
labels    = { type = "dict", key_type = "text", value_type = "text", description = "Free labels", required = true }
"""

_DESCRIBED_ONLY_CUSTOMER = """
[concept.Customer]
description = "A customer"
"""

_CUSTOMER_REFINING_TEXT = """
[concept.Customer]
description = "A customer"
refines     = "Text"
"""


def _bundle(*, customer_concept: str, input_concept: str, from_path: str) -> str:
    return f"""
domain      = "customer_cards"
description = "Building a card from a customer"
main_pipe   = "build_card"
{customer_concept}
[concept.Card]
description = "A card"

[concept.Card.structure]
title = {{ type = "text", description = "The title", required = true }}

[pipe.build_card]
type        = "PipeCompose"
description = "Build the card"
inputs      = {{ customer = "{input_concept}" }}
output      = "Card"

[pipe.build_card.construct]
title = {{ from = "{from_path}" }}
"""


@pytest.mark.asyncio(loop_scope="class")
class TestPipeComposeUnresolvablePath:
    @pytest.mark.parametrize("is_mock_inputs", [False, True])
    @pytest.mark.parametrize(
        ("customer_concept", "input_concept", "from_path", "segment", "available_fields"),
        [
            pytest.param(_STRUCTURED_CUSTOMER, "Customer", "customer.name", "name", ["full_name", "labels"], id="misspelled_field"),
            pytest.param(_STRUCTURED_CUSTOMER, "Customer", "customer.labels.city", "city", [], id="key_of_a_dict_field"),
            pytest.param(_DESCRIBED_ONLY_CUSTOMER, "Customer", "customer.name", "name", [], id="described_only_concept"),
            pytest.param(_CUSTOMER_REFINING_TEXT, "Customer", "customer.name", "name", [], id="concept_refining_text"),
            pytest.param("", "Anything", "customer.name", "name", [], id="anything"),
            pytest.param("", "Dynamic", "customer.name", "name", [], id="dynamic"),
            pytest.param("", "JSON", "customer.json_obj.city", "city", [], id="key_of_a_json"),
            pytest.param("", "JSON", "customer.city", "city", [], id="field_of_a_json"),
        ],
    )
    async def test_validation_refuses_the_path_and_names_it(
        self,
        mocker: MockerFixture,
        customer_concept: str,
        input_concept: str,
        from_path: str,
        segment: str,
        available_fields: list[str],
        is_mock_inputs: bool,
    ):
        """A path the declared concepts do not vouch for is refused, whatever the configuration says of mock inputs."""
        mocker.patch.object(get_config().interpreter.pipeline_execution, "is_mock_inputs", is_mock_inputs)

        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_contents=[_bundle(customer_concept=customer_concept, input_concept=input_concept, from_path=from_path)])

        (problem_item,) = raised.value.to_problem(view=ProblemView.CALLER).errors or []
        assert problem_item.code == CoreCode.METHOD_FIELD_PATH_UNRESOLVED
        assert problem_item.params is not None
        params = problem_item.params.model_dump(exclude_none=True)
        assert params == {"pipe": "build_card", "path": from_path, "segment": segment, "available_fields": available_fields}
        assert f"In pipe 'build_card', the path '{from_path}' cannot follow '{segment}'" in (problem_item.detail or "")
