"""A condition or a sequence declaring a list wraps the one value its pipe gives into a real list of one item.

Whatever reads the result finds a list: the run's output, the name the caller stores it under, a batch, a later step. The wrap
follows what the pipes declare, as the run resolves it, and never the value they return.
"""

from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import Field
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME, WorkingMemory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.graph.graph_analysis import GraphAnalysis
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipe_run.pipe_router_protocol import PipeRouterProtocol
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_class_registry, scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func
from pipelex.tracing.in_memory_event_log import InMemoryEventLog
from tests.integration.pipelex.pipeline.dry_run_condition.graph_reading import input_named, node_by_code, only_output

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

_MODULE = "tests.integration.pipelex.pipes.controller.test_single_value_fulfils_list"

# The pipes the controllers run. `split_words` gives a list and `shout` one value, neither needing a model.
_PIPES = f"""
domain = "one_item_lists"
description = "Controllers declaring a list over pipes that give one value"
main_pipe = "main"

[concept.Archive]
description = "The words kept of a sentence"

[concept.Archive.structure]
words = {{ type = "list", item_type = "concept", item_concept_ref = "native.Text", description = "The words kept", required = true }}

[pipe.split_words]
type = "PipeFunc"
description = "Splits a sentence into its words"
inputs = {{ sentence = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.one_item_split_words"

[pipe.shout]
type = "PipeCompose"
description = "Writes a sentence louder"
inputs = {{ sentence = "Text" }}
output = "Text"
template = "$sentence!"

[pipe.promise_one_word]
type = "PipeFunc"
description = "Promises one text, and returns a list of words"
inputs = {{ sentence = "Text" }}
output = "Text"
function_name = "{_MODULE}.one_item_break_its_promise"

[pipe.promise_words]
type = "PipeFunc"
description = "Promises a list of words, and returns one text"
inputs = {{ sentence = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.one_item_return_one_text"

[pipe.join_words]
type = "PipeFunc"
description = "Joins a list of words, and fails on anything else"
inputs = {{ words = "Text[]" }}
output = "Text"
function_name = "{_MODULE}.one_item_join_words"

[pipe.guess_word]
type = "PipeLLM"
description = "Guesses one word that could follow a sentence"
inputs = {{ sentence = "Text" }}
output = "Text"
prompt = "A word that could follow $sentence"

[pipe.guess_words]
type = "PipeLLM"
description = "Guesses words that could follow a sentence"
inputs = {{ sentence = "Text" }}
output = "Text[]"
prompt = "Words that could follow $sentence"

[pipe.route]
type = "PipeCondition"
description = "Splits the sentence, or keeps it whole and louder"
inputs = {{ sentence = "Text" }}
output = "Text[]"
expression_template = "{{% if ' ' in sentence.text %}}many{{% else %}}one{{% endif %}}"
outcomes = {{ many = "split_words", one = "shout" }}
default_outcome = "fail"

[pipe.route_to_one]
type = "PipeCondition"
description = "Always writes the sentence louder"
inputs = {{ sentence = "Text" }}
output = "Text"
expression = "'one'"
outcomes = {{ one = "shout" }}
default_outcome = "fail"

[pipe.route_through_a_condition]
type = "PipeCondition"
description = "Routes to a condition giving one value"
inputs = {{ sentence = "Text" }}
output = "Text[]"
expression = "'one'"
outcomes = {{ one = "route_to_one" }}
default_outcome = "fail"

[pipe.route_through_a_listing_condition]
type = "PipeCondition"
description = "Routes to a condition giving a list already"
inputs = {{ sentence = "Text" }}
output = "Text[]"
expression = "'list'"
outcomes = {{ list = "route" }}
default_outcome = "fail"

[pipe.shout_as_a_list]
type = "PipeSequence"
description = "Writes a sentence louder, as a list of one"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "shout", result = "loud" }},
]

[pipe.keep_as_a_list]
type = "PipeSequence"
description = "Keeps a sentence as a list of one"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ from = "sentence", result = "kept" }},
]

[pipe.guess_as_a_list]
type = "PipeSequence"
description = "Guesses one word, as a list of one"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "guess_word", result = "guess" }},
]
"""

