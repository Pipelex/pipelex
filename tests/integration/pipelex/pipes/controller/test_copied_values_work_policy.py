"""What the sequence, batch and parallel controllers ask the work policy before they copy values, and what they keep."""

import asyncio
import gc
import itertools
import weakref
from collections.abc import Generator
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipe_controllers.binding.binding_value import bind_content
from pipelex.pipe_run import copied_values
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkMeasure, WorkPlace, scoped_run_work_policy
from tests.helpers.recording_work_policy import REFUSAL, RecordingWorkPolicy, recording_work_policy

_NB_ITEMS = 40
_NOTES = [f"note {index}" for index in range(_NB_ITEMS)]

_COUNT_PIPE = """
[pipe.count_notes]
type = "PipeCompose"
description = "Counts the notes"
inputs = { notes = "Text[]" }
output = "Text"
template = "{{ notes | length }}"
"""

_BINDINGS = f"""
domain = "copied_values_bindings"
description = "Binds one list several times"
main_pipe = "bind_notes"

[pipe.bind_notes]
type = "PipeSequence"
description = "Binds the notes under three names"
inputs = {{ notes = "Text[]" }}
output = "Text"
steps = [
  {{ from = "notes", result = "first_copy" }},
  {{ from = "notes", result = "second_copy" }},
  {{ from = "notes", result = "third_copy" }},
  {{ pipe = "count_notes", result = "answer" }},
]
{_COUNT_PIPE}
"""

_PARALLEL = f"""
domain = "copied_values_parallel"
description = "Counts the notes in two branches"
main_pipe = "count_twice"

[pipe.count_twice]
type = "PipeParallel"
description = "Counts the notes twice"
inputs = {{ notes = "Text[]" }}
output = "Composite"
add_each_output = true
branches = [
  {{ pipe = "count_notes", result = "first_count" }},
  {{ pipe = "count_notes", result = "second_count" }},
]
{_COUNT_PIPE}
"""

_BATCH = """
domain = "copied_values_batch"
description = "Tags each note with a shared context"
main_pipe = "tag_notes"

[pipe.tag_notes]
type = "PipeBatch"
description = "Tags each note"
inputs = { notes = "Text[]", context = "Text" }
output = "Text[]"
branch_pipe_code = "tag_note"
input_list_name = "notes"
input_item_name = "note"

[pipe.tag_note]
type = "PipeCompose"
description = "Tags one note"
inputs = { note = "Text", context = "Text" }
output = "Text"
template = "$note of $context"
"""

_CONSTRUCT = """
domain = "copied_values_construct"
description = "Writes a card about a note"
main_pipe = "write_card"

[concept.NoteCard]
description = "A card about a note"

[concept.NoteCard.structure]
title = { type = "text", description = "The title" }
body = { type = "text", description = "The body" }

[pipe.write_card]
type = "PipeCompose"
description = "Writes the card"
inputs = { note = "Text" }
output = "NoteCard"

[pipe.write_card.construct]
title = { template = "About $note" }
body = { template = "The note says: $note" }
"""


async def _run(bundle: str, *, inputs: dict[str, Any]) -> PipeOutput:
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=False)
    runner = PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=PipeRunMode.LIVE)
    response = await runner.execute(mthds_contents=[bundle], inputs=inputs)
    return response.pipe_output


