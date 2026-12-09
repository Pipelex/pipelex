import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.repeated_values import RepeatedValuesLimits, repeated_values_limits_slot
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.graph.stuff_io_spec import GRAPH_VALUES_SLOT, GraphValuesMeter, make_stuff_io_spec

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
            make_stuff_io_spec(name=f"echo_{index}", stuff=stuff, include_data=True, graph_values=graph_values)

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            make_stuff_io_spec(
                name="echo_3", stuff=_make_shared_text_stuff(name="echo_3", text=shared_text), include_data=True, graph_values=graph_values
            )

        assert exc_info.value.problem_params() == {"slot": GRAPH_VALUES_SLOT, "unit": "characters", "limit": _SMALL_LIMITS.max_characters}

    def test_values_left_out_of_the_graph_are_not_measured(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_SMALL_LIMITS)
        shared_text = "x" * 400
        graph_values = GraphValuesMeter()

        for index in range(10):
            stuff = _make_shared_text_stuff(name=f"echo_{index}", text=shared_text)
            assert make_stuff_io_spec(name=f"echo_{index}", stuff=stuff, include_data=False, graph_values=graph_values).data is None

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
            make_stuff_io_spec(name="item", stuff=item_copy, include_data=True, graph_values=graph_values)
