"""A step asks a condition or a sequence declaring a list for one value, and what gives that value may be skipped.

A skipped pipe asked for a list gives an empty one, and a skipped pipe asked for one value gives nothing. The request reaches the
pipe inside the called controller, so the step's result may be absent although the controller declares a list, which no `?` marks.
The load finds it, from the values the caller may lack and never from the inputs the called controller declares optional.
"""

from typing import TYPE_CHECKING

import pytest

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

_OPERATORS = """
domain = "one_asked_of_a_list"
description = "Controllers declaring a list, asked for one value"
main_pipe = "main"

[pipe.guess_words]
type = "PipeLLM"
description = "Guesses the words that follow a sentence"
inputs = { sentence = "Text" }
output = "Text[]"
prompt = "Words that could follow $sentence"

[pipe.guess_words_anyway]
type = "PipeLLM"
description = "Guesses words, with or without a sentence"
inputs = { sentence = "Text?" }
output = "Text[]"
prompt = '''
Some words
@?sentence
'''

[pipe.maybe_word]
type = "PipeCondition"
description = "Gives a word, or nothing"
inputs = { sentence = "Text" }
output = "Text?"
expression_template = "{% if ' ' in sentence.text %}many{% else %}one{% endif %}"
outcomes = { one = "shout", many = "continue" }
default_outcome = "fail"

[pipe.shout]
type = "PipeCompose"
description = "Writes a sentence louder"
inputs = { sentence = "Text" }
output = "Text"
template = "$sentence!"

[pipe.guess_from_word]
type = "PipeLLM"
description = "Guesses the words that follow a word"
inputs = { word = "Text" }
output = "Text[]"
prompt = "Words that could follow $word"

[pipe.read_answer]
type = "PipeCompose"
description = "Reads the answer plainly"
inputs = { answer = "Text" }
output = "Text"
template = "Read: $answer"
"""

_ASK_ONE = '{ pipe = "route", result = "answer", nb_output = 1 }'


def _condition(code: str, *, outcome: str, output: str = "Text[]", sentence: str = "Text?") -> str:
    return f"""
[pipe.{code}]
type = "PipeCondition"
description = "Routes to one pipe"
inputs = {{ sentence = "{sentence}" }}
output = "{output}"
expression = "'only'"
outcomes = {{ only = "{outcome}" }}
default_outcome = "fail"
"""


def _sequence(code: str, *steps: str, output: str = "Text[]", sentence: str = "Text?") -> str:
    listed_steps = "".join(f"  {step},\n" for step in steps)
    return f"""
[pipe.{code}]
type = "PipeSequence"
description = "Runs the steps of a case"
inputs = {{ sentence = "{sentence}" }}
output = "{output}"
steps = [
{listed_steps}]
"""


_ROUTE = _condition("route", outcome="guess_words")


async def _dry_run(*, bundle: str, inputs: "PipelineInputs") -> PipeOutput:
    response = await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY).execute(mthds_contents=[_OPERATORS + bundle], inputs=inputs)
    return response.pipe_output


