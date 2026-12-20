"""A step, or the run itself, asks a pipe for another multiplicity than the one it declares, and the pipe gives something else.

What reads the result was checked against the request when the method loaded, so a list where one value was asked for, or one value
where several were, fails the run instead of reaching it. The number of items is never compared.
"""

from typing import TYPE_CHECKING, Any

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
            bundle=_PIPES.replace('main_pipe = "main"', f'main_pipe = "{main_pipe}"'),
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
