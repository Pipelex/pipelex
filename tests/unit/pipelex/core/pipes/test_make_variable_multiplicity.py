import pytest

from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity, make_variable_multiplicity
from tests.unit.pipelex.core.pipes.data import MAKE_VARIABLE_MULTIPLICITY_TEST_CASES


class TestMakeVariableMultiplicity:
    @pytest.mark.parametrize(
        ("nb_items", "multiple_items", "expected_result", "description"),
        MAKE_VARIABLE_MULTIPLICITY_TEST_CASES,
        ids=[case[3] for case in MAKE_VARIABLE_MULTIPLICITY_TEST_CASES],
    )
    def test_make_variable_multiplicity_all_cases(
        self,
        nb_items: int | None,
        multiple_items: bool | None,
        expected_result: VariableMultiplicity | None,
        description: str,
    ):
        """Test make_variable_multiplicity with all parameter combinations."""
        result = make_variable_multiplicity(nb_items=nb_items, multiple_items=multiple_items)
        assert result == expected_result, f"Failed case: {description}"
        # `True == 1`, so equality alone cannot tell `[]` from a fixed count of one
        assert type(result) is type(expected_result), f"Failed case: {description}"
