from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.repeated_values import RepeatedValuesLimits, Repeats, RepeatsMeter, repeated_values_limits_slot
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.graph.stuff_io_spec import GRAPH_VALUES_SLOT
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func

_LIMITS = RepeatedValuesLimits(max_values=1_000_000, max_characters=2_000)
_TEXT_CHARACTERS = 500
_ITEM_COUNT = 8

_ECHO_PIPES = """
[concept.Echo]
description = "A copy of a text"

[concept.Echo.structure]
quote = { type = "text", description = "The text copied", required = true }

[pipe.echo]
type        = "PipeCompose"
description = "Copies the document into an Echo"
inputs      = { document = "Text" }
output      = "Echo"

[pipe.echo.construct]
quote = { from = "document.text" }
"""

_BATCH_BUNDLE = f"""
domain      = "graph_values"
description = "Each item's branch copies the document, then answers small"
main_pipe   = "answer_each"
{_ECHO_PIPES}
[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item"
inputs           = {{ items = "Text[]", document = "Text" }}
output           = "Text[]"
branch_pipe_code = "answer_one"
input_list_name  = "items"
input_item_name  = "item"

[pipe.answer_one]
type        = "PipeSequence"
description = "Copies the document, then answers the item"
inputs      = {{ item = "Text", document = "Text" }}
output      = "Text"
steps = [
  {{ pipe = "echo", result = "echoed" }},
  {{ pipe = "answer", result = "answer" }},
]

[pipe.answer]
type        = "PipeCompose"
description = "Answers the item"
inputs      = {{ item = "Text" }}
output      = "Text"
template    = "ok $item"
"""

_SEQUENCE_BUNDLE = f"""
domain      = "graph_values"
description = "Copies the document several times in a row"
main_pipe   = "copy_again"
{_ECHO_PIPES}
[pipe.copy_again]
type        = "PipeSequence"
description = "Copies the document several times"
inputs      = {{ document = "Text" }}
output      = "Echo"
steps = [
{"".join(f'  {{ pipe = "echo", result = "echoed_{index}" }},{chr(10)}' for index in range(_ITEM_COUNT))}]
"""

_ORDINARY_BUNDLE = """
domain      = "graph_values"
description = "Answers each item, reading the document in every branch"
main_pipe   = "answer_each"

[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item"
inputs           = { items = "Text[]", document = "Text" }
output           = "Text[]"
branch_pipe_code = "answer_one"
input_list_name  = "items"
input_item_name  = "item"

[pipe.answer_one]
type        = "PipeCompose"
description = "Answers the item with the document's length"
inputs      = { item = "Text", document = "Text" }
output      = "Text"
template    = "ok $item: {{ document.text|length }}"
"""

_WIDE_ITEM_COUNT = 40
_WIDE_ITEM_CHARACTERS = 200

_WIDE_BATCH_BUNDLE = """
domain      = "graph_values"
description = "Answers each of many long items"
main_pipe   = "answer_each"

[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item"
inputs           = { items = "Text[]" }
output           = "Text[]"
branch_pipe_code = "answer_one"
input_list_name  = "items"
input_item_name  = "item"

[pipe.answer_one]
type        = "PipeCompose"
description = "Answers the item at length"
inputs      = { item = "Text" }
output      = "Text"
template    = "ok {{ item.text }}"
"""

_LISTS_BATCH_BUNDLE = """
domain      = "graph_values"
description = "Writes each of many long items out several times, as a list"
main_pipe   = "answer_each"

[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item with a list"
inputs           = { items = "Text[]" }
output           = "Text[]"
branch_pipe_code = "answer_twice"
input_list_name  = "items"
input_item_name  = "item"

[pipe.answer_twice]
type          = "PipeFunc"
description   = "Answers the item at length, twice"
inputs        = { item = "Text" }
output        = "Text[]"
function_name = "tests.integration.pipelex.pipeline.graph_values.test_graph_values_repeats.graph_values_answer_twice"
"""

_PARALLEL_BUNDLE = f"""
domain      = "graph_values"
description = "Writes the document out at length in several branches, combined"
main_pipe   = "write_all"

[pipe.write_all]
type        = "PipeParallel"
description = "Writes the document in several branches"
inputs      = {{ document = "Text" }}
output      = "Composite"
branches = [
{"".join(f'  {{ pipe = "write", result = "written_{index}" }},{chr(10)}' for index in range(_ITEM_COUNT))}]

[pipe.write]
type        = "PipeCompose"
description = "Writes the document twice over"
inputs      = {{ document = "Text" }}
output      = "Text"
template    = "{{{{ document.text }}}}{{{{ document.text }}}}"
"""


@pipe_func()
def graph_values_answer_twice(working_memory: WorkingMemory) -> ListContent[TextContent]:
    item = working_memory.get_stuff_as_str(name="item")
    return ListContent[TextContent](items=[TextContent(text=f"first {item}"), TextContent(text=f"second {item}")])


def _inputs(*, with_items: bool) -> dict[str, Any]:
    inputs: dict[str, Any] = {"document": {"concept": "native.Text", "content": {"text": "x" * _TEXT_CHARACTERS}}}
    if with_items:
        inputs["items"] = {"concept": "native.Text", "content": [{"text": f"item {index}"} for index in range(_ITEM_COUNT)]}
    return inputs


