"""A condition's declared output multiplicity fits every pipe it can run, or the method is refused when it loads.

What reads a condition's result, a sequence step or a batch among them, is checked against what the condition declares. One that
declares a single value over an outcome giving a list would let a list through where one value was promised. An open list also takes an
outcome that always gives one value, which the run makes a list of one item (`test_single_value_fulfils_list`).
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.base_exceptions import ValidationErrorItem

_OUTCOME_PIPES = {
    "one_note": "Text",
    "one_note_by_count": "Text[1]",
    "maybe_note": "Text?",
    "any_note": "Anything",
    "many_notes": "Text[]",
    "three_notes": "Text[3]",
    "one_letter": "Letter",
    "many_letters": "Letter[]",
}

_HEAD = """
domain = "note_routing"
description = "Routes a topic to the pipes writing notes about it"
main_pipe = "main"

[concept.Letter]
description = "A letter about a topic"
"""

_OUTCOME_PIPE = """
[pipe.{code}]
type = "PipeLLM"
description = "Writes about a topic"
inputs = {{ topic = "Text" }}
output = "{output}"
prompt = "Write about $topic"
"""

_MAYBE_NOTE = """
[pipe.maybe_note]
type = "PipeCondition"
description = "Writes a note, or nothing"
inputs = { topic = "Text" }
output = "Text?"
expression = "topic"
outcomes = { write = "one_note" }
default_outcome = "continue"
"""

# One `Anything`, which is a list here, as nothing can tell before the run.
_ANY_NOTE = """
[pipe.any_note]
type = "PipeCondition"
description = "Writes whatever its outcome writes"
inputs = { topic = "Text" }
output = "Anything"
expression = "topic"
outcomes = { write = "many_notes" }
default_outcome = "fail"
"""

# What takes the place of `continue` where the outcomes give lists: the notes of a topic nothing was written about.
_NO_NOTE = """
[concept.Silence]
description = "Nothing to say about a topic"

[concept.Silence.structure]
notes = { type = "list", item_type = "concept", item_concept_ref = "native.Text", description = "No note at all" }

[pipe.keep_silent]
type = "PipeLLM"
description = "Says nothing about a topic"
inputs = { topic = "Text" }
output = "Silence"
prompt = "Say nothing about $topic"

[pipe.no_note]
type = "PipeSequence"
description = "Gives the empty list of notes"
inputs = { topic = "Text" }
output = "Text[]"
steps = [
  { pipe = "keep_silent", result = "silence" },
  { from = "silence.notes", result = "notes" },
]
"""

_CALLER = """
[pipe.main]
type = "PipeSequence"
description = "Routes the topic"
inputs = {{ topic = "Text" }}
output = "{output}"
steps = [
  {{ pipe = "route", result = "routed" }},
]
"""


def _condition(*, output: str, outcomes: list[str], default_outcome: str, code: str = "main", topic: str = "Text") -> str:
    """A bundle whose condition declares `output` over the outcome pipes named, each declared as `_OUTCOME_PIPES` says.

    With `topic` optional, an outcome pipe, which reads it plainly, is skipped without it.
    """
    outcome_pipes = "".join(
        _OUTCOME_PIPE.format(code=pipe_code, output=ref) for pipe_code, ref in _OUTCOME_PIPES.items() if pipe_code not in {"maybe_note", "any_note"}
    )
    outcomes_table = ", ".join(f'case_{index} = "{outcome}"' for index, outcome in enumerate(outcomes))
    return f"""{_HEAD}{outcome_pipes}{_MAYBE_NOTE}{_ANY_NOTE}{_NO_NOTE}
[pipe.{code}]
type = "PipeCondition"
description = "Routes the topic"
inputs = {{ topic = "{topic}" }}
output = "{output}"
expression_template = "{{% if topic %}}{{{{ topic }}}}{{% else %}}none{{% endif %}}"
outcomes = {{ {outcomes_table} }}
default_outcome = "{default_outcome}"
"""


_STATIC_ADVICE = (
    "is not declared optional. Declare it as 'Text?' when every outcome pipe gives one value. A list cannot be marked optional, so when they "
    "give lists, map that case to a pipe giving an empty list and declare 'Text[]'. 'Anything?' takes any outcome."
)


async def _refusal(*, bundle: str) -> "tuple[ValidationErrorItem, str]":
    """The one item of the verdict refusing the bundle, with the code its problem carries."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await validate_bundle(mthds_contents=[bundle])
    items = exc_info.value.validation_error_items()
    assert len(items) == 1
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.errors is not None
    assert len(problem.errors) == 1
    return items[0], problem.errors[0].code


