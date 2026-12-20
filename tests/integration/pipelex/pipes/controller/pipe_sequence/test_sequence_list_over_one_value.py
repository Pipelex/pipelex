"""A sequence declaring an open list takes a last step that always gives one value, and the refusals kept say what loads.

The run makes the value a list of one item (`test_single_value_fulfils_list`). What a step reads is held to the strict rule: one
value is no list for an input or a `batch_over`.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.suggested_fix import SetKeyOp
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.base_exceptions import ValidationErrorItem

_PIPES = """
domain = "one_note_lists"
description = "Sequences declaring a list over a last step giving one note"
main_pipe = "main"

[concept.Parcel]
description = "A parcel received at the depot"

[concept.Parcel.structure]
carrier = { type = "text", description = "The carrier who brought it", required = true }
remark = { type = "text", description = "What the carrier said of it" }

[concept.Remark]
description = "A remark on a parcel"
refines = "Text"

[pipe.one_note]
type = "PipeLLM"
description = "Writes a note"
inputs = { topic = "Text" }
output = "Text"
prompt = "Write about $topic"

[pipe.one_note_by_count]
type = "PipeLLM"
description = "Writes a note, declared by a count of one"
inputs = { topic = "Text" }
output = "Text[1]"
prompt = "Write about $topic"

[pipe.one_remark]
type = "PipeLLM"
description = "Writes a remark"
inputs = { topic = "Text" }
output = "Remark"
prompt = "Remark on $topic"

[pipe.many_notes]
type = "PipeLLM"
description = "Writes notes"
inputs = { topic = "Text" }
output = "Text[]"
prompt = "Write about $topic"

[pipe.any_note]
type = "PipeCondition"
description = "Writes whatever its outcome writes"
inputs = { topic = "Text" }
output = "Anything"
expression = "topic"
outcomes = { write = "many_notes" }
default_outcome = "fail"

[pipe.maybe_note]
type = "PipeCondition"
description = "Writes a note, or nothing"
inputs = { topic = "Text" }
output = "Text?"
expression = "topic"
outcomes = { write = "one_note" }
default_outcome = "continue"

[pipe.join_notes]
type = "PipeLLM"
description = "Sums up notes"
inputs = { notes = "Text[]" }
output = "Text"
prompt = "Sum up $notes"
"""

_MAIN = """
[pipe.main]
type = "PipeSequence"
description = "Runs the steps of a case"
inputs = {{ topic = "{topic}", parcel = "Parcel" }}
output = "{output}"
steps = [
  {steps}
]
"""

# The sequence reads both its inputs, whatever the case's own steps read.
_READ_INPUTS = ['{ from = "topic", result = "kept_topic" }', '{ from = "parcel.carrier", result = "carrier" }']
_ABSENCE = "an absent value is not an empty list"


def _bundle(*steps: str, output: str = "Text[]", topic: str = "Text") -> str:
    return _PIPES + _MAIN.format(steps=",\n  ".join([*_READ_INPUTS, *steps]) + ",", output=output, topic=topic)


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
class TestSequenceListOverOneValue:
    @pytest.mark.parametrize(
        ("step", "output"),
        [
            pytest.param('{ pipe = "one_note", result = "note" }', "Text[]", id="one-value"),
            pytest.param('{ pipe = "one_note_by_count", result = "note" }', "Text[]", id="a-count-of-one"),
            pytest.param('{ pipe = "one_remark", result = "note" }', "Text[]", id="one-value-of-a-refining-concept"),
            pytest.param('{ pipe = "one_note", result = "note" }', "Anything[]", id="a-list-of-anything"),
            pytest.param('{ pipe = "many_notes", result = "note", nb_output = 1 }', "Text[]", id="a-list-asked-for-one"),
            pytest.param('{ pipe = "many_notes", result = "note", multiple_output = false }', "Text[]", id="a-list-asked-for-no-several"),
            pytest.param('{ from = "parcel.carrier", result = "note" }', "Text[]", id="a-binding-of-a-field"),
            pytest.param('{ from = "topic", result = "note" }', "Text[]", id="a-binding-of-a-bare-name"),
        ],
    )
    async def test_a_last_step_giving_one_value_loads(self, load_empty_library: Callable[[], str], step: str, output: str) -> None:
        load_empty_library()

        result = await validate_bundle(mthds_contents=[_bundle(step, output=output)])

        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize(
        ("step", "output", "topic", "advised", "message"),
        [
            pytest.param('{ pipe = "one_note", result = "note" }', "Text[3]", "Text", "Text", "yields 'Text'. Update", id="a-fixed-count"),
            pytest.param(
                '{ pipe = "many_notes", result = "note" }', "Text", "Text", "Text[]", "yields 'Text[]'. Update", id="a-list-under-one-value"
            ),
            pytest.param(
                '{ pipe = "many_notes", result = "note", multiple_output = false }',
                "Text[2]",
                "Text",
                "Text",
                "yields 'Text'. Update",
                id="asked-for-one",
            ),
            pytest.param('{ pipe = "any_note", result = "note" }', "Anything[]", "Text", "Anything", "yields 'Anything'. Update", id="one-anything"),
            pytest.param('{ pipe = "maybe_note", result = "note" }', "Text[]", "Text", "Text?", _ABSENCE, id="an-optional-value"),
            pytest.param(
                '{ pipe = "one_note", result = "note" }',
                "Text[]",
                "Text?",
                "Text?",
                _ABSENCE,
                id="a-step-that-may-be-skipped",
            ),
            pytest.param(
                '{ from = "parcel.remark", result = "note" }',
                "Text[]",
                "Text",
                "Text?",
                _ABSENCE,
                id="a-binding-that-may-find-nothing",
            ),
        ],
    )
    async def test_the_refusals_kept_advise_an_output_that_loads(
        self, load_empty_library: Callable[[], str], step: str, output: str, topic: str, advised: str, message: str
    ) -> None:
        """An absence under a declared list is refused as a multiplicity too, never as an output to mark `?`, which no list can carry."""
        load_empty_library()

        refusal, error_code = await _refusal(bundle=_bundle(step, output=output, topic=topic))

        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        assert error_code == CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH
        assert refusal.pipe_code == "main"
        assert message in refusal.message
        assert refusal.suggested_fix is not None
        (fix_op,) = refusal.suggested_fix.ops
        assert isinstance(fix_op, SetKeyOp)
        assert (fix_op.table_path, fix_op.key, fix_op.value) == (["pipe", "main"], "output", advised)

        load_empty_library()
        result = await validate_bundle(mthds_contents=[_bundle(step, output=advised, topic=topic)])
        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param('{ pipe = "join_notes", result = "joined" }', id="a-step-input"),
            pytest.param('{ pipe = "one_note", batch_over = "notes", batch_as = "topic", result = "joined" }', id="a-batch-over"),
        ],
    )
    async def test_what_a_step_reads_stays_strict(self, load_empty_library: Callable[[], str], step: str) -> None:
        load_empty_library()
        output = "Text[]" if "batch_over" in step else "Text"

        refusal, error_code = await _refusal(bundle=_bundle('{ pipe = "one_note", result = "notes" }', step, output=output))

        assert refusal.error_type == PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
        assert error_code == CoreCode.METHOD_INPUT_CONCEPT_MISMATCH