async def _refusal(*, bundle: str) -> PipeValidationError:
    """The refusal of the bundle at load, whose run is never reached: its input is given, so nothing would be absent."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await _dry_run(bundle=bundle, inputs={"sentence": "hello"})
    cause = exc_info.value.__cause__
    while cause is not None and not isinstance(cause, PipeValidationError):
        cause = cause.__cause__
    assert cause is not None, f"no pipe is at fault in: {exc_info.value}"
    return cause


@pytest.mark.asyncio(loop_scope="class")
class TestListPipeAskedForOneValue:
    @pytest.mark.parametrize(
        ("bundle", "refused_pipe"),
        [
            pytest.param(_ROUTE + _sequence("main", _ASK_ONE), "main", id="a-condition-asked-with-nb-output"),
            pytest.param(
                _ROUTE + _sequence("main", '{ pipe = "route", result = "answer", multiple_output = false }'),
                "main",
                id="a-condition-asked-with-multiple-output",
            ),
            pytest.param(
                _sequence("route", '{ pipe = "guess_words", result = "words" }') + _sequence("main", _ASK_ONE),
                "main",
                id="a-sequence",
            ),
            pytest.param(
                _sequence("inner", '{ pipe = "guess_words", result = "words" }') + _condition("route", outcome="inner") + _sequence("main", _ASK_ONE),
                "main",
                id="a-condition-running-a-sequence",
            ),
            pytest.param(
                _condition("inner", outcome="guess_words") + _sequence("route", '{ pipe = "inner", result = "words" }') + _sequence("main", _ASK_ONE),
                "main",
                id="a-sequence-running-a-condition",
            ),
            pytest.param(
                _sequence("route", '{ pipe = "maybe_word", result = "word" }', '{ pipe = "guess_from_word", result = "words" }', sentence="Text")
                + _sequence("main", _ASK_ONE, sentence="Text"),
                "main",
                id="an-absence-born-inside-the-called-sequence",
            ),
        ],
    )
    async def test_a_list_over_one_value_that_may_be_absent_is_refused(self, bundle: str, refused_pipe: str) -> None:
        """Regression: the run succeeded and left an absence where a list is declared."""
        refusal = await _refusal(bundle=bundle)

        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        assert refusal.pipe_code == refused_pipe
        assert "its last step 'route' yields 'Text?'" in str(refusal)

    @pytest.mark.parametrize(
        ("bundle", "refused_pipe"),
        [
            pytest.param(_ROUTE + _sequence("main", _ASK_ONE, output="Text"), "main", id="the-result-itself"),
            pytest.param(
                _ROUTE + _sequence("main", _ASK_ONE, '{ pipe = "read_answer", result = "read" }', output="Text"),
                "main",
                id="a-later-step-reading-it-plainly",
            ),
            pytest.param(
                _ROUTE + _sequence("ask_one", _ASK_ONE, output="Text") + _condition("main", outcome="ask_one"),
                "ask_one",
                id="below-a-condition-declaring-a-list",
            ),
        ],
    )
    async def test_one_value_that_may_be_absent_is_refused(self, bundle: str, refused_pipe: str) -> None:
        refusal = await _refusal(bundle=bundle)

        assert refusal.error_type == PipeValidationErrorType.OPTIONAL_NOT_HANDLED
        assert refusal.pipe_code == refused_pipe
        # The absence is the caller's own, not the called pipe's optional input of the same name.
        assert refusal.variable_names == ["sentence"]
        assert f"Absence origin: optional input 'sentence' of pipe '{refused_pipe}'." in str(refusal)
        assert "pipe 'guess_words' may be skipped when 'sentence' is absent" in str(refusal)
        assert "slot 'answer'" in str(refusal)

    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_ROUTE + _sequence("main", _ASK_ONE, sentence="Text"), id="the-caller-requires-the-input"),
            pytest.param(
                _sequence("route", '{ pipe = "guess_words", result = "words" }') + _sequence("main", _ASK_ONE, sentence="Text"),
                id="the-caller-of-a-sequence-requires-the-input",
            ),
            pytest.param(
                _condition("route", outcome="guess_words_anyway") + _sequence("main", _ASK_ONE),
                id="the-outcome-takes-the-absence",
            ),
            pytest.param(
                _ROUTE + _sequence("main", '{ from = "sentence", result = "kept" }', _ASK_ONE, sentence="Text"),
                id="an-earlier-step-changes-nothing",
            ),
        ],
    )
    async def test_one_value_always_there_still_becomes_a_list(self, bundle: str) -> None:
        pipe_output = await _dry_run(bundle=bundle, inputs={"sentence": "hello"})

        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == 1

    async def test_without_a_request_the_skipped_pipe_gives_an_empty_list(self) -> None:
        bundle = _ROUTE + _sequence("main", '{ pipe = "route", result = "answer" }')

        pipe_output = await _dry_run(bundle=bundle, inputs={})

        content = pipe_output.main_stuff.content
        assert isinstance(content, ListContent)
        assert content.nb_items == 0

    async def test_a_single_output_marked_optional_may_be_absent(self) -> None:
        """The remedy the refusal offers: the caller declares that its one value may be absent."""
        pipe_output = await _dry_run(bundle=_ROUTE + _sequence("main", _ASK_ONE, output="Text?"), inputs={})

        assert pipe_output.working_memory.get_optional_main_stuff() is None
