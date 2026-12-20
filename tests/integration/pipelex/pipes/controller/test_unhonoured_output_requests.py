"""A step, or the run itself, asks a pipe for another multiplicity than the one it declares, and the pipe gives something else.

What reads the result was checked against the request when the method loaded, so a list where one value was asked for, or one value
where several were, fails the run instead of reaching it. The number of items is never compared.
"""

from typing import TYPE_CHECKING, Any, cast

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

_MODULE = "tests.integration.pipelex.pipes.controller.test_unhonoured_output_requests"

# `split_words` gives a list and `shout` one value whatever they are asked for, neither needing a model. A `PipeLLM` honours a request.
_PIPES = f"""
domain = "output_requests"
description = "Pipes asked for another multiplicity than the one they declare"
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
function_name = "{_MODULE}.unhonoured_split_words"

[pipe.join_words]
type = "PipeFunc"
description = "Joins a list of words, and fails on anything else"
inputs = {{ words = "Text[]" }}
output = "Text"
function_name = "{_MODULE}.unhonoured_join_words"

[pipe.shout]
type = "PipeCompose"
description = "Writes a sentence louder"
inputs = {{ sentence = "Text" }}
output = "Text"
template = "$sentence!"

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

[pipe.planned_word]
description = "Will give one word"
inputs = {{ sentence = "Text" }}
output = "Text"

[pipe.planned_words]
description = "Will give several words"
inputs = {{ sentence = "Text" }}
output = "Text[]"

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

[pipe.route_to_anything]
type = "PipeCondition"
description = "Splits the sentence, or keeps it whole and louder, as anything"
inputs = {{ sentence = "Text" }}
output = "Anything"
expression_template = "{{% if ' ' in sentence.text %}}many{{% else %}}one{{% endif %}}"
outcomes = {{ many = "split_words", one = "shout" }}
default_outcome = "fail"

[pipe.route_to_planned]
type = "PipeCondition"
description = "Routes to pipes that are only planned"
inputs = {{ sentence = "Text" }}
output = "Text[]"
expression = "'one'"
outcomes = {{ one = "planned_word", many = "planned_words" }}
default_outcome = "fail"

[pipe.shout_as_a_list]
type = "PipeSequence"
description = "Writes a sentence louder, as a list of one"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "shout", result = "loud" }},
]

[pipe.shout_once_as_a_list]
type = "PipeSequence"
description = "Asks for one louder sentence, as a list of one"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "shout", result = "loud", nb_output = 1 }},
]

[pipe.split_at_the_end]
type = "PipeSequence"
description = "Ends by splitting the sentence"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "split_words", result = "split" }},
]

[pipe.shout_every_word]
type = "PipeSequence"
description = "Ends by a batch, which always gives a list"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "split_words", result = "split" }},
  {{ pipe = "shout", batch_over = "split", batch_as = "sentence", result = "shouted" }},
]

[pipe.guess_then_join]
type = "PipeSequence"
description = "Guesses words, then joins them"
inputs = {{ sentence = "Text" }}
output = "Text"
steps = [
  {{ pipe = "guess_words", result = "words" }},
  {{ pipe = "join_words", result = "joined" }},
]

[pipe.guess_then_guess]
type = "PipeSequence"
description = "Guesses one word, then one more"
inputs = {{ sentence = "Text" }}
output = "Text"
steps = [
  {{ pipe = "guess_word", result = "first_guess" }},
  {{ pipe = "guess_word", result = "second_guess" }},
]

[pipe.shout_once]
type = "PipeSequence"
description = "Writes a sentence louder, as one value"
inputs = {{ sentence = "Text" }}
output = "Text"
steps = [
  {{ pipe = "shout", result = "loud" }},
]

[pipe.keep]
type = "PipeSequence"
description = "Ends by binding the sentence itself"
inputs = {{ sentence = "Text" }}
output = "Text"
steps = [
  {{ from = "sentence", result = "kept" }},
]

[pipe.guess_three_words]
type = "PipeLLM"
description = "Guesses three words that could follow a sentence"
inputs = {{ sentence = "Text" }}
output = "Text[3]"
prompt = "Three words that could follow $sentence"

[pipe.guess_two_words]
type = "PipeSequence"
description = "Ends by a step asking for two words"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "guess_word", result = "guess", nb_output = 2 }},
]

[pipe.guess_once]
type = "PipeSequence"
description = "Guesses one word"
inputs = {{ sentence = "Text" }}
output = "Text"
steps = [
  {{ pipe = "guess_word", result = "guess" }},
]

[pipe.split_at_the_end_for_one]
type = "PipeSequence"
description = "Ends by a step asking one value of a sequence that splits the sentence"
inputs = {{ sentence = "Text" }}
output = "Text"
steps = [
  {{ pipe = "split_at_the_end", result = "split_for_one", nb_output = 1 }},
]

[pipe.promise_words]
type = "PipeFunc"
description = "Promises words, and returns the sentence as one value"
inputs = {{ sentence = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.unhonoured_promise_words"

[pipe.archive]
type = "PipeParallel"
description = "Keeps the words guessed after a sentence"
inputs = {{ sentence = "Text" }}
output = "Archive"
branches = [
  {{ pipe = "guess_words", result = "words" }},
]
"""

