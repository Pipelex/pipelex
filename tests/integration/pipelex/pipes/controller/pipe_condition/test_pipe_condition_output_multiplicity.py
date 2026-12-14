"""A condition's declared output multiplicity fits every pipe it can run, or the method is refused when it loads.

What reads a condition's result, a sequence step or a batch among them, is checked against what the condition declares. One that
declares a single value over an outcome giving a list would let a list through where one value was promised, or the reverse.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.base_exceptions import ValidationErrorItem

_OUTCOME_PIPES = {
    "one_note": "Text",
    "one_note_by_count": "Text[1]",
    "maybe_note": "Text?",
    "many_notes": "Text[]",
    "three_notes": "Text[3]",
    "one_letter": "Letter",
    "many_letters": "Letter[]",
}

_HEAD = """
domain = "note_routing"
description = "Routes a topic to the pipes writing notes about it"
main_pipe = "main"

[concept]
Letter = "A letter about a topic"
"""

_OUTCOME_PIPE = """
[pipe.{code}]
type = "PipeLLM"
description = "Writes about a topic"
inputs = {{ topic = "Text" }}
output = "{output}"
prompt = "Write about $topic"
"""

_MAYBE_NOTE = """
[pipe.maybe_note]
type = "PipeCondition"
description = "Writes a note, or nothing"
inputs = { topic = "Text" }
output = "Text?"
expression = "topic"
outcomes = { write = "one_note" }
default_outcome = "continue"
"""

_CALLER = """
[pipe.main]
type = "PipeSequence"
description = "Routes the topic"
inputs = {{ topic = "Text" }}
output = "{output}"
steps = [
  {{ pipe = "route", result = "routed" }},
]
"""


def _condition(*, output: str, outcomes: list[str], default_outcome: str, code: str = "main") -> str:
    """A bundle whose condition declares `output` over the outcome pipes named, each declared as `_OUTCOME_PIPES` says."""
    outcome_pipes = "".join(
        _OUTCOME_PIPE.format(code=pipe_code, output=ref) for pipe_code, ref in _OUTCOME_PIPES.items() if pipe_code != "maybe_note"
    )
    outcomes_table = ", ".join(f'case_{index} = "{outcome}"' for index, outcome in enumerate(outcomes))
    return f"""{_HEAD}{outcome_pipes}{_MAYBE_NOTE}
[pipe.{code}]
type = "PipeCondition"
description = "Routes the topic"
inputs = {{ topic = "Text" }}
output = "{output}"
expression = "topic"
outcomes = {{ {outcomes_table} }}
default_outcome = "{default_outcome}"
"""


async def _refusal(*, bundle: str) -> "tuple[ValidationErrorItem, str]":
    """The one item of the verdict refusing the bundle, with the code its problem carries."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await validate_bundle(mthds_contents=[bundle])
    items = exc_info.value.validation_error_items()
    assert len(items) == 1
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.errors is not None
    assert len(problem.errors) == 1
    return items[0], problem.errors[0].code


