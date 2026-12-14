"""A batch over a pipe that outputs a list joins its branches' lists into one, in branch order.

The three forms of batch, a `PipeBatch`, a sequence step's `batch_over` and a parallel branch's, share one code path, and the
result of each is one flat list, the type the static checks already give it. Whether a branch's result is joined follows the
output its pipe declares, never the value it returns.
"""

from typing import TYPE_CHECKING, cast

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeRunError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func
from pipelex.tracing.in_memory_event_log import InMemoryEventLog

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

_MODULE = "tests.integration.pipelex.pipes.controller.pipe_batch.test_pipe_batch_flat_result"

# The pipes a case batches: `split_words` gives one list per sentence, and the others give it in another shape.
_BRANCH_PIPES = f"""
domain = "flat_batches"
description = "Batches over pipes that each give a list"
main_pipe = "main"

[pipe.split_words]
type = "PipeFunc"
description = "Splits a sentence into its words"
inputs = {{ sentence = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.flat_batch_split_words"

[pipe.guess_three_words]
type = "PipeLLM"
description = "Guesses three words that could follow a sentence"
inputs = {{ sentence = "Text" }}
output = "Text[3]"
prompt = "Three words that could follow $sentence"

[pipe.guess_one_word]
type = "PipeLLM"
description = "Guesses a word that could follow a sentence"
inputs = {{ sentence = "Text" }}
output = "Text"
prompt = "A word that could follow $sentence"

[pipe.shout_word]
type = "PipeCompose"
description = "Writes a word louder"
inputs = {{ word = "Text" }}
output = "Text"
template = "$word!"

[pipe.split_and_shout]
type = "PipeSequence"
description = "Splits a sentence into its words, then writes each one louder"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "split_words", result = "words" }},
  {{ pipe = "shout_word", batch_over = "words", batch_as = "word", result = "shouted" }},
]

[pipe.split_into_anything]
type = "PipeSequence"
description = "Splits a sentence into its words, declaring one value whatever it is"
inputs = {{ sentence = "Text" }}
output = "Anything"
steps = [
  {{ pipe = "split_words_as_one_value", result = "words" }},
]

[pipe.split_words_as_one_value]
type = "PipeCondition"
description = "Splits a sentence into its words, declaring one value whatever it is"
inputs = {{ sentence = "Text" }}
output = "Anything"
expression = "'split'"
default_outcome = "fail"

[pipe.split_words_as_one_value.outcomes]
split = "split_words"

[pipe.promise_words]
type = "PipeFunc"
description = "Promises a list of words, and returns one text"
inputs = {{ sentence = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.flat_batch_break_its_promise"

[pipe.route_to_one_word]
type = "PipeCondition"
description = "Declares a list, and routes to a pipe giving one text"
inputs = {{ sentence = "Text" }}
output = "Text[]"
expression = "'one'"
default_outcome = "fail"

[pipe.route_to_one_word.outcomes]
one = "guess_one_word"
"""

_PIPE_BATCH_MAIN = """
[pipe.main]
type = "PipeBatch"
description = "Runs a pipe on each sentence"
inputs = {{ sentences = "Text[]" }}
output = "{output}"
branch_pipe_code = "{branch}"
input_list_name = "sentences"
input_item_name = "sentence"
"""

_SEQUENCE_MAIN = """
[pipe.main]
type = "PipeSequence"
description = "Runs a pipe on each sentence"
inputs = {{ sentences = "Text[]" }}
output = "{output}"
steps = [
  {{ pipe = "{branch}", batch_over = "sentences", batch_as = "sentence", result = "joined"{step_options} }},
]
"""

_PARALLEL_MAIN = """
[pipe.main]
type = "PipeSequence"
description = "Runs a pipe on each sentence, in a branch of a parallel"
inputs = {{ sentences = "Text[]" }}
output = "{output}"
steps = [
  {{ pipe = "fan_out", result = "combined" }},
  {{ from = "joined", result = "kept" }},
]

[pipe.fan_out]
type = "PipeParallel"
description = "Runs a pipe on each sentence, beside nothing else"
inputs = {{ sentences = "Text[]" }}
output = "Composite"
add_each_output = true
branches = [
  {{ pipe = "{branch}", batch_over = "sentences", batch_as = "sentence", result = "joined" }},
]
"""