_ONE: "PipelineInputs" = {"sentence": "hello"}
_MANY: "PipelineInputs" = {"sentence": "hello there"}


@pipe_func()
def unhonoured_split_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=word) for word in working_memory.get_stuff_as_str(name="sentence").split()])


@pipe_func()
def unhonoured_join_words(working_memory: WorkingMemory) -> TextContent:
    words = working_memory.get_stuff_as_list(name="words", item_type=TextContent)
    return TextContent(text="|".join(word.require_text() for word in words.items))


@pipe_func()
def unhonoured_promise_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return cast("ListContent[TextContent]", TextContent(text=working_memory.get_stuff_as_str(name="sentence")))


def _bundle(*steps: str, output: str, inputs: str = 'sentence = "Text"') -> str:
    main_steps = "".join(f"  {step},\n" for step in steps)
    return f"""{_PIPES}
[pipe.main]
type = "PipeSequence"
description = "Runs the steps of a case"
inputs = {{ {inputs} }}
output = "{output}"
steps = [
{main_steps}]
"""


def _bundle_running(*, main_pipe: str) -> str:
    """The bundle with one of its own pipes as the main one, so that no step asks it for anything."""
    return _PIPES.replace('main_pipe = "main"', f'main_pipe = "{main_pipe}"')


def _asking(called_pipe: str, request: str, *, output: str, inputs: str = 'sentence = "Text"') -> str:
    """The bundle whose main sequence asks one pipe for another multiplicity than its own."""
    return _bundle(f'{{ pipe = "{called_pipe}", result = "asked", {request} }}', output=output, inputs=inputs)


async def _run(*, bundle: str, inputs: "PipelineInputs", mode: PipeRunMode, **options: Any) -> PipeOutput:
    response = await PipelexMTHDSProtocol(pipe_run_mode=mode).execute(mthds_contents=[bundle], inputs=inputs, **options)
    return response.pipe_output


async def _assert_refused(
    *, bundle: str, inputs: "PipelineInputs", mode: PipeRunMode, path: list[str], declared: str, produced: str, **options: Any
) -> None:
    with pytest.raises(PipelineExecutionError) as exc_info:
        await _run(bundle=bundle, inputs=inputs, mode=mode, **options)

    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.code == CoreCode.PIPE_OUTPUT_MULTIPLICITY
    assert problem.params is not None
    assert problem.params.as_wire() == {"pipe": path[-1], "output": "output", "declared": declared, "produced": produced}
    assert problem.location is not None
    assert problem.location.path == path
    assert "Remove `nb_output` or `multiple_output` from the step asking for it" in str(exc_info.value.__cause__)


_MODES = pytest.mark.parametrize("mode", [PipeRunMode.LIVE, PipeRunMode.DRY])

