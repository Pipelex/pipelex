import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.base_exceptions import ValidationErrorCategory
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import ProblemView
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validation_render import render_invalid_verdict_markdown
from tests.integration.pipelex.cases import InputUnresolvedBundles

_SENTENCE = "Pipe 'cv_screening.polish_reply' could not read 'routed', which an earlier step should have produced."


class TestInputUnresolvedDetail:
    @pytest.mark.asyncio
    async def test_a_batch_over_a_condition_validates(self) -> None:
        """A step reading the result of a condition step whose outcomes are sequences finds it, inside a batch's branch."""
        await validate_bundle(mthds_contents=[InputUnresolvedBundles.BATCH_OVER_CONDITION], mthds_sources=[InputUnresolvedBundles.SOURCE])

    @pytest.mark.asyncio
    async def test_a_batch_over_a_condition_names_the_value_its_step_could_not_read(self, mocker: MockerFixture) -> None:
        """The item names what its step could not read, where it used to read only its code's title.

        A method whose dry run would miss a value is refused at load, so the miss is made here: the outcome sequences no longer
        store their output under the condition step's result, `routed`, which `polish_reply` then cannot read.
        """
        mocker.patch.object(PipeSequence, "_store_output_under_result", autospec=True, return_value=None)
        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(mthds_contents=[InputUnresolvedBundles.BATCH_OVER_CONDITION], mthds_sources=[InputUnresolvedBundles.SOURCE])

        (validation_item,) = exc_info.value.validation_error_items()
        assert validation_item.category == ValidationErrorCategory.DRY_RUN
        assert validation_item.pipe_code == "screen_cv"
        assert validation_item.message == f"Pipe 'screen_cv' failed its dry run: {_SENTENCE}"

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.errors is not None
        (problem_item,) = problem.errors
        assert problem_item.code == CoreCode.PIPE_INPUT_UNRESOLVED
        assert problem_item.detail == _SENTENCE
        assert problem_item.detail != error_code_spec(CoreCode.PIPE_INPUT_UNRESOLVED).title
        assert problem_item.params is not None
        assert problem_item.params.as_wire()["variable"] == "routed"
        assert problem_item.location is not None
        assert problem_item.location.pipe == "screen_cv"

        markdown = render_invalid_verdict_markdown(items=problem.errors, message=problem.detail)
        assert f"   - {_SENTENCE}" in markdown
