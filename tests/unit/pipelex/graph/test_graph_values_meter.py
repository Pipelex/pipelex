import gc
import weakref

import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.repeated_values import RepeatedValuesLimits, repeated_values_limits_slot
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.graph.stuff_io_spec import GRAPH_VALUES_SLOT, GraphValuesMeter, make_stuff_io_spec
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.telemetry.workflow_execution import WorkflowExecutionProtocol

_SMALL_LIMITS = RepeatedValuesLimits(max_values=10_000, max_characters=500)


def _make_shared_text_stuff(*, name: str, text: str) -> Stuff:
    return StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
        content=ListContent[TextContent](items=[TextContent(text=text)]),
        name=name,
    )


def _make_list_stuff(*, name: str, contents: list[StuffContent]) -> Stuff:
    return StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
        content=ListContent[StuffContent](items=contents),
        name=name,
    )


class TestGraphValuesMeter:
    def test_distinct_stuffs_holding_one_text_are_refused_together_past_the_limits(self, mocker: MockerFixture) -> None:
        """Each copy repeats nothing alone; the graph, which writes every one of them out, repeats the text for each."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_SMALL_LIMITS)
        shared_text = "x" * 200
        graph_values = GraphValuesMeter()
        for index in range(3):
            stuff = _make_shared_text_stuff(name=f"echo_{index}", text=shared_text)
            make_stuff_io_spec(name=f"echo_{index}", stuff=stuff, include_data=True, is_output=True, graph_values=graph_values)

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            make_stuff_io_spec(
                name="echo_3",
                stuff=_make_shared_text_stuff(name="echo_3", text=shared_text),
                include_data=True,
                is_output=True,
                graph_values=graph_values,
            )

        assert exc_info.value.problem_params() == {"slot": GRAPH_VALUES_SLOT, "unit": "characters", "limit": _SMALL_LIMITS.max_characters}

    def test_values_left_out_of_the_graph_are_not_measured(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_SMALL_LIMITS)
        shared_text = "x" * 400
        graph_values = GraphValuesMeter()

        for index in range(10):
            stuff = _make_shared_text_stuff(name=f"echo_{index}", text=shared_text)
            assert make_stuff_io_spec(name=f"echo_{index}", stuff=stuff, include_data=False, is_output=True, graph_values=graph_values).data is None

    def test_a_gathering_of_recorded_results_repeats_none_of_them(self, mocker: MockerFixture) -> None:
        """A batch's list of its branches' results writes each one once more, which the graph does not count twice."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_SMALL_LIMITS)
        graph_values = GraphValuesMeter()
        results: list[StuffContent] = []
        for index in range(4):
            result = _make_shared_text_stuff(name=f"result_{index}", text=f"{index}" * 300)
            graph_values.admit(stuff=result)
            results.append(result.content)

        graph_values.admit_gathering(stuff=_make_list_stuff(name="results", contents=results), gathered=results)

    def test_a_value_holding_a_gathering_counts_all_it_writes(self, mocker: MockerFixture) -> None:
        """Copied with `from`, a gathering is written out whole again, every result it holds included."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_SMALL_LIMITS)
        graph_values = GraphValuesMeter()
        results: list[StuffContent] = []
        for index in range(4):
            result = _make_shared_text_stuff(name=f"result_{index}", text=f"{index}" * 300)
            graph_values.admit(stuff=result)
            results.append(result.content)
        gathering = _make_list_stuff(name="results", contents=results)
        graph_values.admit_gathering(stuff=gathering, gathered=results)

        with pytest.raises(RepeatedValuesOverLimitError):
            graph_values.admit(stuff=_make_list_stuff(name="copied_results", contents=[gathering.content]))

    def test_a_batch_item_copy_is_not_counted_again(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_SMALL_LIMITS)
        items = [TextContent(text=f"{index}" * 300) for index in range(4)]
        graph_values = GraphValuesMeter()
        graph_values.admit(stuff=_make_list_stuff(name="items", contents=list(items)))

        for index, item in enumerate(items):
            item_copy = StuffFactory.make_stuff(
                concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
                content=item.model_copy(deep=True),
                name=f"item_{index}",
            )
            graph_values.admit_copy(stuff=item_copy)
            make_stuff_io_spec(name="item", stuff=item_copy, include_data=True, is_output=True, graph_values=graph_values)

    def test_a_memory_put_back_again_and_again_holds_one_copy(self) -> None:
        """Each rollback replaces the values of the one before, which nothing keeps any longer."""
        memory = WorkingMemory(root={"text": _make_shared_text_stuff(name="text", text="kept")})
        graph_values = GraphValuesMeter()

        def roll_back() -> weakref.ref[StuffContent]:
            snapshot = memory.take_snapshot()
            graph_values.note_snapshot(memory=memory, snapshot=snapshot)
            memory.restore_snapshot(snapshot)
            return weakref.ref(memory.get_stuff("text").content)

        contents = [roll_back() for _ in range(3)]
        gc.collect()

        assert [content() is not None for content in contents] == [False, False, True]

    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    def test_a_value_is_written_until_a_node_records_it(self, run_mode: PipeRunMode) -> None:
        """An item built for a node that is never recorded leaves the value to the next one; a copy of the stuff is named by its digest."""
        graph_values = GraphValuesMeter(run_mode=run_mode)
        stuff = _make_shared_text_stuff(name="report", text="a report")

        for _ in range(2):
            io_spec = make_stuff_io_spec(name="report", stuff=stuff, include_data=True, is_output=False, graph_values=graph_values)
            assert io_spec.data is not None

        graph_values.confirm_written(digest=stuff.stuff_code, has_gaps=False)
        for reader_stuff in (stuff, stuff.model_copy(deep=True)):
            io_spec = make_stuff_io_spec(name="report", stuff=reader_stuff, include_data=True, is_output=False, graph_values=graph_values)
            assert io_spec.data is None
            assert io_spec.digest == stuff.stuff_code

    def test_a_dry_run_writes_an_output_again_when_its_content_is_not_the_last_written(self) -> None:
        """Two outcomes of a condition write one digest in turn; the nodes returning the last content name it alone."""
        graph_values = GraphValuesMeter(run_mode=PipeRunMode.DRY)
        first_outcome = _make_shared_text_stuff(name="answer", text="short")
        last_outcome = first_outcome.model_copy(update={"content": TextContent(text="long")})

        written: list[bool] = []
        for stuff in (first_outcome, first_outcome, last_outcome, last_outcome, first_outcome):
            io_spec = make_stuff_io_spec(name="answer", stuff=stuff, include_data=True, is_output=True, graph_values=graph_values)
            written.append(io_spec.data is not None)
            if io_spec.data is not None:
                graph_values.confirm_written(digest=stuff.stuff_code, has_gaps=False)

        assert written == [True, False, True, False, True]

    @pytest.mark.parametrize("is_output", [False, True])
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    def test_a_value_recorded_during_a_replay_is_written_once_more_after_it(
        self, mocker: MockerFixture, run_mode: PipeRunMode, is_output: bool
    ) -> None:
        """The events of a replay are not stored again, so the first node to record the value after the replay carries it."""
        workflow_execution = mocker.Mock(spec=WorkflowExecutionProtocol)
        mocker.patch("pipelex.graph.stuff_io_spec.get_workflow_execution", return_value=workflow_execution)
        graph_values = GraphValuesMeter(run_mode=run_mode)
        stuff = _make_shared_text_stuff(name="report", text="a report")

        written: list[bool] = []
        for is_replaying in (True, True, False, False):
            workflow_execution.is_replaying.return_value = is_replaying
            io_spec = make_stuff_io_spec(name="report", stuff=stuff, include_data=True, is_output=is_output, graph_values=graph_values)
            written.append(io_spec.data is not None)
            if io_spec.data is not None:
                graph_values.confirm_written(digest=stuff.stuff_code, has_gaps=False)

        assert written == [True, False, True, False]

    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    @pytest.mark.parametrize("is_replaying", [False, True])
    @pytest.mark.parametrize(
        ("is_read_with_gaps", "expected_written"),
        [
            ((False, False, True, True, False), (True, False, True, False, False)),
            ((True, False, True, False), (True, False, False, False)),
        ],
    )
    def test_a_list_with_gaps_counts_as_written_only_once_its_gaps_were(
        self,
        mocker: MockerFixture,
        run_mode: PipeRunMode,
        is_replaying: bool,
        is_read_with_gaps: tuple[bool, ...],
        expected_written: tuple[bool, ...],
    ) -> None:
        """A pipe reading a list as `X[]` is handed the items that exist, under the digest of the list with its gaps."""
        workflow_execution = mocker.Mock(spec=WorkflowExecutionProtocol)
        mocker.patch("pipelex.graph.stuff_io_spec.get_workflow_execution", return_value=workflow_execution)
        gap = GapContent(record=AbsenceRecord(variable_name="pages", kind=AbsenceKind.DECLARED_ABSENT, reason="Nothing to keep."))
        with_gaps = _make_list_stuff(name="pages", contents=[TextContent(text="one"), gap])
        without_gaps = with_gaps.model_copy(update={"content": ListContent[StuffContent](items=[TextContent(text="one")])})
        graph_values = GraphValuesMeter(run_mode=run_mode)

        def written_flags() -> tuple[bool, ...]:
            written: list[bool] = []
            for is_with_gaps in is_read_with_gaps:
                stuff = with_gaps if is_with_gaps else without_gaps
                io_spec = make_stuff_io_spec(name="pages", stuff=stuff, include_data=True, is_output=False, graph_values=graph_values)
                written.append(io_spec.data is not None)
                if io_spec.data is not None:
                    graph_values.confirm_written(digest=stuff.stuff_code, has_gaps=is_with_gaps)
            return tuple(written)

        workflow_execution.is_replaying.return_value = is_replaying
        assert written_flags() == expected_written
        if is_replaying:
            # The events of a replay are not stored again, so neither copy counts as written once it ends.
            workflow_execution.is_replaying.return_value = False
            assert written_flags() == expected_written
