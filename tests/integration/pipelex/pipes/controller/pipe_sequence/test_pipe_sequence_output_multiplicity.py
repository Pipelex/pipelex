"""Test for PipeSequence output multiplicity validation."""

from typing import Any, Callable

import pytest

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.interpreter_hub import get_pipe_library
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipe_controllers.sequence.pipe_sequence_blueprint import PipeSequenceBlueprint
from pipelex.pipe_controllers.sub_pipe_blueprint import SubPipeBlueprint
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint
from pipelex.validation_error_types import PipeValidationErrorType

_DOMAIN_CODE = "test_multiplicity"
_LAST_STEP_CODE = "last_step"

_BATCH_OVER_CVS: dict[str, Any] = {"batch_over": "cvs", "batch_as": "cv_pdf"}


def _build_sequence(*, step_output: str, step_kwargs: dict[str, Any], sequence_output: str) -> PipeSequence:
    """A sequence declaring `sequence_output`, whose one step runs a PipeLLM declaring `step_output`, over a list of documents when it batches."""
    is_batched = "batch_over" in step_kwargs
    llm_pipe = PipeFactory[PipeLLM].make_from_blueprint(
        domain_code=_DOMAIN_CODE,
        pipe_code=_LAST_STEP_CODE,
        blueprint=PipeLLMBlueprint(
            description="LLM run by the last step",
            inputs={"cv_pdf": "Document"} if is_batched else {"input_text": "Text"},
            output=step_output,
            model="$testing-text",
            prompt="@cv_pdf" if is_batched else "@input_text",
        ),
    )
    get_pipe_library().add_new_pipe(llm_pipe)

    sequence_pipe = PipeFactory[PipeSequence].make_from_blueprint(
        domain_code=_DOMAIN_CODE,
        pipe_code="sequence",
        blueprint=PipeSequenceBlueprint(
            description="Sequence whose last step gives its output",
            inputs={"cvs": "Document[]"} if is_batched else {"input_text": "Text"},
            output=sequence_output,
            steps=[SubPipeBlueprint(pipe=f"{_DOMAIN_CODE}.{_LAST_STEP_CODE}", result="result", **step_kwargs)],
        ),
    )
    get_pipe_library().add_new_pipe(sequence_pipe)
    return sequence_pipe


class TestPipeSequenceOutputMultiplicity:
    """Test that PipeSequence validates output multiplicity matches the last step."""

    @pytest.mark.parametrize(
        ("step_output", "step_kwargs", "sequence_output"),
        [
            pytest.param("Text", {}, "Text", id="single-to-single"),
            pytest.param("Text[]", {}, "Text[]", id="variable-to-variable"),
            # A fixed count of items fulfills the "list of items" requirement.
            pytest.param("Text[3]", {}, "Text[]", id="fixed-to-variable"),
            # Batching produces one output per item, so the effective multiplicity is variable.
            pytest.param("Text", _BATCH_OVER_CVS, "Text[]", id="batched-to-variable"),
            pytest.param("Text", {**_BATCH_OVER_CVS, "nb_output": 6}, "Text[]", id="batched-with-nb-output-to-variable"),
            pytest.param("Text", {"nb_output": 5}, "Text[5]", id="nb-output-alone-to-fixed"),
            pytest.param("Text", {"multiple_output": True}, "Text[]", id="multiple-output-alone-to-variable"),
        ],
    )
    def test_a_compatible_last_step_validates(
        self,
        load_empty_library: Callable[[], str],
        step_output: str,
        step_kwargs: dict[str, Any],
        sequence_output: str,
    ):
        """Validation passes when the sequence's output multiplicity is the one its last step yields, or a variable list over a fixed one."""
        load_empty_library()

        _build_sequence(step_output=step_output, step_kwargs=step_kwargs, sequence_output=sequence_output).validate_with_libraries()

    @pytest.mark.parametrize(
        ("step_output", "step_kwargs", "sequence_output", "yielded"),
        [
            pytest.param("Text[3]", {}, "Text", "Text[3]", id="fixed-to-single"),
            pytest.param("Text[]", {}, "Text", "Text[]", id="variable-to-single"),
            # The exact number of items a variable list holds cannot be guaranteed.
            pytest.param("Text[]", {}, "Text[3]", "Text[]", id="variable-to-fixed"),
            pytest.param("Text", _BATCH_OVER_CVS, "Text", "Text[]", id="batched-to-single"),
            # The run stores one result per item of the batched list, whatever `nb_output` the step asks for: neither the
            # fixed count nor the single form `nb_output = 1` spells is what it yields (`SubPipe.result_spec`).
            pytest.param("Text", {**_BATCH_OVER_CVS, "nb_output": 6}, "Text[6]", "Text[]", id="batched-with-nb-output-to-fixed"),
            pytest.param("Text", {**_BATCH_OVER_CVS, "nb_output": 1}, "Text", "Text[]", id="batched-with-one-output-to-single"),
        ],
    )
    def test_an_incompatible_last_step_is_refused(
        self,
        load_empty_library: Callable[[], str],
        step_output: str,
        step_kwargs: dict[str, Any],
        sequence_output: str,
        yielded: str,
    ):
        """The refusal speaks author syntax (Text vs Text[3]) and names the concrete fix, never the internal repr (`multiplicity=None/True`)."""
        load_empty_library()
        sequence_pipe = _build_sequence(step_output=step_output, step_kwargs=step_kwargs, sequence_output=sequence_output)

        with pytest.raises(PipeValidationError) as exc_info:
            sequence_pipe.validate_with_libraries()

        assert exc_info.value.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        error_message = str(exc_info.value)
        assert "multiplicity" in error_message.lower()
        assert "multiplicity=" not in error_message
        assert f"declares its output as '{sequence_output}', but its last step '{_LAST_STEP_CODE}' yields '{yielded}'" in error_message
        assert f"Update the sequence's output to '{yielded}'" in error_message