_OUTER_CONDITION = """
[pipe.outer]
type = "PipeCondition"
description = "Routes to one pipe, as a list"
inputs = {{ sentence = "Text" }}
output = "Text[]"
expression = "'only'"
outcomes = {{ only = "{inner_pipe}" }}
default_outcome = "fail"
"""

_OUTER_SEQUENCE = """
[pipe.outer]
type = "PipeSequence"
description = "Runs one pipe, as a list"
inputs = {{ sentence = "Text" }}
output = "Text[]"
steps = [
  {{ pipe = "{inner_pipe}", result = "inner" }},
]
"""

_ROUTE_TO_SPLIT = _OUTER_CONDITION.format(inner_pipe="split_words").replace("pipe.outer", "pipe.route_to_split")

_ANYTHING_CONDITION = """
[pipe.route_to_any]
type = "PipeCondition"
description = "Routes to one pipe, as anything"
inputs = {{ sentence = "Text" }}
output = "Anything"
expression = "'only'"
outcomes = {{ only = "{outcome}" }}
default_outcome = "fail"
"""

# A `PipeSearch` gives one value of the list it declares, in a dry run too. A dry run takes the outcomes in the order of their codes.
_ROUTE_TO_SEARCH = """
[pipe.{search_code}]
type = "PipeSearch"
description = "Searches, and gives one result set whatever it declares"
inputs = {{ sentence = "Text" }}
output = "SearchResult[]"
prompt = "$sentence"

[pipe.recall]
type = "PipeLLM"
description = "Recalls former results"
inputs = {{ sentence = "Text" }}
output = "SearchResult[]"
prompt = "Former results about $sentence"

[pipe.route_to_search]
type = "PipeCondition"
description = "Searches, or recalls former results"
inputs = {{ sentence = "Text" }}
output = "SearchResult[]"
expression = "'former'"
outcomes = {{ new = "{search_code}", former = "recall" }}
default_outcome = "fail"
"""


def _outer(*, kind: str, inner_pipe: str) -> str:
    """The pipe `outer`, a condition or a sequence declaring a list over one other pipe."""
    template = _OUTER_CONDITION if kind == "condition" else _OUTER_SEQUENCE
    return template.format(inner_pipe=inner_pipe)


def _as_anything(*, outcome: str, request: str | None) -> str:
    """The bundle whose main pipe is a condition declaring one `Anything` over the outcome, or a step asking it for something."""
    condition = _ANYTHING_CONDITION.format(outcome=outcome)
    if request is None:
        return _bundle_running(main_pipe="route_to_any") + condition
    return _asking("route_to_any", request, output="Anything") + condition


