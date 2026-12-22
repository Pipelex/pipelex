"""A batch over a pipe that outputs a list joins its branches' lists into one, in branch order.

The three forms of batch, a `PipeBatch`, a sequence step's `batch_over` and a parallel branch's, share one code path, and the
result of each is one flat list, the type the static checks already give it. Whether a branch's result is joined follows the
output its pipe declares, never the value it returns.
"""

from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import Field
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeRunError
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_router_protocol import PipeRouterProtocol
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_class_registry, scoped_event_log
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

[pipe.search_sentence]
type = "PipeSearch"
description = "Declares a list of results, and gives the one result a search gives"
inputs = {{ sentence = "Text" }}
output = "SearchResult[]"
prompt = "What is said of $sentence"

[pipe.promise_one_word]
type = "PipeFunc"
description = "Promises one text, and returns a list of words"
inputs = {{ sentence = "Text" }}
output = "Text"
function_name = "{_MODULE}.flat_batch_return_a_list"

[pipe.shout_word_of_group]
type = "PipeCompose"
description = "Writes a word beside the sentence it goes with"
inputs = {{ word = "Text", sentence = "Text" }}
output = "Text"
template = "$sentence/$word"

[pipe.shout_words_of_group]
type = "PipeBatch"
description = "Writes each word beside the sentence it goes with"
inputs = {{ words = "Text[]", sentence = "Text" }}
output = "Text[]"
branch_pipe_code = "shout_word_of_group"
input_list_name = "words"
input_item_name = "word"

[pipe.shout_words_through_a_sequence]
type = "PipeSequence"
description = "Runs the batch of the words as its only step"
inputs = {{ words = "Text[]", sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "shout_words_of_group", result = "shouted" }},
]
"""

# A concept whose Python class, registered by the test reading it, is itself a list.
_BASKET_PIPES = """
[concept.Basket]
description = "A basket of apples, whose Python class is itself a list"
structure = "FlatBatchBasket"

[pipe.fill_basket]
type = "PipeLLM"
description = "Fills one basket with apples"
inputs = { sentence = "Text" }
output = "Basket"
prompt = "Fill a basket after reading $sentence"

[concept.OtherBasket]
description = "A basket of apples of another class, equivalent to the first"
structure = "FlatBatchOtherBasket"

[pipe.fill_other_basket]
type = "PipeLLM"
description = "Fills one basket of the other class with apples"
inputs = { sentence = "Text" }
output = "OtherBasket"
prompt = "Fill a basket after reading $sentence"

[pipe.pass_other_basket]
type = "PipeSequence"
description = "Declares one basket, and passes on one of the other class"
inputs = { sentence = "Text" }
output = "Basket"
steps = [
  { pipe = "fill_other_basket", result = "basket" },
]

[pipe.fill_baskets]
type = "PipeFunc"
description = "Fills several baskets with apples, or a single one, as the sentence says"
inputs = { sentence = "Text" }
output = "Basket[]"
function_name = "tests.integration.pipelex.pipes.controller.pipe_batch.test_pipe_batch_flat_result.flat_batch_fill_baskets"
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

