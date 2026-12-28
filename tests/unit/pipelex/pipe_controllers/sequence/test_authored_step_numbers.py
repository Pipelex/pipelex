"""The number a sequence's messages give each of its steps: its place among the steps the author wrote."""

import itertools
from collections import UserList
from collections.abc import Iterator
from typing import cast

import pytest
from typing_extensions import override

from pipelex.pipe_controllers.binding.binding_step import BindingStep
from pipelex.pipe_controllers.sequence.sequence_typed_flow import SequenceStep, authored_step_count, authored_step_numbers
from pipelex.pipe_controllers.sub_pipe import SubPipe

_PIPE_STEP = SubPipe(pipe_code="notes.summarize")
_BINDING = BindingStep(from_path="report.body", output_name="body")
# The binding a sequence writes for a dotted `batch_over`, which no author wrote.
_WRITTEN_BINDING = BindingStep(from_path="report.pages", output_name="pages", is_dotted_batch_over=True)


class _Steps(UserList[SequenceStep]):
    """Steps counting how many of them were read."""

    nb_reads = 0

    @override
    def __iter__(self) -> Iterator[SequenceStep]:
        for step in super().__iter__():
            self.nb_reads += 1
            yield step


class TestAuthoredStepNumbers:
    @pytest.mark.parametrize("nb_steps", [0, 1, 2, 5])
    def test_a_step_s_number_leaves_out_the_bindings_written_before_it(self, nb_steps: int) -> None:
        kinds: list[SequenceStep] = [_PIPE_STEP, _BINDING, _WRITTEN_BINDING]
        for steps in itertools.product(kinds, repeat=nb_steps):
            expected = [step_index + 1 - steps[:step_index].count(_WRITTEN_BINDING) for step_index in range(nb_steps)]
            assert authored_step_numbers(steps=list(steps)) == expected

    def test_a_dotted_batch_over_shares_the_number_of_its_step(self) -> None:
        steps: list[SequenceStep] = [_PIPE_STEP, _WRITTEN_BINDING, _PIPE_STEP, _BINDING]

        assert authored_step_numbers(steps=steps) == [1, 2, 2, 3]
        assert authored_step_count(steps=steps) == 3

    def test_each_step_is_read_once_to_number_them_all(self) -> None:
        steps = _Steps([_PIPE_STEP, _WRITTEN_BINDING] * 50)

        assert len(authored_step_numbers(steps=cast("list[SequenceStep]", steps))) == 100
        assert steps.nb_reads == 100
