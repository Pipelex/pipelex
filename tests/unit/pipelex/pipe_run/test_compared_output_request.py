import pytest

from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory


class TestComparedOutputRequest:
    """Whether an output request is compared with the result crosses a process boundary with the run params."""

    def test_a_request_is_compared_by_default(self) -> None:
        run_params = PipeRunParamsFactory.make_run_params(output_multiplicity=1)

        assert run_params.is_output_multiplicity_compared
        assert run_params.compared_output_multiplicity == 1

    @pytest.mark.parametrize("asked_multiplicity", [1, False])
    def test_a_waived_comparison_survives_serialization(self, asked_multiplicity: VariableMultiplicity) -> None:
        run_params = PipeRunParamsFactory.make_run_params(output_multiplicity=asked_multiplicity)
        waived_params = run_params.model_copy(update={"is_output_multiplicity_compared": False})

        loaded_params = PipeRunParams.model_validate_json(waived_params.model_dump_json())

        assert loaded_params == waived_params
        assert loaded_params.output_multiplicity == asked_multiplicity
        assert loaded_params.compared_output_multiplicity is None

    def test_params_written_without_the_field_are_compared(self) -> None:
        written = PipeRunParamsFactory.make_run_params(output_multiplicity=1).model_dump(mode="json")
        written.pop("is_output_multiplicity_compared")

        assert PipeRunParams.model_validate(written).compared_output_multiplicity == 1
