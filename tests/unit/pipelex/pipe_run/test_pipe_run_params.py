import pytest

from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity, VariableMultiplicityResolution
from pipelex.pipe_run.pipe_run_params import (
    output_multiplicity_to_apply,
)
from tests.unit.pipelex.pipe_run.data import OUTPUT_MULTIPLICITY_TO_APPLY_TEST_CASES


class TestOutputMultiplicityToApply:
    """Test cases for output_multiplicity_to_apply function."""

    @pytest.mark.parametrize(
        ("base", "override", "expected_result", "description"),
        OUTPUT_MULTIPLICITY_TO_APPLY_TEST_CASES,
        ids=[case[3] for case in OUTPUT_MULTIPLICITY_TO_APPLY_TEST_CASES],
    )
    def test_output_multiplicity_to_apply_all_cases(
        self,
        base: VariableMultiplicity | None,
        override: VariableMultiplicity | None,
        expected_result: VariableMultiplicityResolution,
        description: str,
    ):
        """Test output_multiplicity_to_apply with all parameter combinations."""
        result = output_multiplicity_to_apply(base_multiplicity=base, override_multiplicity=override)
        assert isinstance(result, VariableMultiplicityResolution)
        assert result.resolved_multiplicity == expected_result.resolved_multiplicity, f"Failed resolved_multiplicity for case: {description}"
        # `True == 1` and `False == 0`, and a flag is not a count.
        assert type(result.resolved_multiplicity) is type(expected_result.resolved_multiplicity), f"Failed resolved type for case: {description}"
        assert result.is_multiple_outputs_enabled == expected_result.is_multiple_outputs_enabled, (
            f"Failed enable_multiple_outputs for case: {description}"
        )
        assert result.specific_output_count == expected_result.specific_output_count, f"Failed specific_output_count for case: {description}"

    def test_a_base_count_of_one_is_the_single_form(self):
        """A pipe declaring `output = "Concept[1]"` produces one object, not a one-item list.

        The parser collapses the count before it ever reaches here, so this pins the arm rather than
        the path: handed the value 1 directly, the resolution must still be the single form.
        """
        result = output_multiplicity_to_apply(base_multiplicity=1, override_multiplicity=None)
        assert result.resolved_multiplicity is None
        assert result.is_multiple_outputs_enabled is False
        assert result.specific_output_count is None