@pytest.mark.asyncio(loop_scope="class")
class TestPipeConditionOutputMultiplicity:
    @pytest.mark.parametrize(
        ("bundle", "message", "expected"),
        [
            pytest.param(
                _condition(output="Text", outcomes=["many_notes"], default_outcome="many_notes"),
                (
                    "PipeCondition 'main' declares its output as 'Text', but its outcome pipe 'many_notes' gives 'Text[]'. Declare the "
                    "condition's output as 'Text[]'."
                ),
                "list",
                id="one-value-over-a-list",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["many_notes"], default_outcome="one_note"),
                "gives 'Text[]'. Declare the condition's output as 'Text[]'.",
                "list",
                id="one-value-over-a-mix",
            ),
            pytest.param(
                _condition(output="Text[3]", outcomes=["one_note"], default_outcome="fail"),
                "gives 'Text'. Declare the condition's output as 'Text'.",
                "single",
                id="a-fixed-count-over-one-value",
            ),
            pytest.param(
                _condition(output="Text[3]", outcomes=["three_notes"], default_outcome="one_note"),
                "gives 'Text'. Declare the condition's output as 'Text[]'.",
                "single",
                id="a-fixed-count-over-a-mix",
            ),
            pytest.param(
                _condition(output="Text[]", outcomes=["many_notes"], default_outcome="maybe_note"),
                (
                    "PipeCondition 'main' declares its output as 'Text[]', but its outcome pipe 'maybe_note' gives 'Text?', which may be absent, "
                    "and an absent value is not an empty list. Declare the condition's output as 'Anything?', which takes any outcome, or make "
                    "every outcome give a list, and declare it as 'Text[]'."
                ),
                "single",
                id="a-list-over-a-mix-one-optional",
            ),
            pytest.param(
                _condition(output="Text[]", outcomes=["one_note"], default_outcome="fail", topic="Text?"),
                "gives 'Text' and may be skipped, its result then absent, and an absent value is not an empty list. Declare the condition's output "
                "as 'Text?'.",
                "single",
                id="a-list-over-one-value-skipped-without-the-topic",
            ),
            pytest.param(
                _condition(output="Anything[]", outcomes=["any_note"], default_outcome="many_notes"),
                (
                    "gives 'Anything', which may itself be a list. Declare the condition's output as 'Anything', which takes any outcome, or make "
                    "every outcome give a list, and declare it as 'Anything[]'."
                ),
                "single",
                id="a-list-of-anything-over-one-anything",
            ),
            pytest.param(
                _condition(output="Text[]", outcomes=["maybe_note"], default_outcome="fail"),
                "gives 'Text?', which may be absent, and an absent value is not an empty list. Declare the condition's output as 'Text?'.",
                "single",
                id="a-list-over-one-optional-value",
            ),
            pytest.param(
                _condition(output="Text[3]", outcomes=["many_notes"], default_outcome="fail"),
                "gives 'Text[]'. Declare the condition's output as 'Text[]'.",
                "list",
                id="a-fixed-count-over-an-open-list",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["three_notes"], default_outcome="fail"),
                "gives 'Text[3]'. Declare the condition's output as 'Text[]'.",
                "list",
                id="one-value-over-a-fixed-count",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["three_notes"], default_outcome="many_notes"),
                "gives 'Text[]'. Declare the condition's output as 'Text[]'.",
                "list",
                id="one-value-over-a-fixed-count-and-an-open-list",
            ),
            pytest.param(
                _condition(output="Text", outcomes=["many_letters"], default_outcome="many_notes"),
                "Declare the condition's output as 'Anything[]'.",
                "list",
                id="one-value-over-lists-of-different-concepts",
            ),
            pytest.param(
                # What `continue` asks for, `?`, is there, and no list can carry it.
                _condition(output="Text?", outcomes=["many_notes"], default_outcome="continue"),
                (
                    "PipeCondition 'main' declares its output as 'Text?', but its outcome pipe 'many_notes' gives 'Text[]'. Declare the "
                    "condition's output as 'Anything?', which takes any outcome, or replace 'continue' with a pipe giving an empty list, and "
                    "declare it as 'Text[]'."
                ),
                "list",
                id="an-optional-value-over-a-list-beside-continue",
            ),
        ],
    )
    async def test_an_outcome_of_another_multiplicity_is_refused(
        self, load_empty_library: Callable[[], str], bundle: str, message: str, expected: str
    ) -> None:
        load_empty_library()

        refusal, error_code = await _refusal(bundle=bundle)

        assert message in refusal.message
        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        assert error_code == CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH
        assert refusal.pipe_code == "main"
        assert refusal.suggested_fix is None
        assert refusal.params is not None
        assert refusal.params["expected"] == expected

    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_condition(output="Text", outcomes=["one_note"], default_outcome="one_note_by_count"), id="one-value-or-a-count-of-one"),
            pytest.param(_condition(output="Text[]", outcomes=["many_notes"], default_outcome="three_notes"), id="an-open-list-over-any-list"),
            pytest.param(_condition(output="Text[3]", outcomes=["three_notes"], default_outcome="fail"), id="a-fixed-count-over-the-same-count"),
            pytest.param(_condition(output="Anything", outcomes=["many_notes"], default_outcome="one_letter"), id="anything-over-any-outcome"),
            pytest.param(
                _condition(output="Anything[]", outcomes=["many_notes"], default_outcome="many_letters"), id="a-list-of-anything-over-lists"
            ),
            pytest.param(_condition(output="Text[]", outcomes=["many_notes"], default_outcome="one_note"), id="an-open-list-over-a-mix"),
            pytest.param(_condition(output="Text[]", outcomes=["one_note"], default_outcome="one_note_by_count"), id="an-open-list-over-one-value"),
            pytest.param(_condition(output="Anything[]", outcomes=["many_letters"], default_outcome="one_note"), id="a-list-of-anything-over-a-mix"),
            pytest.param(_condition(output="Anything?", outcomes=["many_notes"], default_outcome="continue"), id="anything-optional-beside-continue"),
            pytest.param(_condition(output="Text?", outcomes=["one_note"], default_outcome="continue"), id="an-optional-value-beside-continue"),
        ],
    )
    async def test_outcomes_fitting_the_declared_multiplicity_load(self, load_empty_library: Callable[[], str], bundle: str) -> None:
        load_empty_library()

        result = await validate_bundle(mthds_contents=[bundle])

        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize(
        ("declared", "outcomes", "default_outcome", "advised", "advised_outcomes", "topic"),
        [
            pytest.param("Text", ["many_notes"], "fail", "Text[]", None, "Text", id="lists"),
            pytest.param("Text", ["three_notes"], "fail", "Text[]", None, "Text", id="lists-of-a-fixed-count"),
            pytest.param("Text?", ["many_notes"], "fail", "Text[]", None, "Text", id="lists-declared-optional"),
            pytest.param("Text", ["many_notes"], "many_letters", "Anything[]", None, "Text", id="lists-of-different-concepts"),
            pytest.param("Text[3]", ["one_note"], "fail", "Text", None, "Text", id="single-values"),
            pytest.param("Text[3]", ["one_note"], "one_letter", "Anything", None, "Text", id="single-values-of-different-concepts"),
            pytest.param("Text[]", ["maybe_note"], "fail", "Text?", None, "Text", id="single-values-one-optional"),
            pytest.param("Text[]", ["one_note"], "fail", "Text?", None, "Text?", id="single-values-one-skipped-without-the-topic"),
            pytest.param("Text", ["many_notes"], "one_note", "Text[]", None, "Text", id="a-mix"),
            pytest.param("Text?", ["many_notes"], "one_note", "Text[]", None, "Text", id="a-mix-declared-optional"),
            pytest.param("Text", ["many_notes"], "one_letter", "Anything[]", None, "Text", id="a-mix-of-different-concepts"),
            pytest.param("Text[3]", ["three_notes"], "one_note", "Text[]", None, "Text", id="a-mix-over-a-fixed-count"),
            pytest.param("Anything[]", ["many_notes"], "any_note", "Anything", None, "Text", id="a-mix-one-anything"),
            pytest.param("Anything[]", ["any_note"], "fail", "Anything", None, "Text", id="one-anything"),
            pytest.param("Text[]", ["many_notes"], "maybe_note", "Text[]", ["many_notes"], "Text", id="a-mix-one-optional-made-lists"),
            pytest.param("Text", ["many_notes"], "maybe_note", "Anything?", None, "Text", id="a-mix-one-optional"),
            pytest.param("Text", ["many_notes"], "one_note", "Anything?", None, "Text?", id="a-mix-one-skipped-without-the-topic"),
            pytest.param("Text?", ["many_notes"], "continue", "Anything?", None, "Text", id="lists-beside-continue"),
            pytest.param("Text?", ["many_notes"], "continue", "Text[]", ["many_notes", "no_note"], "Text", id="lists-in-place-of-continue"),
            pytest.param("Text?", ["many_notes", "one_note"], "continue", "Anything?", None, "Text", id="a-mix-beside-continue"),
            pytest.param(
                "Text?",
                ["many_notes", "one_note"],
                "continue",
                "Text[]",
                ["many_notes", "one_note", "no_note"],
                "Text",
                id="a-mix-in-place-of-continue",
            ),
        ],
    )
    async def test_following_the_advice_loads(
        self,
        load_empty_library: Callable[[], str],
        declared: str,
        outcomes: list[str],
        default_outcome: str,
        advised: str,
        advised_outcomes: list[str] | None,
        topic: str,
    ) -> None:
        """The advice names the declaration, and the bundle changed as it says loads: no advice leads to another refusal."""
        load_empty_library()

        refusal, _ = await _refusal(bundle=_condition(output=declared, outcomes=outcomes, default_outcome=default_outcome, topic=topic))

        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
        advice = refusal.message.split("Declare the condition's output as", maxsplit=1)[1]
        assert f" '{advised}'" in advice
        assert (", and declare it as" in advice) == ("which takes any outcome" in advice)
        assert ("'continue'" in advice) == (default_outcome == "continue")

        repaired_outcomes = advised_outcomes or outcomes
        repaired = _condition(
            output=advised, outcomes=repaired_outcomes, default_outcome=repaired_outcomes[0] if advised_outcomes else default_outcome, topic=topic
        )
        load_empty_library()
        result = await validate_bundle(mthds_contents=[repaired])
        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize(
        ("declared", "advice"),
        [
            ("Text", _STATIC_ADVICE),
            ("Text[]", _STATIC_ADVICE),
            ("Anything", "is not declared optional. Declare it as 'Anything?'."),
            ("Anything[]", "is not declared optional. Declare it as 'Anything?'."),
        ],
    )
    @pytest.mark.parametrize(
        ("advised", "outcomes", "default_outcome"),
        [
            pytest.param("Text?", ["one_note"], "continue", id="single-values"),
            pytest.param("Text[]", ["many_notes"], "no_note", id="lists-in-place-of-continue"),
            pytest.param("Text[]", ["one_note"], "no_note", id="single-values-made-lists-in-place-of-continue"),
            pytest.param("Anything?", ["many_notes"], "continue", id="lists"),
            pytest.param("Anything?", ["many_notes", "one_letter"], "continue", id="a-mix"),
        ],
    )
    async def test_following_the_advice_given_to_continue_loads(
        self, load_empty_library: Callable[[], str], declared: str, advice: str, advised: str, outcomes: list[str], default_outcome: str
    ) -> None:
        """A condition that can continue without declaring `?` is told what loads for single values, for lists and for any outcome."""
        load_empty_library()

        refusal, _ = await _refusal(bundle=_condition(output=declared, outcomes=outcomes, default_outcome="continue"))

        assert refusal.error_type == PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
        assert refusal.message.endswith(advice)

        load_empty_library()
        result = await validate_bundle(mthds_contents=[_condition(output=advised, outcomes=outcomes, default_outcome=default_outcome)])
        assert "main" in {pipe.code for pipe in result.pipes}

    async def test_the_condition_is_refused_before_the_sequence_ending_with_it(self, load_empty_library: Callable[[], str]) -> None:
        """The sequence, right to declare a list, would otherwise be told, with a fix applied without asking, to declare one value."""
        load_empty_library()
        condition = _condition(output="Text", outcomes=["many_notes"], default_outcome="fail", code="route")
        head, pipes = condition.split("[pipe.one_note]", maxsplit=1)

        refusal, _ = await _refusal(bundle=f"{head}{_CALLER.format(output='Text[]')}\n[pipe.one_note]{pipes}")

        assert refusal.pipe_code == "route"
        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
