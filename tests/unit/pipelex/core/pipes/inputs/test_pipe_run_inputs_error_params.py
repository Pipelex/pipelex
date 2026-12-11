from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.pipes.inputs.exceptions import PipeRunInputsError
from pipelex.errors.problem import ProblemView
from pipelex.system.pipe_run_mode import PipeRunMode


class TestPipeRunInputsErrorParams:
    @pytest.mark.parametrize(
        ("error", "expected_code", "expected_params", "expected_detail"),
        [
            pytest.param(
                PipeRunInputsError(message="operator text", run_mode=PipeRunMode.DRY, pipe_code="polish_reply", variable_name="routed"),
                CoreCode.PIPE_INPUT_UNRESOLVED,
                {"pipe": "polish_reply", "variable": "routed"},
                "Pipe 'polish_reply' could not read 'routed', which an earlier step should have produced.",
                id="default_code_from_variable_name",
            ),
            pytest.param(
                PipeRunInputsError(
                    message="operator text",
                    run_mode=PipeRunMode.DRY,
                    pipe_code="polish_reply",
                    missing_inputs=["routed", "notes"],
                    variable_name="routed",
                ),
                CoreCode.PIPE_INPUT_UNRESOLVED,
                {"pipe": "polish_reply", "variable": "routed, notes"},
                "Pipe 'polish_reply' could not read 'routed, notes', which an earlier step should have produced.",
                id="default_code_names_every_missing_input",
            ),
            pytest.param(
                PipeRunInputsError(message="operator text", run_mode=PipeRunMode.LIVE, pipe_code="greet", missing_inputs=["name"]).with_error_code(
                    CoreCode.INPUT_MISSING
                ),
                CoreCode.INPUT_MISSING,
                {"input": "name"},
                "The request does not give the input 'name', which the method requires.",
                id="input_missing_names_the_input",
            ),
            pytest.param(
                PipeRunInputsError(
                    message="operator text", run_mode=PipeRunMode.LIVE, pipe_code="read_file", variable_name="document"
                ).with_error_code(CoreCode.INPUT_REFERENCE_NOT_FOUND),
                CoreCode.INPUT_REFERENCE_NOT_FOUND,
                {"input": "document"},
                "The input 'document' refers to something that does not exist.",
                id="reference_not_found_names_the_input",
            ),
        ],
    )
    def test_the_caller_reads_the_names_the_error_could_not_read(
        self, error: PipeRunInputsError, expected_code: CoreCode, expected_params: dict[str, Any], expected_detail: str
    ) -> None:
        """A raise site that gives no parameters still renders its code's sentence whole, naming what it could not read."""
        problem = error.to_problem(view=ProblemView.CALLER)

        assert problem.code == expected_code
        assert problem.params is not None
        assert problem.params.as_wire() == expected_params
        assert problem.detail == expected_detail