# A step batching a pipe that is, or ends in, a declared `PipeBatch` over a list of its own.
_NESTED_BATCH_MAIN = """
[pipe.main]
type = "PipeSequence"
description = "Runs a batch on each sentence"
inputs = {{ {inputs} }}
output = "Text[]"
steps = [
  {{ pipe = "{branch}", batch_over = "{batch_over}", batch_as = "sentence", result = "joined" }},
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
_RAISING = "raise"
_ONE_BASKET = "one basket"
_WORDS = ["one", "two", "three", "four", "five", "six"]


def _bundle(*, main: str, branch: str, output: str = "Text[]", step_options: str = "") -> str:
    return _BRANCH_PIPES + main.format(branch=branch, output=output, step_options=step_options)


@pipe_func()
def flat_batch_split_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=word) for word in working_memory.get_stuff_as_str(name="sentence").split()])


@pipe_func()
def flat_batch_break_its_promise(working_memory: WorkingMemory) -> ListContent[TextContent]:
    the_text = TextContent(text=working_memory.get_stuff_as_str(name="sentence"))
    if the_text.text == _RAISING:
        msg = "This sentence makes the function raise"
        raise ValueError(msg)
    # The annotation is what the load reads, and nothing holds the returned value to it.
    return cast("ListContent[TextContent]", the_text)


@pipe_func()
def flat_batch_return_a_list(working_memory: WorkingMemory) -> TextContent:
    the_words = flat_batch_split_words(working_memory)
    # As above, the other way round: the annotation says one text.
    return cast("TextContent", the_words)


class FlatBatchApple(StructuredContent):
    variety: str = Field(description="The variety of the apple")


class FlatBatchBasket(ListContent[FlatBatchApple]):
    """A structure class that is itself a list, which a class-backed concept may name: one basket is one value."""


class FlatBatchOtherBasket(ListContent[FlatBatchApple]):
    """Another such class, of the same structure, so a pipe declaring the first may give the second."""


@pytest.fixture
def basket_classes() -> Iterator[None]:
    """The structure classes `_BASKET_PIPES` names, registered for the test alone."""
    get_class_registry().register_class(FlatBatchApple)
    get_class_registry().register_class(FlatBatchBasket)
    get_class_registry().register_class(FlatBatchOtherBasket)
    yield
    get_class_registry().unregister_class_by_name(FlatBatchOtherBasket.__name__)
    get_class_registry().unregister_class_by_name(FlatBatchBasket.__name__)
    get_class_registry().unregister_class_by_name(FlatBatchApple.__name__)


def _basket(*, varieties: str) -> FlatBatchBasket:
    return FlatBatchBasket(items=[FlatBatchApple(variety=variety) for variety in varieties.split()])


@pipe_func()
def flat_batch_fill_baskets(working_memory: WorkingMemory) -> ListContent[FlatBatchBasket]:
    """One basket per variety, or, for the sentence asking for one, a single basket where a list of them is promised."""
    sentence = working_memory.get_stuff_as_str(name="sentence")
    if sentence == _ONE_BASKET:
        return cast("ListContent[FlatBatchBasket]", _basket(varieties="pippin russet"))
    return ListContent[FlatBatchBasket](items=[_basket(varieties=variety) for variety in sentence.split()])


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
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="guess_three_words"), id="a-fixed-count"),
            # The branch's model would honour the count if the step passed it on.
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="guess_one_word", step_options=", nb_output = 2"), id="nb-output-beside-batch-over"),
        ],
    )
    async def test_a_dry_run_stores_one_flat_list(self, bundle: str) -> None:
        """Every item of the result is an item of the concept the batch's result is typed as, never a list of them."""
        items = await _run_items(bundle=bundle, mode=PipeRunMode.DRY)

        assert len(items) >= len(cast("list[str]", _SENTENCES["sentences"]))
        _texts(items=items)

    @pytest.mark.parametrize(
        ("bundle", "inputs", "expected_texts"),
        [
            pytest.param(_bundle(main=_PIPE_BATCH_MAIN, branch="split_words"), _SENTENCES, _WORDS, id="a-pipe-batch"),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="split_words"), _SENTENCES, _WORDS, id="a-sequence-step"),
            pytest.param(_bundle(main=_PARALLEL_MAIN, branch="split_words"), _SENTENCES, _WORDS, id="a-parallel-branch"),
            pytest.param(
                _bundle(main=_SEQUENCE_MAIN, branch="split_and_shout"),
                _SENTENCES,
                [f"{word}!" for word in _WORDS],
                id="a-batched-sequence-ending-in-a-batch",
            ),
            pytest.param(
                _bundle(main=_SEQUENCE_MAIN, branch="split_words", step_options=", nb_output = 2"),
                _SENTENCES,
                _WORDS,
                id="nb-output-beside-a-batch-of-lists",
            ),
            pytest.param(
                _bundle(main=_SEQUENCE_MAIN, branch="split_words"),
                {"sentences": ["one two", " ", "three"]},
                ["one", "two", "three"],
                id="an-empty-branch-list-adds-nothing",
            ),
            pytest.param(_bundle(main=_SEQUENCE_MAIN, branch="split_words"), {"sentences": [" ", " "]}, [], id="only-empty-branch-lists"),
        ],
    )
    async def test_a_live_run_joins_the_lists_in_branch_order(self, bundle: str, inputs: "PipelineInputs", expected_texts: list[str]) -> None:
        items = await _run_items(bundle=bundle, mode=PipeRunMode.LIVE, inputs=inputs)

        assert _texts(items=items) == expected_texts

    async def test_a_pipe_declaring_one_value_gives_one_item_whatever_it_returns(self) -> None:
        """Joining follows the declaration: a pipe declaring one `Anything` contributes one item, also when its value is a list."""
        items = await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch="split_words_as_one_value", output="Anything[]"), mode=PipeRunMode.LIVE)

        assert [_texts(items=_main_items(content=item)) for item in items] == [["one", "two"], ["three"], ["four", "five", "six"]]

    @pytest.mark.usefixtures("basket_classes")
    @pytest.mark.parametrize(("branch", "basket_class"), [("fill_basket", FlatBatchBasket), ("pass_other_basket", FlatBatchOtherBasket)])
    async def test_a_concept_whose_class_is_a_list_gives_one_item(self, branch: str, basket_class: type[StuffContent]) -> None:
        """One `Basket` is one value, though its content is a list of apples, so a pipe declaring one gives one item.

        The class read is that of the concept the result carries, since a pipe may give an equivalent concept to the one it declares.
        """
        items = await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch=branch, output="Basket[]") + _BASKET_PIPES, mode=PipeRunMode.DRY)

        assert [type(item).__name__ for item in items] == [basket_class.__name__] * len(cast("list[str]", _SENTENCES["sentences"]))

    @pytest.mark.usefixtures("basket_classes")
    async def test_lists_of_a_concept_whose_class_is_a_list_are_joined(self) -> None:
        """The lists of baskets are joined into one list of baskets, and no basket is emptied into it."""
        items = await _run_items(
            bundle=_bundle(main=_PIPE_BATCH_MAIN, branch="fill_baskets", output="Basket[]") + _BASKET_PIPES,
            mode=PipeRunMode.LIVE,
            inputs={"sentences": ["pippin russet", "bramley"]},
        )

        assert items == [_basket(varieties=variety) for variety in ("pippin", "russet", "bramley")]

    @pytest.mark.usefixtures("basket_classes")
    async def test_one_value_of_a_class_that_is_a_list_is_refused_where_a_list_of_them_is_declared(self) -> None:
        """One `Basket` is one value, so it is refused under `Basket[]` rather than joined as a list, which would store its apples."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(
                bundle=_bundle(main=_PIPE_BATCH_MAIN, branch="fill_baskets", output="Basket[]") + _BASKET_PIPES,
                mode=PipeRunMode.LIVE,
                inputs={"sentences": [_ONE_BASKET]},
            )

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": "fill_baskets", "output": "output", "declared": "list", "produced": "single"}

    @pytest.mark.usefixtures("basket_classes")
    async def test_a_list_of_values_of_a_class_that_is_a_list_is_refused_where_one_is_declared(self, mocker: MockerFixture) -> None:
        """Several baskets are no `Basket`, though both are lists: the class tells them apart.

        No pipe of the language gives them under a declared `Basket` today, so the branch's output is replaced on its way back.
        """
        run_branch = PipeRouterProtocol.run_batch_branch

        async def run_branch_giving_baskets(router: PipeRouterProtocol, pipe_job: PipeJob) -> PipeOutput:
            branch_output = await run_branch(router, pipe_job)
            baskets = ListContent[FlatBatchBasket](items=[_basket(varieties="pippin"), _basket(varieties="russet")])
            main_stuff = branch_output.main_stuff
            branch_output.working_memory.set_new_main_stuff(stuff=main_stuff.model_copy(update={"content": baskets}))
            return branch_output

        mocker.patch.object(PipeRouterProtocol, "run_batch_branch", run_branch_giving_baskets)

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch="fill_basket", output="Basket[]") + _BASKET_PIPES, mode=PipeRunMode.DRY)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": "fill_basket", "output": "output", "declared": "single", "produced": "list"}

    @pytest.mark.parametrize(
        ("main", "path"),
        [
            pytest.param(_PIPE_BATCH_MAIN, ["main", "promise_words"], id="a-pipe-batch"),
            pytest.param(_SEQUENCE_MAIN, ["main", "promise_words_batch", "promise_words"], id="a-sequence-step"),
            pytest.param(_PARALLEL_MAIN, ["main", "fan_out", "promise_words_batch", "promise_words"], id="a-parallel-branch"),
        ],
    )
    async def test_a_refused_result_is_located_at_the_branch_pipe(self, main: str, path: list[str]) -> None:
        """The location names the pipe whose declaration its result contradicts, as a failure of its own run does, never the batch,
        which a step's or a branch's author never wrote.
        """
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(bundle=_bundle(main=main, branch="promise_words"), mode=PipeRunMode.LIVE)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.location is not None
        assert problem.location.pipe == "promise_words"
        assert problem.location.path == path

    @pytest.mark.parametrize(
        ("branch", "inputs", "batch_over", "mode"),
        [
            pytest.param(
                "shout_words_of_group", {"sentences": ["s1", "s2"], "words": ["w1", "w2"]}, "sentences", PipeRunMode.LIVE, id="a-batch-itself"
            ),
            pytest.param(
                "shout_words_through_a_sequence",
                {"sentences": ["s1", "s2"], "words": ["w1", "w2"]},
                "sentences",
                PipeRunMode.LIVE,
                id="through-a-sequence",
            ),
            pytest.param("shout_words_of_group", {"words": ["s1", "s2"]}, "words", PipeRunMode.LIVE, id="both-over-the-same-name"),
            pytest.param(
                "shout_words_of_group",
                {"sentences": ["s1", "s2"], "words": ["w1", "w2", "w3"]},
                "sentences",
                PipeRunMode.DRY,
                id="a-batch-itself-dry",
            ),
            pytest.param("shout_words_of_group", {"words": ["s1", "s2"]}, "words", PipeRunMode.DRY, id="both-over-the-same-name-dry"),
        ],
    )
    async def test_a_batch_whose_pipe_is_a_batch_runs_each_over_its_own_list(
        self, branch: str, inputs: "PipelineInputs", batch_over: str, mode: PipeRunMode
    ) -> None:
        """The inner batch reads its own list and item names, never the outer batch's, which its run is not handed."""
        declared_inputs = ", ".join(f'{name} = "Text[]"' for name in inputs)
        bundle = _BRANCH_PIPES + _NESTED_BATCH_MAIN.format(inputs=declared_inputs, branch=branch, batch_over=batch_over)

        items = await _run_items(bundle=bundle, mode=mode, inputs=inputs)

        outer_texts = cast("list[str]", inputs[batch_over])
        inner_texts = cast("list[str]", inputs["words"])
        assert len(items) == len(outer_texts) * len(inner_texts)
        if mode.is_live:
            assert _texts(items=items) == [f"{outer}/{inner}" for outer in outer_texts for inner in inner_texts]

    @pytest.mark.parametrize(
        ("branch", "output", "mode", "returned", "params"),
        [
            pytest.param(
                "promise_words",
                "Text[]",
                PipeRunMode.LIVE,
                (
                    "declares its output as 'Text[]', a list, but its run on item 1 of 'sentences' returned a single value. Declare its output as "
                    "'Text', as must the inner pipe or the function's return type that gives it, or make it return a list."
                ),
                {"declared": "list", "produced": "single"},
                id="a-function-declaring-a-list-and-returning-one-value",
            ),
            pytest.param(
                "search_sentence",
                "SearchResult[]",
                PipeRunMode.DRY,
                "declares its output as 'SearchResult[]', a list, but its run on item 1 of 'sentences' returned a single value",
                {"declared": "list", "produced": "single"},
                id="a-search-declaring-a-list",
            ),
            pytest.param(
                "promise_one_word",
                "Text[]",
                PipeRunMode.LIVE,
                "declares its output as 'Text', a single value, but its run on item 1 of 'sentences' returned a list",
                {"declared": "single", "produced": "list"},
                id="a-function-declaring-one-value-and-returning-a-list",
            ),
        ],
    )
    async def test_a_branch_returning_another_multiplicity_than_it_declares_fails_the_run(
        self, branch: str, output: str, mode: PipeRunMode, returned: str, params: dict[str, str]
    ) -> None:
        """The batch fails rather than storing a value its type denies, and names the branch and what it declares."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch=branch, output=output), mode=mode)

        cause: BaseException | None = exc_info.value
        while cause is not None and not isinstance(cause, PipeRunError):
            cause = cause.__cause__
        assert isinstance(cause, PipeRunError)
        assert cause.pipe_code == branch
        assert f"Batched pipe '{branch}' {returned}" in str(cause)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": branch, "output": "output", **params}

    @pytest.mark.parametrize("branch", ["promise_words", "promise_one_word"])
    async def test_a_refused_result_starts_no_further_branch(self, mocker: MockerFixture, branch: str) -> None:
        """Each result is checked as its branch ends, so no item after it is run, or billed, for a batch that fails anyway."""
        mocker.patch("pipelex.pipe_run.pipe_run_params_factory.resolve_batch_max_concurrency", return_value=1)
        router_spy = mocker.spy(PipeRouterProtocol, "run_batch_branch")

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(bundle=_bundle(main=_PIPE_BATCH_MAIN, branch=branch), mode=PipeRunMode.LIVE)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
        assert router_spy.call_count == 1

    async def test_a_refused_result_is_reported_before_the_failure_of_a_later_branch(self, mocker: MockerFixture) -> None:
        """Of the branches that fail, the batch reports the first in the list, a refused result included."""
        mocker.patch("pipelex.pipe_run.pipe_run_params_factory.resolve_batch_max_concurrency", return_value=None)

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run_items(
                bundle=_bundle(main=_PIPE_BATCH_MAIN, branch="promise_words"), mode=PipeRunMode.LIVE, inputs={"sentences": ["one two", _RAISING]}
            )

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PIPE_OUTPUT_MULTIPLICITY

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