# A concept whose Python class, registered by the test reading it, is itself a list.
_BASKET_PIPES = """
[concept.Basket]
description = "A basket of apples, whose Python class is itself a list"
structure = "OneItemBasket"

[pipe.fill_basket]
type = "PipeLLM"
description = "Fills one basket with apples"
inputs = { sentence = "Text" }
output = "Basket"
prompt = "Fill a basket after reading $sentence"

[pipe.main]
type = "PipeSequence"
description = "Fills one basket, as a list of baskets"
inputs = { sentence = "Text" }
output = "Basket[]"
steps = [
  { pipe = "fill_basket", result = "basket" },
]
"""

_MAIN = """
[pipe.main]
type = "PipeSequence"
description = "Runs the steps of a case"
inputs = {{ {inputs} }}
output = "{output}"
steps = [
  {steps}
]
"""

_ONE: "PipelineInputs" = {"sentence": "hello"}
_MANY: "PipelineInputs" = {"sentence": "hello there"}


def _bundle(*steps: str, output: str = "Text[]", inputs: str = 'sentence = "Text"') -> str:
    return _PIPES + _MAIN.format(steps=",\n  ".join(steps) + ",", output=output, inputs=inputs)


def _bundle_running(*, main_pipe: str) -> str:
    """The bundle with one of its own pipes as the main one, so that nothing runs above it."""
    return _PIPES.replace('main_pipe = "main"', f'main_pipe = "{main_pipe}"')


@pipe_func()
def one_item_split_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=word) for word in working_memory.get_stuff_as_str(name="sentence").split()])


@pipe_func()
def one_item_break_its_promise(working_memory: WorkingMemory) -> TextContent:
    # The annotation is what the load reads, and nothing holds the returned value to it.
    return cast("TextContent", one_item_split_words(working_memory))


