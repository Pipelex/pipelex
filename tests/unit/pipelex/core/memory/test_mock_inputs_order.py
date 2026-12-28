from itertools import pairwise

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.input_stuff_specs import TypedNamedStuffSpec
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.structured_content import StructuredContent

_BUILDS = 100


class _Bounds(StructuredContent):
    first: int
    last: int


def _number_spec(*, name: str, multiplicity: VariableMultiplicity | None = None) -> TypedNamedStuffSpec:
    return TypedNamedStuffSpec(
        variable_name=name,
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.NUMBER),
        structure_class=NumberContent,
        multiplicity=multiplicity,
    )


class TestMockInputsOrder:
    def test_number_inputs_increase_in_the_order_they_are_declared(self) -> None:
        """Several `Number` inputs never receive the same value, and each is greater than the inputs before it."""
        names = ["zone", "limit", "count", "after"]
        for _ in range(_BUILDS):
            memory = WorkingMemoryFactory.make_mock_inputs([_number_spec(name=name) for name in names])
            numbers = [memory.get_stuff(name).as_number.number for name in names]
            assert all(before < after for before, after in pairwise(numbers)), numbers

    @pytest.mark.parametrize("multiplicity", [pytest.param(True, id="variable-list"), pytest.param(4, id="fixed-list")])
    def test_the_numbers_of_lists_and_structures_are_shared_with_no_other_input(self, multiplicity: VariableMultiplicity) -> None:
        for _ in range(_BUILDS):
            memory = WorkingMemoryFactory.make_mock_inputs(
                [
                    _number_spec(name="counts", multiplicity=multiplicity),
                    TypedNamedStuffSpec(
                        variable_name="bounds",
                        concept=ConceptFactory.make(
                            concept_code="Bounds", domain_code="mock_order", description="Bounds", structure_class_name="Bounds"
                        ),
                        structure_class=_Bounds,
                    ),
                    _number_spec(name="limit"),
                ]
            )
            counts = memory.get_stuff("counts").as_list_of_fixed_content_type(item_type=NumberContent)
            bounds = memory.get_stuff("bounds").content
            assert isinstance(bounds, _Bounds)
            numbers = [item.number for item in counts.items]
            numbers += [bounds.first, bounds.last, memory.get_stuff("limit").as_number.number]
            assert all(before < after for before, after in pairwise(numbers)), numbers