_SENTENCES: "PipelineInputs" = {"sentences": ["one two", "three", "four five six"]}
_WORDS = ["one", "two", "three", "four", "five", "six"]


def _bundle(*, main: str, branch: str, output: str = "Text[]", step_options: str = "") -> str:
    return _BRANCH_PIPES + main.format(branch=branch, output=output, step_options=step_options)


@pipe_func()
def flat_batch_split_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=word) for word in working_memory.get_stuff_as_str(name="sentence").split()])


@pipe_func()
def flat_batch_break_its_promise(working_memory: WorkingMemory) -> ListContent[TextContent]:
    the_text = TextContent(text=working_memory.get_stuff_as_str(name="sentence"))
    # The annotation is what the load reads, and nothing holds the returned value to it.
    return cast("ListContent[TextContent]", the_text)


def _main_items(*, content: StuffContent) -> list[StuffContent]:
    assert isinstance(content, ListContent)
    return cast("ListContent[StuffContent]", content).items


async def _run_items(*, bundle: str, mode: PipeRunMode, inputs: "PipelineInputs | None" = None) -> list[StuffContent]:
    """The items of the list a bundle's main pipe returns."""
    response = await PipelexMTHDSProtocol(pipe_run_mode=mode).execute(
        mthds_contents=[bundle], inputs=inputs if inputs is not None else dict(_SENTENCES)
    )
    return _main_items(content=response.pipe_output.main_stuff.content)


def _texts(*, items: list[StuffContent]) -> list[str]:
    texts: list[str] = []
    for item in items:
        assert isinstance(item, TextContent), f"an item of the batch's result is a {type(item).__name__}, not a text"
        texts.append(item.require_text())
    return texts