@pytest.mark.asyncio(loop_scope="class")
class TestUnhonouredOutputRequests:
    @_MODES
    @pytest.mark.parametrize(
        ("called_pipe", "path"),
        [
            pytest.param("shout", ["main", "shout"], id="a-pipe"),
            pytest.param("route", ["main", "route", "shout"], id="a-condition-passing-the-request-on"),
            pytest.param("route_to_one", ["main", "route_to_one", "shout"], id="a-condition-declaring-one-value"),
            pytest.param("shout_as_a_list", ["main", "shout_as_a_list", "shout"], id="a-sequence-passing-the-request-on"),
            pytest.param("shout_once_as_a_list", ["main", "shout_once_as_a_list"], id="a-sequence-whose-last-step-has-its-own-count"),
        ],
    )
    async def test_one_value_where_a_count_is_asked_for_fails_the_run(self, called_pipe: str, path: list[str], mode: PipeRunMode) -> None:
        """The step is typed `Text[3]`, which one value does not fulfil, wrapped or not. The pipe that did not honour it is named."""
        await _assert_refused(
            bundle=_asking(called_pipe, "nb_output = 3", output="Text[3]"), inputs=_ONE, mode=mode, path=path, declared="list", produced="single"
        )

    @_MODES
    async def test_one_value_where_a_pipe_is_asked_for_several_fails_the_run(self, mode: PipeRunMode) -> None:
        await _assert_refused(
            bundle=_asking("shout", "multiple_output = true", output="Text[]"),
            inputs=_ONE,
            mode=mode,
            path=["main", "shout"],
            declared="list",
            produced="single",
        )

    @_MODES
    @pytest.mark.parametrize("request_option", ["nb_output = 1", "multiple_output = false"])
    @pytest.mark.parametrize(
        ("called_pipe", "path"),
        [
            pytest.param("split_words", ["main", "split_words"], id="a-pipe"),
            pytest.param("route", ["main", "route", "split_words"], id="a-condition-mixing-a-list-and-one-value"),
            pytest.param("split_at_the_end", ["main", "split_at_the_end", "split_words"], id="a-sequence-passing-the-request-on"),
            pytest.param("shout_every_word", ["main", "shout_every_word"], id="a-sequence-ending-with-a-batch"),
        ],
    )
    async def test_a_list_where_one_value_is_asked_for_fails_the_run(
        self, called_pipe: str, path: list[str], request_option: str, mode: PipeRunMode
    ) -> None:
        await _assert_refused(
            bundle=_asking(called_pipe, request_option, output="Text"), inputs=_MANY, mode=mode, path=path, declared="single", produced="list"
        )

    @_MODES
    @pytest.mark.parametrize(
        ("main_pipe", "asked", "path", "declared", "produced"),
        [
            pytest.param("route", 3, ["route", "shout"], "list", "single", id="a-condition-asked-for-a-count"),
            pytest.param("shout_as_a_list", 3, ["shout_as_a_list", "shout"], "list", "single", id="a-sequence-asked-for-a-count"),
            pytest.param("shout_once_as_a_list", 3, ["shout_once_as_a_list"], "list", "single", id="a-last-step-with-its-own-count"),
            pytest.param("split_at_the_end", 1, ["split_at_the_end", "split_words"], "single", "list", id="a-sequence-asked-for-one"),
        ],
    )
    async def test_a_request_of_the_run_itself_is_held_to_the_same(
        self, main_pipe: str, asked: int, path: list[str], declared: str, produced: str, mode: PipeRunMode
    ) -> None:
        """No step asks the main pipe for anything, so it is the controller that compares its result with the run's request."""
        await _assert_refused(
            bundle=_bundle_running(main_pipe=main_pipe),
            inputs=_ONE,
            mode=mode,
            path=path,
            declared=declared,
            produced=produced,
            output_multiplicity=asked,
        )

    async def test_the_number_of_items_is_never_compared(self) -> None:
        """A model may give fewer or more items than it is asked for, so a list of another length is the result."""
        pipe_output = await _run(bundle=_asking("split_words", "nb_output = 3", output="Text[3]"), inputs=_MANY, mode=PipeRunMode.LIVE)

        assert [item.require_text() for item in pipe_output.main_stuff_as_list(item_type=TextContent).items] == ["hello", "there"]

    async def test_one_anything_asked_for_once_may_still_be_a_list(self) -> None:
        """`Anything` stands for one value or a list, so a list contradicts neither the declaration nor the request."""
        pipe_output = await _run(bundle=_asking("route_to_anything", "nb_output = 1", output="Anything"), inputs=_MANY, mode=PipeRunMode.LIVE)

        assert isinstance(pipe_output.main_stuff.content, ListContent)

    @pytest.mark.parametrize("called_pipe", ["planned_word", "planned_words", "route_to_planned"])
    @pytest.mark.parametrize(("request_option", "output", "nb_items"), [("nb_output = 1", "Text", None), ("nb_output = 3", "Text[3]", 3)])
    async def test_a_signature_is_assumed_to_honour_the_request(
        self, called_pipe: str, request_option: str, output: str, nb_items: int | None
    ) -> None:
        """A signature has no implementation to ignore the request, so its mock is what was asked for, also below a condition."""
        pipe_output = await _run(bundle=_asking(called_pipe, request_option, output=output), inputs=_ONE, mode=PipeRunMode.DRY)

        content = pipe_output.main_stuff.content
        if nb_items is None:
            assert isinstance(content, TextContent)
        else:
            assert isinstance(content, ListContent)
            assert content.nb_items == nb_items

    @_MODES
    async def test_a_skipped_step_gave_nothing_to_compare(self, mode: PipeRunMode) -> None:
        """A skipped pipe gives no value where one is asked for, and an empty list where several are."""
        one_asked = _asking("split_words", "nb_output = 1", output="Text?", inputs='sentence = "Text?"')
        assert (await _run(bundle=one_asked, inputs={}, mode=mode)).working_memory.get_optional_main_stuff() is None

        several_asked = _asking("shout", "nb_output = 3", output="Text[3]", inputs='sentence = "Text?"')
        assert (await _run(bundle=several_asked, inputs={}, mode=mode)).main_stuff_as_list(item_type=TextContent).items == []

    @pytest.mark.parametrize(("called_pipe", "stored"), [("guess_then_join", "words"), ("archive", "words")])
    async def test_a_request_for_one_value_does_not_reach_what_does_not_give_the_result(self, called_pipe: str, stored: str) -> None:
        """Regression: the request reached every step of the called sequence and every branch, so a list they declare became one value."""
        output = "Archive" if called_pipe == "archive" else "Text"
        pipe_output = await _run(bundle=_asking(called_pipe, "nb_output = 1", output=output), inputs=_ONE, mode=PipeRunMode.DRY)

        if called_pipe == "archive":
            assert isinstance(getattr(pipe_output.main_stuff.content, stored), list)
        else:
            assert isinstance(pipe_output.working_memory.get_stuff(name=stored).content, ListContent)

    async def test_a_count_reaches_the_last_step_alone(self) -> None:
        pipe_output = await _run(bundle=_asking("guess_then_guess", "nb_output = 3", output="Text[3]"), inputs=_ONE, mode=PipeRunMode.DRY)

        assert isinstance(pipe_output.working_memory.get_stuff(name="first_guess").content, TextContent)
        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == 3

    @_MODES
    @pytest.mark.parametrize("request_option", ["", "multiple_output = true"])
    @pytest.mark.parametrize("outer_kind", ["condition", "sequence"])
    @pytest.mark.parametrize("inner_pipe", ["route_to_one", "shout_once", "keep"])
    async def test_a_list_asked_of_a_controller_declaring_one_asks_for_nothing_new(
        self, inner_pipe: str, outer_kind: str, request_option: str, mode: PipeRunMode
    ) -> None:
        """Regression: the request was forwarded to the inner controller, which declares one value and refused it for being one,
        before the outer controller made its list of it.
        """
        bundle = _asking("outer", request_option, output="Text[]") if request_option else _bundle_running(main_pipe="outer")

        pipe_output = await _run(bundle=bundle + _outer(kind=outer_kind, inner_pipe=inner_pipe), inputs=_ONE, mode=mode)

        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == 1

    @_MODES
    @pytest.mark.parametrize("outer_kind", ["condition", "sequence"])
    async def test_a_list_the_run_asks_of_a_controller_declaring_one_asks_for_nothing_new(self, outer_kind: str, mode: PipeRunMode) -> None:
        bundle = _bundle_running(main_pipe="outer") + _outer(kind=outer_kind, inner_pipe="route_to_one")

        pipe_output = await _run(bundle=bundle, inputs=_ONE, mode=mode, output_multiplicity=True)

        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == 1

    @pytest.mark.parametrize("outer_kind", ["condition", "sequence"])
    @pytest.mark.parametrize(
        ("inner_pipe", "request_option", "nb_items"),
        [
            pytest.param("guess_three_words", "multiple_output = true", 3, id="a-pipe-declaring-a-count"),
            pytest.param("guess_two_words", "multiple_output = true", 2, id="a-last-step-with-its-own-count"),
            pytest.param("guess_once", "multiple_output = true", 1, id="a-model-asked-for-nothing"),
            pytest.param("guess_once", "nb_output = 3", 3, id="a-model-asked-for-a-count"),
        ],
    )
    async def test_the_declarations_alone_decide_the_items_unless_a_count_is_asked_for(
        self, inner_pipe: str, request_option: str, nb_items: int, outer_kind: str
    ) -> None:
        """`multiple_output = true` changes nothing to what a controller declaring a list gives, and a count still reaches the model."""
        output = "Text[3]" if request_option.startswith("nb_output") else "Text[]"
        bundle = _asking("outer", request_option, output=output) + _outer(kind=outer_kind, inner_pipe=inner_pipe)

        pipe_output = await _run(bundle=bundle, inputs=_ONE, mode=PipeRunMode.DRY)

        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == nb_items

    @_MODES
    @pytest.mark.parametrize("outer_kind", ["condition", "sequence"])
    async def test_a_count_still_fails_below_a_nested_controller(self, outer_kind: str, mode: PipeRunMode) -> None:
        await _assert_refused(
            bundle=_asking("outer", "nb_output = 3", output="Text[3]") + _outer(kind=outer_kind, inner_pipe="shout_once"),
            inputs=_ONE,
            mode=mode,
            path=["main", "outer", "shout_once", "shout"],
            declared="list",
            produced="single",
        )

    @_MODES
    @pytest.mark.parametrize("called_pipe", ["route_to_one", "shout_once"])
    async def test_several_outputs_asked_of_a_controller_declaring_one_value_still_fail(self, called_pipe: str, mode: PipeRunMode) -> None:
        """A controller declaring one value is asked for something new, so it forwards the request and its answer is compared."""
        await _assert_refused(
            bundle=_asking(called_pipe, "multiple_output = true", output="Text[]"),
            inputs=_ONE,
            mode=mode,
            path=["main", called_pipe, "shout"],
            declared="list",
            produced="single",
        )

    async def test_several_outputs_asked_of_a_controller_declaring_one_value_reach_its_last_step(self) -> None:
        """The last step's model honours the request, which is how the test sees that the controller passed it on."""
        pipe_output = await _run(bundle=_asking("guess_once", "multiple_output = true", output="Text[]"), inputs=_ONE, mode=PipeRunMode.DRY)

        assert isinstance(pipe_output.main_stuff.content, ListContent)

    @_MODES
    @pytest.mark.parametrize("request_option", ["nb_output = 1", "multiple_output = false", None])
    @pytest.mark.parametrize("outcome", ["split_words", "split_at_the_end", "route_to_split"])
    async def test_one_anything_may_be_a_list_however_deep_it_is_given(self, outcome: str, request_option: str | None, mode: PipeRunMode) -> None:
        """Regression: the sequence or the condition below the `Anything` refused the list that the `Anything` allows. Without a
        step, the run itself asks for one output.
        """
        options: dict[str, Any] = {} if request_option else {"output_multiplicity": 1}
        bundle = _as_anything(outcome=outcome, request=request_option) + _ROUTE_TO_SPLIT

        pipe_output = await _run(bundle=bundle, inputs=_MANY, mode=mode, **options)

        assert isinstance(pipe_output.main_stuff.content, ListContent)

    @pytest.mark.parametrize("outcome", ["guess_words", "guess_at_the_end"])
    async def test_a_model_below_one_anything_still_honours_the_request(self, outcome: str) -> None:
        """The request is forwarded below the `Anything`: only the comparison is waived."""
        guess_at_the_end = _outer(kind="sequence", inner_pipe="guess_words").replace("pipe.outer", "pipe.guess_at_the_end")

        pipe_output = await _run(bundle=_as_anything(outcome=outcome, request="nb_output = 1") + guess_at_the_end, inputs=_ONE, mode=PipeRunMode.DRY)

        assert isinstance(pipe_output.main_stuff.content, TextContent)

    @_MODES
    async def test_a_step_of_its_own_below_one_anything_still_refuses_a_list(self, mode: PipeRunMode) -> None:
        """That step is typed by its own request, which the `Anything` above it says nothing about."""
        await _assert_refused(
            bundle=_as_anything(outcome="split_at_the_end_for_one", request="nb_output = 1"),
            inputs=_MANY,
            mode=mode,
            path=["main", "route_to_any", "split_at_the_end_for_one", "split_at_the_end", "split_words"],
            declared="single",
            produced="list",
        )

    @_MODES
    async def test_a_list_below_a_condition_declaring_a_list_still_fails_when_one_value_is_asked_for(self, mode: PipeRunMode) -> None:
        await _assert_refused(
            bundle=_asking("outer", "nb_output = 1", output="Text") + _outer(kind="condition", inner_pipe="split_at_the_end"),
            inputs=_MANY,
            mode=mode,
            path=["main", "outer", "split_at_the_end", "split_words"],
            declared="single",
            produced="list",
        )

    @pytest.mark.parametrize("is_step_asking", [True, False], ids=["a-step-asking", "the-run-asking"])
    @pytest.mark.parametrize("outer_kind", ["condition", "sequence"])
    async def test_one_value_of_a_pipe_declaring_a_list_fails_when_several_are_asked_for(self, outer_kind: str, is_step_asking: bool) -> None:
        """Regression: the controller declares a list, so it does not pass the request on, and it no longer compared its result either.

        Nothing makes a list of the value, whose pipe declares one already. The pipe is named, not the controller.
        """
        request_bundle = _asking("outer", "multiple_output = true", output="Text[]") if is_step_asking else _bundle_running(main_pipe="outer")
        options: dict[str, Any] = {} if is_step_asking else {"output_multiplicity": True}

        await _assert_refused(
            bundle=request_bundle + _outer(kind=outer_kind, inner_pipe="promise_words"),
            inputs=_ONE,
            mode=PipeRunMode.LIVE,
            path=["main", "outer", "promise_words"] if is_step_asking else ["outer", "promise_words"],
            declared="list",
            produced="single",
            **options,
        )

    @pytest.mark.parametrize("is_step_asking", [True, False], ids=["a-step-asking", "the-run-asking"])
    @pytest.mark.parametrize("search_code", [pytest.param("find", id="faulty-outcome-first"), pytest.param("search", id="faulty-outcome-last")])
    async def test_a_dry_run_compares_every_outcome_with_a_request_for_several(self, search_code: str, is_step_asking: bool) -> None:
        """Regression: the step asking compared the last outcome's result alone, so another outcome giving one value went unseen."""
        request_bundle = (
            _asking("route_to_search", "multiple_output = true", output="SearchResult[]")
            if is_step_asking
            else _bundle_running(main_pipe="route_to_search")
        )
        options: dict[str, Any] = {} if is_step_asking else {"output_multiplicity": True}

        await _assert_refused(
            bundle=request_bundle + _ROUTE_TO_SEARCH.format(search_code=search_code),
            inputs=_ONE,
            mode=PipeRunMode.DRY,
            path=["main", "route_to_search", search_code] if is_step_asking else ["route_to_search", search_code],
            declared="list",
            produced="single",
            **options,
        )

    @_MODES
    @pytest.mark.parametrize("is_step_asking", [True, False], ids=["a-step-asking", "the-run-asking"])
    @pytest.mark.parametrize("outer_kind", ["condition", "sequence"])
    async def test_one_value_becoming_a_list_is_what_several_outputs_ask_for(self, outer_kind: str, is_step_asking: bool, mode: PipeRunMode) -> None:
        """The comparison sees the list the controller made of the one value, so the request is met."""
        request_bundle = _asking("outer", "multiple_output = true", output="Text[]") if is_step_asking else _bundle_running(main_pipe="outer")
        options: dict[str, Any] = {} if is_step_asking else {"output_multiplicity": True}

        pipe_output = await _run(bundle=request_bundle + _outer(kind=outer_kind, inner_pipe="shout"), inputs=_ONE, mode=mode, **options)

        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == 1
