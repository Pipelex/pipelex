import pytest

from pipelex.core.pipes.variable_multiplicity import is_multiplicity_compatible


class TestIsMultiplicityCompatible:
    """Test multiplicity compatibility checking between source and target multiplicities."""

    @pytest.mark.parametrize(
        ("source_multiplicity", "target_multiplicity", "expected"),
        [
            # Case 1: Target expects single item (None)
            (None, None, True),
            (True, None, False),
            (3, None, False),
            # Case 2: Target expects variable-length list (True)
            (True, True, True),
            (3, True, True),  # Fixed count fulfills variable expectation
            (1, True, False),  # `[1]` is the single form, and a single cannot fulfill a list expectation
            (None, True, False),  # Single cannot fulfill list expectation
            # Case 3: Target expects fixed count (integer)
            (3, 3, True),
            (5, 5, True),
            (1, 1, True),  # Both collapse to the single form
            (1, None, True),  # `[1]` fulfills a bare single expectation - it is the same slot
            (3, 5, False),  # Different fixed counts are incompatible
            (True, 3, False),  # Variable cannot fulfill fixed expectation
            (True, 1, False),  # A variable list cannot fulfill the single form (and True == 1 must not conflate them)
            (None, 3, False),
            (None, 1, True),  # A bare single fulfills `[1]` - it is the same slot
            # Regression: isinstance(False, int) is True, so False must not count as a fixed count
            (False, True, False),
            # False is not None: only None is the single form
            (False, None, False),
        ],
    )
    def test_multiplicity_compatibility(
        self,
        source_multiplicity: bool | int | None,
        target_multiplicity: bool | int | None,
        expected: bool,
    ):
        """Test various multiplicity compatibility scenarios."""
        result = is_multiplicity_compatible(source_multiplicity=source_multiplicity, target_multiplicity=target_multiplicity)
        assert result == expected