@pytest.mark.asyncio(loop_scope="class")
class TestPipeBatchFlatResult:
    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_bundle(main=_PIPE_BATCH_MAIN, branch="split_words"), id="a-pipe-batch"),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="split_words"), id="a-sequence-step"),
            pytest.param(_bundle(main=_PARALLEL_MAIN, branch="split_words"), id="a-parallel-branch"),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="guess_three_words"), id="a-fixed-count"),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="split_words", step_options=", nb_output = 2"), id="nb-output-beside-batch-over"),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="split_and_shout"), id="a-batched-sequence-ending-in-a-batch"),
        ],
    )
    async def test_a_dry_run_stores_one_flat_list(self, bundle: str) -> None:
        """Every item of the result is an item of the concept the batch's result is typed as, never a list of them."""
        items = await _run_items(bundle=bundle, mode=PipeRunMode.DRY)

        assert len(items) >= len(cast("list[str]", _SENTENCES["sentences"]))
        _texts(items=items)

    @pytest.mark.parametrize(
        ("bundle", "expected_texts"),
        [
            pytest.param(_bundle(main=_PIPE_BATCH_MAIN, branch="split_words"), _WORDS, id="a-pipe-batch"),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="split_words"), _WORDS, id="a-sequence-step"),
            pytest.param(_bundle(main=_PARALLEL_MAIN, branch="split_words"), _WORDS, id="a-parallel-branch"),
            pytest.param(
                _bundle(main=_SEQUENCE_MAIN, branch="split_and_shout"), [f"{word}!" for word in _WORDS], id="a-batched-sequence-ending-in-a-batch"
            ),
        ],
    )
    async def test_a_live_run_joins_the_lists_in_branch_order(self, bundle: str, expected_texts: list[str]) -> None:
        items = await _run_items(bundle=bundle, mode=PipeRunMode.LIVE)

        assert _texts(items=items) == expected_texts

    async def test_an_empty_branch_list_adds_nothing(self) -> None:
        items = await _run_items(
            bundle=_bundle(main=_SEQUENCE_MAIN, branch="split_words"), mode=PipeRunMode.LIVE, inputs={"sentences": ["one two", " ", "three"]}
        )

        assert _texts(items=items) == ["one", "two", "three"]

    async def test_branches_that_all_give_an_empty_list_give_an_empty_list(self) -> None:
        items = await _run_items(bundle=_bundle(main=_SEQUENCE_MAIN, branch="split_words"), mode=PipeRunMode.LIVE, inputs={"sentences": [" ", " "]})

        assert items == []

    @pytest.mark.parametrize("branch", ["split_words_as_one_value", "split_into_anything"])
    async def test_a_pipe_declaring_one_value_gives_one_item_whatever_it_returns(self, branch: str) -> None:
        """Joining follows the declaration: a pipe declaring one `Anything` contributes one item, also when its value is a list."""
        items = await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch=branch, output="Anything[]"), mode=PipeRunMode.LIVE)

        assert [_texts(items=_main_items(content=item)) for item in items] == [["one", "two"], ["three"], ["four", "five", "six"]]

    @pytest.mark.parametrize(
        ("branch", "mode"),
        [
            pytest.param("promise_words", PipeRunMode.LIVE, id="a-function-returning-one-value"),
            pytest.param("route_to_one_word", PipeRunMode.DRY, id="a-condition-whose-outcome-gives-one-value"),
        ],
    )
    async def test_a_branch_declaring_a_list_and_returning_one_value_fails_the_run(self, branch: str, mode: PipeRunMode) -> None:
        """The batch fails rather than storing a value its type denies, and names the branch and what it declares."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch=branch), mode=mode)

        cause: BaseException | None = exc_info.value
        while cause is not None and not isinstance(cause, PipeRunError):
            cause = cause.__cause__
        assert isinstance(cause, PipeRunError)
        assert cause.pipe_code == branch
        assert (
            f"Batched pipe '{branch}' declares its output as 'Text[]', a list, but its run on item 1 of 'sentences' returned a single value"
            in str(cause)
        )
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": branch, "output": "Text", "declared": "list", "produced": "single"}

    async def test_the_graph_keeps_one_aggregation_edge_per_branch(self, mocker: MockerFixture) -> None:
        """Each edge leaves the branch whose list was joined, on the in-process tracer and on the event-replay assembler.

        The edge comes from the branch's own result, which still holds its list, so the graph shows which branch the items came
        from, an empty one included.
        """
        teardown_spy = mocker.spy(GraphTracer, "teardown")
        execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True)
        runner = PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=PipeRunMode.LIVE)
        with scoped_event_log(InMemoryEventLog()):
            response = await runner.execute(
                mthds_contents=[_bundle(main=_PIPE_BATCH_MAIN, branch="split_words")], inputs={"sentences": ["one two", " ", "three"]}
            )
        assembled_graph = response.pipe_output.graph_spec
        assert assembled_graph is not None
        traced_graphs = [graph for graph in teardown_spy.spy_return_list if isinstance(graph, GraphSpec)]
        assert len(traced_graphs) == 1

        for graph in (assembled_graph, traced_graphs[0]):
            batch_nodes = [node for node in graph.nodes if node.pipe_code == "main"]
            branch_nodes = [node for node in graph.nodes if node.pipe_code == "split_words"]
            assert len(batch_nodes) == 1
            assert len(branch_nodes) == 3
            aggregate_edges = [edge for edge in graph.edges if edge.kind.is_batch_aggregate]
            assert [edge.label for edge in aggregate_edges] == ["[0]", "[1]", "[2]"]
            assert {edge.source for edge in aggregate_edges} == {node.node_id for node in branch_nodes}
            assert {edge.target for edge in aggregate_edges} == {batch_nodes[0].node_id}
            assert {edge.target_stuff_digest for edge in aggregate_edges} == {response.pipe_output.main_stuff.stuff_code}
            assert {edge.source_stuff_digest for edge in aggregate_edges} == {
                output.digest for node in branch_nodes for output in node.node_io.outputs
            }
