"""A step or a parallel's branch asks a controller that can give a list for one value, and what gives that value may be skipped.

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

[concept.AnsweredReport]
description = "A report holding an answer"

[concept.AnsweredReport.structure]
answer = { type = "concept", concept_ref = "native.Text", description = "The answer", required = true }

[concept.OpenReport]
description = "A report that may hold an answer"

[concept.OpenReport.structure]
answer = { type = "concept", concept_ref = "native.Text", description = "The answer, if any", required = false }

[pipe.guess_words]
type = "PipeLLM"
description = "Guesses the words that follow a sentence"
inputs = { sentence = "Text" }
output = "Text[]"
prompt = "Words that could follow $sentence"

[pipe.guess_whatever]
type = "PipeLLM"
description = "Guesses things whose concept the run decides"
inputs = { sentence = "Text" }
output = "Dynamic[]"
prompt = "Whatever could follow $sentence"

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

[pipe.read_anything]
type = "PipeLLM"
description = "Reads an answer of any kind plainly"
inputs = { answer = "Anything" }
output = "Text"
prompt = "Sum up $answer"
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


def _parallel(code: str, branch: str, *, output: str = "Composite", sentence: str = "Text?") -> str:
    return f"""
[pipe.{code}]
type = "PipeParallel"
description = "Runs the branches of a case"
inputs = {{ sentence = "{sentence}" }}
output = "{output}"
add_each_output = true
branches = [
  {branch},
]
"""


_ROUTE = _condition("route", outcome="guess_words")
_RUN_BRANCHES = '{ pipe = "branches", result = "report" }'
_TAKE_ANSWER = '{ from = "answer", result = "taken" }'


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
        "called_pipes",
        [
            pytest.param(_ROUTE + _parallel("branches", _ASK_ONE), id="a-condition-asked-with-nb-output"),
            pytest.param(
                _ROUTE + _parallel("branches", '{ pipe = "route", result = "answer", multiple_output = false }'),
                id="a-condition-asked-with-multiple-output",
            ),
            pytest.param(
                _sequence("route", '{ pipe = "guess_words", result = "words" }') + _parallel("branches", _ASK_ONE),
                id="a-sequence",
            ),
        ],
    )
    async def test_a_list_over_a_branch_result_that_may_be_absent_is_refused(self, called_pipes: str) -> None:
        refusal = await _refusal(bundle=called_pipes + _sequence("main", _RUN_BRANCHES, _TAKE_ANSWER))

        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        assert refusal.pipe_code == "main"

    async def test_a_branch_asking_one_value_of_an_anything_is_followed(self) -> None:
        called_pipes = _condition("route", outcome="guess_words", output="Anything") + _parallel("branches", _ASK_ONE)

        refusal = await _refusal(bundle=called_pipes + _sequence("main", _RUN_BRANCHES, '{ pipe = "read_anything", result = "read" }'))

        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        assert refusal.pipe_code == "main"

    async def test_a_required_field_over_a_branch_result_that_may_be_absent_is_refused(self) -> None:
        """Regression: the method loaded, and the run without the input failed as the branches were combined."""
        refusal = await _refusal(bundle=_ROUTE + _parallel("main", _ASK_ONE, output="AnsweredReport"))

        assert refusal.error_type == PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
        assert refusal.pipe_code == "main"
        assert refusal.variable_names == ["answer"]
        assert "optional input 'sentence' of pipe 'main'" in str(refusal)

    @pytest.mark.parametrize(
        ("open_output", "outcome"),
        [pytest.param("Anything", "guess_words", id="anything"), pytest.param("Dynamic", "guess_whatever", id="dynamic")],
    )
    @pytest.mark.parametrize(
        ("main_steps", "main_output", "error_type"),
        [
            pytest.param([_ASK_ONE], "Anything", PipeValidationErrorType.OPTIONAL_NOT_HANDLED, id="the-result-itself"),
            pytest.param(
                [_ASK_ONE, '{ pipe = "read_anything", result = "read" }'],
                "Text[]",
                PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                id="a-later-step-reading-it-plainly",
            ),
        ],
    )
    async def test_one_value_of_a_condition_open_to_any_outcome_is_refused(
        self, main_steps: list[str], main_output: str, error_type: PipeValidationErrorType, open_output: str, outcome: str
    ) -> None:
        """A condition declaring one `Anything` takes an outcome giving a list, which a request for one value reaches too."""
        route = _condition("route", outcome=outcome, output=open_output)

        refusal = await _refusal(bundle=route + _sequence("main", *main_steps, output=main_output))

        assert refusal.error_type == error_type
        assert refusal.pipe_code == "main"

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
            pytest.param(
                _ROUTE + _parallel("branches", _ASK_ONE, sentence="Text") + _sequence("main", _RUN_BRANCHES, _TAKE_ANSWER, sentence="Text"),
                id="the-parallel-requires-the-input",
            ),
            pytest.param(
                _condition("route", outcome="guess_words", output="Anything")
                + _sequence("main", _ASK_ONE, '{ pipe = "read_anything", result = "read" }', sentence="Text"),
                id="the-caller-of-an-anything-requires-the-input",
            ),
            pytest.param(
                _sequence("inner", '{ pipe = "shout", result = "word" }', output="Text", sentence="Text")
                + _sequence("route", '{ pipe = "inner", result = "shouted" }', '{ pipe = "guess_from_word", result = "words" }')
                + _sequence("main", _ASK_ONE, sentence="Text"),
                id="a-nested-sequence-storing-a-name-requires-the-input",
            ),
        ],
    )
    async def test_one_value_always_there_still_becomes_a_list(self, bundle: str) -> None:
        pipe_output = await _dry_run(bundle=bundle, inputs={"sentence": "hello"})

        assert pipe_output.main_stuff_as_list(item_type=TextContent).nb_items == 1

    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_ROUTE + _sequence("main", '{ pipe = "route", result = "answer" }'), id="a-list"),
            pytest.param(
                _condition("route", outcome="guess_words", output="Anything")
                + _sequence("main", '{ pipe = "route", result = "answer" }', output="Anything"),
                id="an-anything",
            ),
            pytest.param(
                _condition("route", outcome="guess_whatever", output="Dynamic")
                + _sequence("main", '{ pipe = "route", result = "answer" }', output="Anything"),
                id="a-dynamic",
            ),
            pytest.param(
                _ROUTE + _parallel("branches", '{ pipe = "route", result = "answer" }') + _sequence("main", _RUN_BRANCHES, _TAKE_ANSWER),
                id="a-parallel-branch",
            ),
        ],
    )
    async def test_without_a_request_the_skipped_pipe_gives_an_empty_list(self, bundle: str) -> None:
        pipe_output = await _dry_run(bundle=bundle, inputs={})

        content = pipe_output.main_stuff.content
        assert isinstance(content, ListContent)
        assert content.nb_items == 0

    async def test_an_optional_field_takes_a_branch_result_that_may_be_absent(self) -> None:
        pipe_output = await _dry_run(bundle=_ROUTE + _parallel("main", _ASK_ONE, output="OpenReport"), inputs={})

        assert pipe_output.main_stuff.content.smart_dump()["answer"] is None

    async def test_a_single_output_marked_optional_may_be_absent(self) -> None:
        """The remedy the refusal offers: the caller declares that its one value may be absent."""
        pipe_output = await _dry_run(bundle=_ROUTE + _sequence("main", _ASK_ONE, output="Text?"), inputs={})

        assert pipe_output.working_memory.get_optional_main_stuff() is None