def _runner(*, include_values: bool) -> PipelexMTHDSProtocol:
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=True, force_include_full_data=include_values
    )
    return PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=PipeRunMode.LIVE)


@pytest.mark.asyncio(loop_scope="class")
class TestGraphValuesRepeats:
    @pytest.mark.parametrize(
        ("bundle", "with_items"),
        [
            pytest.param(_BATCH_BUNDLE, True, id="batch-branches-drop-their-copies"),
            pytest.param(_SEQUENCE_BUNDLE, False, id="sequence-keeps-its-copies"),
        ],
    )
    async def test_a_run_whose_graph_values_repeat_past_the_limits_is_refused(self, mocker: MockerFixture, bundle: str, with_items: bool) -> None:
        """Each copy passes its own check; the graph writes every one out, so it is held to the limits for them together."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _runner(include_values=True).execute(mthds_contents=[bundle], inputs=_inputs(with_items=with_items))

        problem = exc_info.value.to_problem(view=ProblemView.OPERATOR)
        assert problem.code == PipelexErrorCode.DEPLOYMENT_REPEATED_VALUES_OVER_LIMIT
        refusal = exc_info.value.__cause__
        while refusal is not None and not isinstance(refusal, RepeatedValuesOverLimitError):
            refusal = refusal.__cause__
        assert isinstance(refusal, RepeatedValuesOverLimitError)
        assert refusal.slot == GRAPH_VALUES_SLOT
        assert refusal.unit == "characters"

    async def test_the_same_run_completes_when_its_graph_keeps_no_values(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)

        response = await _runner(include_values=False).execute(mthds_contents=[_BATCH_BUNDLE], inputs=_inputs(with_items=True))

        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        assert graph_spec.stuff_data == {}
        assert [item.text for item in response.pipe_output.main_stuff.as_list_of_fixed_content_type(item_type=TextContent).items] == [
            f"ok item {index}" for index in range(_ITEM_COUNT)
        ]

    async def test_an_ordinary_run_keeps_every_value_in_its_graph(self, mocker: MockerFixture) -> None:
        """A document every branch reads is one stuff, recorded once however many nodes read it."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)

        response = await _runner(include_values=True).execute(mthds_contents=[_ORDINARY_BUNDLE], inputs=_inputs(with_items=True))

        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        document_digest = response.pipe_output.working_memory.get_stuff("document").stuff_code
        assert document_digest in graph_spec.stuff_data
        item_digests = {item_spec.digest for node in graph_spec.nodes if node.pipe_code == "answer_one" for item_spec in node.node_io.outputs}
        assert len(item_digests) == _ITEM_COUNT
        assert item_digests <= set(graph_spec.stuff_data)
        answers = response.pipe_output.main_stuff.as_list_of_fixed_content_type(item_type=TextContent).items
        assert [answer.text for answer in answers] == [f"ok item {index}: {_TEXT_CHARACTERS}" for index in range(_ITEM_COUNT)]

    async def test_a_wide_batch_of_long_items_is_not_refused_for_its_items_or_its_list(self, mocker: MockerFixture) -> None:
        """Each item is written as part of the list and as its branch's input, and each answer as its own and in the list.

        The runtime writes each of them twice, never as often as a method copies them, so none counts as repeated.
        """
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)
        items = [f"{index:03d}" + "y" * (_WIDE_ITEM_CHARACTERS - 3) for index in range(_WIDE_ITEM_COUNT)]
        inputs: dict[str, Any] = {"items": {"concept": "native.Text", "content": [{"text": item} for item in items]}}

        response = await _runner(include_values=True).execute(mthds_contents=[_WIDE_BATCH_BUNDLE], inputs=inputs)

        answers = response.pipe_output.main_stuff.as_list_of_fixed_content_type(item_type=TextContent).items
        assert [answer.text for answer in answers] == [f"ok {item}" for item in items]

    async def test_a_wide_batch_of_long_lists_is_not_refused_for_the_list_joining_them(self, mocker: MockerFixture) -> None:
        """The joined list holds the items of its branches' lists, which the graph records already, so it repeats nothing.

        The count of values comes out even, neither above nor below: the gathering is told the items it holds rather than the branches'
        lists, which it does not hold and whose own sizes it never added.
        """
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)
        gathering_spy = mocker.spy(RepeatsMeter, "add_gathering")
        items = [f"{index:03d}" + "y" * (_WIDE_ITEM_CHARACTERS - 3) for index in range(_WIDE_ITEM_COUNT)]
        inputs: dict[str, Any] = {"items": {"concept": "native.Text", "content": [{"text": item} for item in items]}}

        response = await _runner(include_values=True).execute(mthds_contents=[_LISTS_BATCH_BUNDLE], inputs=inputs)

        answers = response.pipe_output.main_stuff.as_list_of_fixed_content_type(item_type=TextContent).items
        assert len(answers) == 2 * _WIDE_ITEM_COUNT
        assert gathering_spy.call_count == 1
        repeats = gathering_spy.spy_return
        assert isinstance(repeats, Repeats)
        assert repeats.values == 0

    async def test_a_parallel_combining_long_results_is_not_refused_for_its_combination(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)

        response = await _runner(include_values=True).execute(mthds_contents=[_PARALLEL_BUNDLE], inputs=_inputs(with_items=False))

        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        assert response.pipe_output.main_stuff.stuff_code in graph_spec.stuff_data