@pytest.mark.asyncio(loop_scope="class")
class TestCopiedValuesWorkPolicy:
    async def test_each_binding_states_the_values_the_run_bound_in_all(self) -> None:
        with recording_work_policy() as policy:
            await _run(_BINDINGS, inputs={"notes": _NOTES})

        amounts = policy.amounts_at(place=WorkPlace.VALUE_BINDING, measure=WorkMeasure.VALUES)
        assert len(amounts) == 3
        assert amounts[0] > _NB_ITEMS
        assert amounts == [amounts[0], 2 * amounts[0], 3 * amounts[0]]
        assert all(request.caller_identity is not None for request in policy.requests)

    async def test_a_refused_binding_fails_the_run_before_it_copies(self, mocker: MockerFixture) -> None:
        copy_spy = mocker.patch("pipelex.pipe_controllers.binding.binding_value.copy.deepcopy", side_effect=AssertionError("copied"))

        with recording_work_policy(limits={WorkPlace.VALUE_BINDING: _NB_ITEMS}), pytest.raises(PipelineExecutionError) as exc_info:
            await _run(_BINDINGS, inputs={"notes": _NOTES})

        copy_spy.assert_not_called()
        assert REFUSAL.reason in str(exc_info.value)

    async def test_bindings_leave_the_event_loop_to_the_other_tasks(self, mocker: MockerFixture) -> None:
        """A sequence awaits between two bindings, so a task beside it takes its turn."""
        turns: list[str] = []

        def recording_bind(**kwargs: Any) -> Any:
            turns.append("bind")
            return bind_content(**kwargs)

        mocker.patch("pipelex.pipe_controllers.binding.binding_step.bind_content", side_effect=recording_bind)
        is_done = False

        async def take_turns() -> None:
            while not is_done:
                turns.append("other")
                await asyncio.sleep(0)

        other_task = asyncio.create_task(take_turns())
        await _run(_BINDINGS, inputs={"notes": _NOTES})
        is_done = True
        await other_task

        bind_turns = [index for index, turn in enumerate(turns) if turn == "bind"]
        assert len(bind_turns) == 3
        assert all(later - earlier > 1 for earlier, later in itertools.pairwise(bind_turns))

    async def test_a_batch_states_its_branches_before_the_first_copy_and_each_as_it_starts(self) -> None:
        with recording_work_policy() as policy:
            await _run(_BATCH, inputs={"notes": _NOTES, "context": "kitchen"})

        assert policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.ITEMS) == [_NB_ITEMS]
        live_branches = policy.amounts_at(place=WorkPlace.LIVE_BRANCHES, measure=WorkMeasure.ITEMS)
        # The first branch is asked about as its job is built, then again as it starts.
        assert len(live_branches) == _NB_ITEMS + 1
        max_concurrency = get_config().interpreter.pipeline_execution.max_concurrency
        assert isinstance(max_concurrency, int)
        assert max(live_branches) == max_concurrency
        live_values = policy.amounts_at(place=WorkPlace.LIVE_BRANCHES, measure=WorkMeasure.VALUES)
        (fan_out_values,) = policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.VALUES)
        assert fan_out_values == live_values[0] * _NB_ITEMS

    async def test_an_item_given_many_times_counts_in_each_branch_that_copies_it(self) -> None:
        """Each branch copies its item apart from the others, however many of them hold the same one."""
        notes = ListContent[TextContent](items=[TextContent(text="note")] * _NB_ITEMS)

        with recording_work_policy() as policy:
            await _run(_BATCH, inputs={"notes": notes, "context": "kitchen"})

        (fan_out_values,) = policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.VALUES)
        assert fan_out_values == _NB_ITEMS * policy.amounts_at(place=WorkPlace.LIVE_BRANCHES, measure=WorkMeasure.VALUES)[0]

    async def test_a_long_fan_out_is_refused_before_it_is_counted_to_its_end(self, mocker: MockerFixture) -> None:
        mocker.patch.object(copied_values, "_VALUES_BETWEEN_QUESTIONS", new=10)
        tally = copied_values.CopiedValuesTally()
        counted: list[int] = []

        def count_branches() -> Generator[int, None, None]:
            for branch_index in range(100):
                counted.append(branch_index)
                yield 10

        with recording_work_policy(limits={WorkPlace.BRANCH_FAN_OUT: 100}) as policy, pytest.raises(WorkRefusedError):
            tally.ask_to_fan_out(branch_count=100, copied_values=count_branches())

        assert len(counted) == 11
        assert policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.VALUES)[-1] == 110

    @pytest.mark.parametrize("place", [WorkPlace.BRANCH_FAN_OUT, WorkPlace.LIVE_BRANCHES])
    @pytest.mark.parametrize(("bundle", "inputs"), [(_BATCH, {"notes": _NOTES, "context": "kitchen"}), (_PARALLEL, {"notes": _NOTES})])
    async def test_refused_branches_never_run(self, mocker: MockerFixture, place: WorkPlace, bundle: str, inputs: dict[str, Any]) -> None:
        copy_spies = [mocker.spy(WorkingMemory, name) for name in ("make_deep_copy", "make_deep_copy_of")]

        with recording_work_policy(limits={place: 0}), pytest.raises(PipelineExecutionError) as exc_info:
            await _run(bundle, inputs=inputs)

        for copy_spy in copy_spies:
            copy_spy.assert_not_called()
        assert REFUSAL.advice in str(exc_info.value)

    async def test_a_parallel_holds_no_branch_memory_when_it_combines(self, mocker: MockerFixture) -> None:
        """Each branch's copy of the memory is dropped as the branch ends, its result kept."""
        copies: list[weakref.ref[WorkingMemory]] = []
        alive_at_combine: list[int] = []
        make_deep_copy = WorkingMemory.make_deep_copy
        combine_stuffs = StuffFactory.combine_stuffs

        def recording_copy(self: WorkingMemory) -> WorkingMemory:
            copied = make_deep_copy(self)
            copies.append(weakref.ref(copied))
            return copied

        def recording_combine(**kwargs: Any) -> Stuff:
            gc.collect()
            alive_at_combine.append(sum(1 for copy in copies if copy() is not None))
            return combine_stuffs(**kwargs)

        mocker.patch.object(WorkingMemory, "make_deep_copy", new=recording_copy)
        mocker.patch.object(StuffFactory, "combine_stuffs", side_effect=recording_combine)

        pipe_output = await _run(_PARALLEL, inputs={"notes": _NOTES})

        assert len(copies) == 2
        assert alive_at_combine == [0]
        for name in ("first_count", "second_count"):
            assert pipe_output.working_memory.get_stuff_as_text(name=name).require_text() == str(_NB_ITEMS)

    async def test_a_parallel_states_its_branches_and_what_each_holds(self) -> None:
        with recording_work_policy() as policy:
            await _run(_PARALLEL, inputs={"notes": _NOTES})

        assert policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.ITEMS) == [2]
        (fan_out_values,) = policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.VALUES)
        live_values = policy.amounts_at(place=WorkPlace.LIVE_BRANCHES, measure=WorkMeasure.VALUES)
        assert live_values == [fan_out_values // 2, fan_out_values]

    @pytest.mark.parametrize(
        ("bundle", "inputs", "places"),
        [
            pytest.param(_BINDINGS, {"notes": _NOTES}, {WorkPlace.VALUE_BINDING}, id="bindings"),
            pytest.param(_PARALLEL, {"notes": _NOTES}, {WorkPlace.BRANCH_FAN_OUT, WorkPlace.LIVE_BRANCHES}, id="parallel"),
            pytest.param(_BATCH, {"notes": _NOTES, "context": "kitchen"}, {WorkPlace.BRANCH_FAN_OUT, WorkPlace.LIVE_BRANCHES}, id="batch"),
            pytest.param(_CONSTRUCT, {"note": "note"}, {WorkPlace.CONSTRUCT_TEXTS}, id="construct"),
        ],
    )
    async def test_workflow_code_asks_the_policy_of_the_run_what_a_process_would_ask_its_own(
        self, mocker: MockerFixture, bundle: str, inputs: dict[str, Any], places: set[WorkPlace]
    ) -> None:
        """Running the same method again, as a replay does, asks the same questions in the same order."""

        def questions(*, policy: RecordingWorkPolicy) -> list[tuple[WorkPlace, dict[WorkMeasure, int]]]:
            return [(request.place, dict(request.amounts)) for request in policy.requests if request.place in places]

        with recording_work_policy() as process_policy:
            await _run(bundle, inputs=inputs)
        expected = questions(policy=process_policy)
        assert {place for place, _amounts in expected} == places

        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())
        for _execution in range(2):
            run_policy = RecordingWorkPolicy(limits={})
            with recording_work_policy(limits=dict.fromkeys(places, 0)) as process_policy, scoped_run_work_policy(policy=run_policy):
                await _run(bundle, inputs=inputs)
            assert questions(policy=run_policy) == expected
            assert process_policy.requests == []

        with scoped_run_work_policy(policy=RecordingWorkPolicy(limits=dict.fromkeys(places, 0))), pytest.raises(PipelineExecutionError) as exc_info:
            await _run(bundle, inputs=inputs)
        assert REFUSAL.reason in str(exc_info.value)

    async def test_workflow_code_never_asks_the_policy_of_its_process(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())

        with recording_work_policy(limits=dict.fromkeys((WorkPlace.BRANCH_FAN_OUT, WorkPlace.LIVE_BRANCHES), 0)) as policy:
            await _run(_BATCH, inputs={"notes": _NOTES, "context": "kitchen"})

        assert policy.amounts_at(place=WorkPlace.BRANCH_FAN_OUT, measure=WorkMeasure.ITEMS) == []
        assert policy.amounts_at(place=WorkPlace.LIVE_BRANCHES, measure=WorkMeasure.ITEMS) == []