@pytest.mark.asyncio(loop_scope="class")
class TestPipeConditionOutputMultiplicity:
    @pytest.mark.parametrize(
        ("bundle", "message"),
        [
            pytest.param(
                _condition(output="Text", outcomes=["many_notes"], default_outcome="many_notes"),
                (
                    "PipeCondition 'main' declares its output as 'Text', but its outcome pipe 'many_notes' gives 'Text[]'. Declare the "
                    "condition's output as 'Text[]', or map it only to pipes giving one value."
                ),
                id="one-value-over-a-list",
            ),
            pytest.param(
                _condition(output="Text[]", outcomes=["many_notes"], default_outcome="one_note"),
                (
                    "PipeCondition 'main' declares its output as 'Text[]', but its outcome pipe 'one_note' gives 'Text'. Its outcomes give one "
                    "value for some and a list for others: make every outcome give a list, or declare the condition's output as 'Anything'."
                ),
                id="a-list-over-a-default-outcome-giving-one-value",
            ),
            pytest.param(
                _condition(output="Text[]", outcomes=["one_note"], default_outcome="fail"),
                "gives 'Text'. Declare the condition's output as 'Text', or map it only to pipes giving a list.",
                id="a-list-over-one-value",
            ),
            pytest.param(
                _condition(output="Text[]", outcomes=["maybe_note"], default_outcome="fail"),
                "gives 'Text?'. Declare the condition's output as 'Text?', or map it only to pipes giving a list.",
                id="a-list-over-one-optional-value",
            ),
            pytest.param(
                _condition(output="Text[3]", outcomes=["many_notes"], default_outcome="fail"),
                "gives 'Text[]'. Declare the condition's output as 'Text[]', or map it only to pipes giving 3 values.",
                id="a-fixed-count-over-an-open-list",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["three_notes"], default_outcome="fail"),
                "gives 'Text[3]'. Declare the condition's output as 'Text[3]', or map it only to pipes giving one value.",
                id="one-value-over-a-fixed-count",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["three_notes"], default_outcome="many_notes"),
                "gives 'Text[]'. Declare the condition's output as 'Text[]', or map it only to pipes giving one value.",
                id="one-value-over-a-fixed-count-and-an-open-list",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["many_letters"], default_outcome="many_notes"),
                "Declare the condition's output as 'Anything[]', or map it only to pipes giving one value.",
                id="one-value-over-lists-of-different-concepts",
            ),
            pytest.param(
                _condition(output="Anything[]", outcomes=["many_letters"], default_outcome="one_note"),
                "make every outcome give a list, or declare the condition's output as 'Anything'.",
                id="a-list-of-anything-over-one-value",
            ),
            pytest.param(
                # What `continue` asks for, `?`, is there, and no list can carry it.
                _condition(output="Text?", outcomes=["many_notes"], default_outcome="continue"),
                (
                    "PipeCondition 'main' declares its output as 'Text?', but its outcome pipe 'many_notes' gives 'Text[]'. A list cannot be "
                    "marked optional, and the condition can resolve to 'continue', which gives nothing: route that case to a pipe that gives an "
                    "empty list instead and declare the condition's output as 'Text[]', or declare it as 'Anything?'."
                ),
                id="an-optional-value-over-a-list-beside-continue",
            ),
        ],
    )
    async def test_an_outcome_of_another_multiplicity_is_refused(self, load_empty_library: Callable[[], str], bundle: str, message: str) -> None:
        load_empty_library()

        refusal, error_code = await _refusal(bundle=bundle)

        assert message in refusal.message
        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        assert error_code == CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH
        assert refusal.pipe_code == "main"
        assert refusal.suggested_fix is None

    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_condition(output="Text", outcomes=["one_note"], default_outcome="one_note_by_count"), id="one-value-or-a-count-of-one"),
            pytest.param(_condition(output="Text[]", outcomes=["many_notes"], default_outcome="three_notes"), id="an-open-list-over-any-list"),
            pytest.param(_condition(output="Text[3]", outcomes=["three_notes"], default_outcome="fail"), id="a-fixed-count-over-the-same-count"),
            pytest.param(_condition(output="Anything", outcomes=["many_notes"], default_outcome="one_letter"), id="anything-over-any-outcome"),
            pytest.param(
                _condition(output="Anything[]", outcomes=["many_notes"], default_outcome="many_letters"), id="a-list-of-anything-over-lists"
            ),
            pytest.param(_condition(output="Anything?", outcomes=["many_notes"], default_outcome="continue"), id="anything-optional-beside-continue"),
            pytest.param(_condition(output="Text?", outcomes=["one_note"], default_outcome="continue"), id="an-optional-value-beside-continue"),
        ],
    )
    async def test_outcomes_fitting_the_declared_multiplicity_load(self, load_empty_library: Callable[[], str], bundle: str) -> None:
        load_empty_library()

        result = await validate_bundle(mthds_contents=[bundle])

        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize(
        ("output", "advice"),
        [
            (
                "Text[]",
                "A list cannot be marked optional: route that case to a pipe that gives an empty list, or declare the output as 'Anything?'.",
            ),
            (
                "Text",
                (
                    "Declare the output optional ('native.Text?'), or remove the 'continue' outcome. When its outcomes give lists, which cannot "
                    "be marked optional, route that case to a pipe that gives an empty list instead, or declare the output as 'Anything?'."
                ),
            ),
        ],
    )
    async def test_continue_beside_lists_is_not_told_to_mark_one_value_optional(
        self, load_empty_library: Callable[[], str], output: str, advice: str
    ) -> None:
        """Declaring `Text?` over an outcome giving a list is refused in its turn, so the advice names what does load."""
        load_empty_library()

        refusal, _ = await _refusal(bundle=_condition(output=output, outcomes=["many_notes"], default_outcome="continue"))

        assert refusal.error_type == PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
        assert advice in refusal.message

    async def test_the_condition_is_refused_before_the_sequence_ending_with_it(self, load_empty_library: Callable[[], str]) -> None:
        """The sequence, right to declare a list, would otherwise be told, with a fix applied without asking, to declare one value."""
        load_empty_library()
        condition = _condition(output="Text", outcomes=["many_notes"], default_outcome="fail", code="route")
        head, pipes = condition.split("[pipe.one_note]", maxsplit=1)

        refusal, _ = await _refusal(bundle=f"{head}{_CALLER.format(output='Text[]')}\n[pipe.one_note]{pipes}")

        assert refusal.pipe_code == "route"
        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