@pipe_func()
def one_item_return_one_text(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return cast("ListContent[TextContent]", TextContent(text=working_memory.get_stuff_as_str(name="sentence")))


@pipe_func()
def one_item_join_words(working_memory: WorkingMemory) -> TextContent:
    words = working_memory.get_stuff_as_list(name="words", item_type=TextContent)
    return TextContent(text="|".join(word.require_text() for word in words.items))


class OneItemApple(StructuredContent):
    variety: str = Field(description="The variety of the apple")


class OneItemBasket(ListContent[OneItemApple]):
    """A structure class that is itself a list, which a class-backed concept may name: one basket is one value."""


@pytest.fixture
def basket_classes() -> Iterator[None]:
    get_class_registry().register_class(OneItemApple)
    get_class_registry().register_class(OneItemBasket)
    yield
    get_class_registry().unregister_class_by_name(OneItemBasket.__name__)
    get_class_registry().unregister_class_by_name(OneItemApple.__name__)


async def _run(*, bundle: str, inputs: "PipelineInputs", mode: PipeRunMode = PipeRunMode.LIVE) -> PipeOutput:
    response = await PipelexMTHDSProtocol(pipe_run_mode=mode).execute(mthds_contents=[bundle], inputs=inputs)
    return response.pipe_output


def _items(*, content: StuffContent) -> list[StuffContent]:
    assert isinstance(content, ListContent), f"a {type(content).__name__} stands where a list is declared"
    return cast("ListContent[StuffContent]", content).items


def _texts(*, content: StuffContent) -> list[str]:
    texts: list[str] = []
    for item in _items(content=content):
        assert isinstance(item, TextContent), f"an item of the list is a {type(item).__name__}, not a text"
        texts.append(item.require_text())
    return texts


@pytest.mark.asyncio(loop_scope="class")
class TestSingleValueFulfilsList:
    @pytest.mark.parametrize(
        ("main_pipe", "inputs", "expected_texts"),
        [
            pytest.param("route", _ONE, ["hello!"], id="a-condition-taking-the-single-outcome"),
            pytest.param("route", _MANY, ["hello", "there"], id="a-condition-taking-the-list-outcome"),
            pytest.param("route_through_a_condition", _ONE, ["hello!"], id="a-condition-over-a-condition-giving-one-value"),
            pytest.param("route_through_a_listing_condition", _ONE, ["hello!"], id="a-condition-over-a-condition-giving-a-list"),
            pytest.param("shout_as_a_list", _ONE, ["hello!"], id="a-sequence-ending-with-a-pipe"),
            pytest.param("keep_as_a_list", _ONE, ["hello"], id="a-sequence-ending-with-a-binding"),
        ],
    )
    async def test_the_main_pipe_gives_a_list(self, main_pipe: str, inputs: "PipelineInputs", expected_texts: list[str]) -> None:
        pipe_output = await _run(bundle=_bundle_running(main_pipe=main_pipe), inputs=inputs)

        assert _texts(content=pipe_output.main_stuff.content) == expected_texts

    @pytest.mark.parametrize("main_pipe", ["route", "route_through_a_condition", "shout_as_a_list", "keep_as_a_list", "guess_as_a_list"])
    async def test_a_dry_run_gives_a_list(self, main_pipe: str) -> None:
        pipe_output = await _run(bundle=_bundle_running(main_pipe=main_pipe), inputs=_ONE, mode=PipeRunMode.DRY)

        assert len(_texts(content=pipe_output.main_stuff.content)) == 1

    @pytest.mark.parametrize(
        ("called_pipe", "expected"),
        [("route", "hello!"), ("shout_as_a_list", "hello!"), ("keep_as_a_list", "hello"), ("route_through_a_condition", "hello!")],
    )
    async def test_the_caller_holds_the_list_under_its_result(self, called_pipe: str, expected: str) -> None:
        """The next step reads a list under the name, the name being the stuff itself and not an alias to the single value."""
        bundle = _bundle(f'{{ pipe = "{called_pipe}", result = "words" }}', '{ pipe = "join_words", result = "joined" }', output="Text")

        pipe_output = await _run(bundle=bundle, inputs=_ONE)

        assert pipe_output.main_stuff_as_str == expected
        memory = pipe_output.working_memory
        assert _texts(content=memory.root["words"].content) == [expected]
        assert memory.root["words"].stuff_name == "words"
        assert "words" not in memory.aliases

    async def test_the_last_step_keeps_its_own_single_value(self) -> None:
        """Only what leaves the sequence is the list: the last step's `result` holds the one value it was typed as."""
        pipe_output = await _run(bundle=_bundle('{ pipe = "shout_as_a_list", result = "words" }'), inputs=_ONE)

        memory = pipe_output.working_memory
        assert memory.root["loud"].as_text.require_text() == "hello!"
        assert _texts(content=memory.root["words"].content) == ["hello!"]
        assert memory.aliases[MAIN_STUFF_NAME] == "words"

    async def test_the_list_replaces_the_last_result_stored_under_the_caller_name(self) -> None:
        """The last step of the called sequence and the caller's step may store under one name, which then holds the list."""
        pipe_output = await _run(bundle=_bundle('{ pipe = "shout_as_a_list", result = "loud" }', '{ from = "loud", result = "again" }'), inputs=_ONE)

        assert _texts(content=pipe_output.working_memory.root["loud"].content) == ["hello!"]
        assert _texts(content=pipe_output.main_stuff.content) == ["hello!"]

    @pytest.mark.parametrize("called_pipe", ["route", "shout_as_a_list", "keep_as_a_list"])
    async def test_the_result_is_batched_over(self, called_pipe: str) -> None:
        bundle = _bundle(
            f'{{ pipe = "{called_pipe}", result = "words" }}',
            '{ pipe = "shout", batch_over = "words", batch_as = "sentence", result = "shouted" }',
        )

        pipe_output = await _run(bundle=bundle, inputs=_ONE)

        assert len(_texts(content=pipe_output.main_stuff.content)) == 1

    @pytest.mark.parametrize("mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_a_batch_over_such_a_controller_joins_its_lists(self, mode: PipeRunMode) -> None:
        bundle = _bundle('{ pipe = "route", batch_over = "sentences", batch_as = "sentence", result = "joined" }', inputs='sentences = "Text[]"')

        pipe_output = await _run(bundle=bundle, inputs={"sentences": ["one", "two three", "four"]}, mode=mode)

        texts = _texts(content=pipe_output.main_stuff.content)
        if mode.is_live:
            assert texts == ["one!", "two", "three", "four!"]

    async def test_a_parallel_branch_gives_the_list(self) -> None:
        bundle = (
            _bundle_running(main_pipe="archive")
            + """
[pipe.archive]
type = "PipeParallel"
description = "Keeps the words of a sentence"
inputs = { sentence = "Text" }
output = "Archive"
branches = [
  { pipe = "shout_as_a_list", result = "words" },
]
"""
        )

        pipe_output = await _run(bundle=bundle, inputs=_ONE)

        assert pipe_output.main_stuff.content.model_dump()["words"] == [{"text": "hello!"}]

    async def test_the_caller_stuff_code_goes_to_the_list(self, mocker: MockerFixture) -> None:
        """A batch gives its branch the code of the result, which is the list, and not the item, which has a code of its own."""
        spy = mocker.spy(PipeRouterProtocol, "run_batch_branch")
        bundle = _bundle(
            '{ pipe = "guess_as_a_list", batch_over = "sentences", batch_as = "sentence", result = "joined" }', inputs='sentences = "Text[]"'
        )

        await _run(bundle=bundle, inputs={"sentences": ["one", "two"]}, mode=PipeRunMode.DRY)

        branch_outputs = [cast("PipeOutput", branch_output) for branch_output in spy.spy_return_list]
        assert len(branch_outputs) == 2
        for branch_output in branch_outputs:
            list_stuff = branch_output.main_stuff
            assert "-branch-" in list_stuff.stuff_code
            item_stuff = branch_output.working_memory.root["guess"]
            assert item_stuff.stuff_code != list_stuff.stuff_code
            assert "-branch-" not in item_stuff.stuff_code

    @pytest.mark.parametrize("step_option", ["nb_output = 1", "multiple_output = false"])
    async def test_a_last_step_asking_for_one_value_is_wrapped(self, step_option: str) -> None:
        bundle = _bundle(f'{{ pipe = "guess_words", result = "guess", {step_option} }}')

        pipe_output = await _run(bundle=bundle, inputs=_ONE, mode=PipeRunMode.DRY)

        assert len(_texts(content=pipe_output.main_stuff.content)) == 1
        assert pipe_output.working_memory.aliases.get(MAIN_STUFF_NAME) != "guess"
        assert isinstance(pipe_output.working_memory.root["guess"].content, TextContent)

    @pytest.mark.parametrize(
        ("called_pipe", "step_option", "nb_items"),
        [
            pytest.param("guess_as_a_list", "nb_output = 3", 3, id="a-sequence-asked-for-a-count"),
            pytest.param("guess_as_a_list", "multiple_output = true", 1, id="a-sequence-asked-for-several"),
            pytest.param("guess_word", "nb_output = 3", 3, id="a-pipe-asked-for-a-count"),
        ],
    )
    async def test_a_value_asked_for_as_a_list_is_not_wrapped_again(self, called_pipe: str, step_option: str, nb_items: int) -> None:
        """A count reaches the pipe, declared single, which honours it: its list is the result, never a list of it. Several
        outputs ask nothing new of a sequence declaring a list, so its pipe is asked for nothing and its one value is wrapped once.
        """
        bundle = _bundle(f'{{ pipe = "{called_pipe}", result = "words", {step_option} }}')

        pipe_output = await _run(bundle=bundle, inputs=_ONE, mode=PipeRunMode.DRY)

        texts = _texts(content=pipe_output.main_stuff.content)
        assert len(texts) == nb_items

    @pytest.mark.parametrize("called_pipe", ["shout_as_a_list", "keep_as_a_list", "route"])
    async def test_a_pipe_that_cannot_give_several_still_gives_a_list(self, called_pipe: str) -> None:
        """A `PipeCompose` or a binding gives one value whatever the caller asks for, and the caller still reads a list."""
        pipe_output = await _run(bundle=_bundle(f'{{ pipe = "{called_pipe}", result = "words", multiple_output = true }}'), inputs=_ONE)

        assert len(_texts(content=pipe_output.main_stuff.content)) == 1

    @pytest.mark.parametrize("called_pipe", ["shout_as_a_list", "keep_as_a_list", "route"])
    @pytest.mark.parametrize("output", ["Text", "Text[]"])
    async def test_a_controller_asked_for_one_value_wraps_nothing(self, called_pipe: str, output: str) -> None:
        """The count makes the called controller single, so only the caller, when it declares a list, wraps the value."""
        pipe_output = await _run(bundle=_bundle(f'{{ pipe = "{called_pipe}", result = "words", nb_output = 1 }}', output=output), inputs=_ONE)

        assert isinstance(pipe_output.working_memory.root["words"].content, TextContent)
        if output == "Text":
            assert isinstance(pipe_output.main_stuff.content, TextContent)
        else:
            assert len(_texts(content=pipe_output.main_stuff.content)) == 1

    @pytest.mark.usefixtures("basket_classes")
    async def test_one_value_of_a_class_that_is_a_list_is_one_item(self) -> None:
        """One `Basket` is one value, though its content is a list of apples, so it is wrapped rather than taken for the list."""
        pipe_output = await _run(bundle=_PIPES + _BASKET_PIPES, inputs=_ONE, mode=PipeRunMode.DRY)

        items = _items(content=pipe_output.main_stuff.content)
        assert [type(item).__name__ for item in items] == [OneItemBasket.__name__]

    async def test_a_lifted_outcome_giving_a_list_stays_the_empty_list(self) -> None:
        """An outcome declared as a list and skipped gives the empty list, which nothing wraps."""
        bundle = (
            _bundle_running(main_pipe="route_maybe")
            + """
[pipe.route_maybe]
type = "PipeCondition"
description = "Splits a sentence that may be missing"
inputs = { sentence = "Text?" }
output = "Text[]"
expression = "'split'"
outcomes = { split = "split_words" }
default_outcome = "fail"
"""
        )

        pipe_output = await _run(bundle=bundle, inputs={})

        assert _items(content=pipe_output.main_stuff.content) == []


@pytest.mark.asyncio(loop_scope="class")
class TestSingleValueFulfilsListRefusals:
    @pytest.mark.parametrize(
        ("bundle", "path"),
        [
            pytest.param(_bundle('{ pipe = "promise_one_word", result = "word" }'), ["main", "promise_one_word"], id="a-sequence"),
            pytest.param(
                _bundle_running(main_pipe="route_to_the_broken_promise")
                + """
[pipe.route_to_the_broken_promise]
type = "PipeCondition"
description = "Routes to the pipe breaking its promise"
inputs = { sentence = "Text" }
output = "Text[]"
expression = "'one'"
outcomes = { one = "promise_one_word" }
default_outcome = "fail"
""",
                ["route_to_the_broken_promise", "promise_one_word"],
                id="a-condition",
            ),
        ],
    )
    async def test_a_pipe_declared_single_returning_a_list_fails_the_run(self, bundle: str, path: list[str]) -> None:
        """The list is neither wrapped into a list of lists nor let through: the failure names the pipe that broke its declaration."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run(bundle=bundle, inputs=_MANY)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": "promise_one_word", "output": "output", "declared": "single", "produced": "list"}
        assert problem.location is not None
        assert problem.location.pipe == "promise_one_word"
        assert problem.location.path == path

    async def test_a_pipe_asked_for_one_value_returning_a_list_fails_the_run(self) -> None:
        """The step's count is part of the declaration: a function ignores it, and the message says which count to remove."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run(bundle=_bundle('{ pipe = "split_words", result = "words", nb_output = 1 }'), inputs=_MANY)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": "split_words", "output": "output", "declared": "single", "produced": "list"}
        assert "Remove `nb_output` or `multiple_output` from the step asking for it" in str(exc_info.value.__cause__)

    async def test_a_pipe_declared_as_a_list_returning_one_value_is_not_wrapped(self) -> None:
        """Wrapping follows the declaration, so it never hides a pipe that promised a list and returned one value."""
        pipe_output = await _run(bundle=_bundle('{ pipe = "promise_words", result = "words" }'), inputs=_ONE)

        assert isinstance(pipe_output.main_stuff.content, TextContent)


@pytest.mark.asyncio(loop_scope="class")
class TestSingleValueFulfilsListGraph:
    async def _graphs(self, *, mocker: MockerFixture, bundle: str, inputs: "PipelineInputs", mode: PipeRunMode) -> tuple[PipeOutput, list[GraphSpec]]:
        """The run's output, and its graph as the event-replay assembler and as the in-process tracer built it."""
        teardown_spy = mocker.spy(GraphTracer, "teardown")
        execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True)
        runner = PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=mode)
        with scoped_event_log(InMemoryEventLog()):
            response = await runner.execute(mthds_contents=[bundle], inputs=inputs)
        assembled_graph = response.pipe_output.graph_spec
        assert assembled_graph is not None
        traced_graphs = [graph for graph in teardown_spy.spy_return_list if isinstance(graph, GraphSpec)]
        assert len(traced_graphs) == 1
        return response.pipe_output, [assembled_graph, traced_graphs[0]]

    @pytest.mark.parametrize(("called_pipe", "item_producer"), [("route", "shout"), ("shout_as_a_list", "shout"), ("keep_as_a_list", None)])
    @pytest.mark.parametrize("mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_the_reader_is_drawn_after_the_list_and_the_list_after_the_item(
        self, mocker: MockerFixture, called_pipe: str, item_producer: str | None, mode: PipeRunMode
    ) -> None:
        """The controller is the list's producer, the edge between them leaves the item, and the reader reads the list."""
        bundle = _bundle(f'{{ pipe = "{called_pipe}", result = "words" }}', '{ pipe = "join_words", result = "joined" }', output="Text")

        pipe_output, graphs = await self._graphs(mocker=mocker, bundle=bundle, inputs=_ONE, mode=mode)

        for graph in graphs:
            controller = node_by_code(graph, called_pipe)
            list_spec = only_output(controller)
            assert list_spec.digest == pipe_output.working_memory.root["words"].stuff_code
            assert list_spec.multiplicity is True
            reader = node_by_code(graph, "join_words")
            assert input_named(reader, "words").digest == list_spec.digest
            wrap_edges = [edge for edge in graph.edges if edge.kind.is_batch_aggregate and edge.target_stuff_digest == list_spec.digest]
            assert wrap_edges, "nothing links the item to the list"
            assert {edge.target for edge in wrap_edges} == {controller.node_id}
            if item_producer is not None:
                item_digest = only_output(node_by_code(graph, item_producer)).digest
                assert item_digest != list_spec.digest
                assert item_digest in {edge.source_stuff_digest for edge in wrap_edges}
            data_edges = [edge for edge in graph.edges if edge.kind.is_data and edge.target == reader.node_id]
            assert data_edges, "nothing is drawn before the reader"
            assert list_spec.digest in GraphAnalysis.from_graphspec(graph).stuff_registry

    async def test_a_dry_run_shows_the_condition_result_as_one_list(self, mocker: MockerFixture) -> None:
        """Every outcome runs, and the wrapped one's list is the same stuff as the other's, so the result has one typing."""
        bundle = _bundle('{ pipe = "route", result = "words" }', '{ pipe = "join_words", result = "joined" }', output="Text")

        _, graphs = await self._graphs(mocker=mocker, bundle=bundle, inputs=_ONE, mode=PipeRunMode.DRY)

        for graph in graphs:
            list_digest = only_output(node_by_code(graph, "route")).digest
            assert only_output(node_by_code(graph, "split_words")).digest == list_digest
            digests = {spec.digest for node in graph.nodes for spec in [*node.node_io.outputs, *node.node_io.inputs]}
            for edge in graph.edges:
                for digest in (edge.source_stuff_digest, edge.target_stuff_digest):
                    assert digest is None or digest in digests, f"the edge {edge} names a stuff no node holds"

    @pytest.mark.parametrize("is_main_pipe", [True, False], ids=["the-main-pipe", "inside-a-sequence"])
    async def test_a_dry_run_draws_the_list_inside_the_condition_making_it(self, mocker: MockerFixture, is_main_pipe: bool) -> None:
        """One outcome gives the list and the condition makes it of the other's value, so the condition is itself a writer of it.

        The condition then owns the stuff, whose label is its declaration, `Anything[]`, and not the one outcome's that wrote it.
        """
        mixed_condition = """
[pipe.count_words]
type = "PipeLLM"
description = "Counts the words of a sentence"
inputs = { sentence = "Text" }
output = "Number"
prompt = "Count the words of $sentence"

[pipe.split_or_count]
type = "PipeCondition"
description = "Splits a sentence, or counts its words"
inputs = { sentence = "Text" }
output = "Anything[]"
expression = "'split'"
outcomes = { split = "split_words", count = "count_words" }
default_outcome = "fail"
"""
        bundle = (
            _bundle_running(main_pipe="split_or_count")
            if is_main_pipe
            else _bundle('{ pipe = "split_or_count", result = "findings" }', output="Anything[]")
        ) + mixed_condition

        _, graphs = await self._graphs(mocker=mocker, bundle=bundle, inputs=_ONE, mode=PipeRunMode.DRY)

        for graph in graphs:
            condition_node = node_by_code(graph, "split_or_count")
            list_digest = only_output(condition_node).digest
            assert list_digest is not None
            analysis = GraphAnalysis.from_graphspec(graph)
            assert analysis.shared_stuff_controllers == {list_digest: condition_node.node_id}
            stuff_info = analysis.get_stuff_info(list_digest)
            assert stuff_info is not None
            assert stuff_info.concept_label == "Anything[]"

    async def test_lists_sharing_the_code_of_a_batch_branch_each_lead_from_their_own_item(self, mocker: MockerFixture) -> None:
        """Under a batch, every outcome of a dry-run condition makes its list under the branch's code, so the code alone does not
        say which controller made which list: each edge ends at the sequence that wrapped the item it leaves.
        """
        bundle = (
            _bundle('{ pipe = "route_to_lists", batch_over = "sentences", batch_as = "sentence", result = "joined" }', inputs='sentences = "Text[]"')
            + """
[pipe.route_to_lists]
type = "PipeCondition"
description = "Routes to one sequence or another, each giving a list of one"
inputs = { sentence = "Text" }
output = "Text[]"
expression = "'loud'"
outcomes = { loud = "shout_as_a_list", guessed = "guess_as_a_list" }
default_outcome = "fail"
"""
        )

        _, graphs = await self._graphs(mocker=mocker, bundle=bundle, inputs={"sentences": ["hello"]}, mode=PipeRunMode.DRY)

        for graph in graphs:
            for item_producer, controller in (("shout", "shout_as_a_list"), ("guess_word", "guess_as_a_list")):
                producer_node = node_by_code(graph, item_producer)
                wrap_edges = [edge for edge in graph.edges if edge.kind.is_batch_aggregate and edge.source == producer_node.node_id]
                assert [edge.target for edge in wrap_edges] == [node_by_code(graph, controller).node_id]
