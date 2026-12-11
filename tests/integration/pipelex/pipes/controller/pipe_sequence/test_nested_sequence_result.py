from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple

import pytest

from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_library_manager
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.system.pipe_run_mode import PipeRunMode

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

_DOMAIN = "reply_desk"
_MAIN_PIPE = "answer_letter"

# Two outcome sequences, each ending in a result of its own, a condition choosing one by the letter, and a reader of the
# condition step's result. A step running a nested sequence, or a condition whose outcome is one, must store the nested
# sequence's output under the step's own result name, besides what the nested steps store.
_SHARED_PIPES = """
[pipe.draft_notes]
type = "PipeCompose"
description = "Writes notes on a letter"
inputs = { letter = "Text" }
output = "Text"
template = "Notes on $letter"

[pipe.write_invitation]
type = "PipeCompose"
description = "Writes an invitation from notes"
inputs = { notes = "Text" }
output = "Text"
template = "Invitation after $notes"

[pipe.write_rejection]
type = "PipeCompose"
description = "Writes a rejection from notes"
inputs = { notes = "Text" }
output = "Text"
template = "Rejection after $notes"

[pipe.invite]
type = "PipeSequence"
description = "Writes notes, then an invitation"
inputs = { letter = "Text" }
output = "Text"
steps = [
  { pipe = "draft_notes", result = "notes" },
  { pipe = "write_invitation", result = "invitation" },
]

[pipe.reject]
type = "PipeSequence"
description = "Writes notes, then a rejection"
inputs = { letter = "Text" }
output = "Text"
steps = [
  { pipe = "draft_notes", result = "notes" },
  { pipe = "write_rejection", result = "rejection" },
]

[pipe.route_letter]
type = "PipeCondition"
description = "Invites or rejects the author of a letter, as the letter says"
inputs = { letter = "Text" }
output = "Text"
expression = "letter"
default_outcome = "fail"

[pipe.route_letter.outcomes]
invite = "invite"
reject = "reject"

[pipe.keep_draft]
type = "PipeSequence"
description = "Keeps the draft handed over, when one is"
inputs = { draft = "Text?" }
output = "Text?"
steps = [
  { from = "draft", result = "kept" },
]

[pipe.polish_reply]
type = "PipeCompose"
description = "Polishes a reply"
inputs = { routed = "Text" }
output = "Text"
template = "Polished: $routed"
"""


def _bundle(*, inputs: str, output: str, steps: list[str], extra_pipes: str = "") -> str:
    """The bundle whose main pipe is a sequence of `steps`."""
    steps_text = "".join(f"  {step},\n" for step in steps)
    return (
        f'domain = "{_DOMAIN}"\n'
        'description = "Answering letters"\n'
        f'main_pipe = "{_MAIN_PIPE}"\n'
        f"{_SHARED_PIPES}{extra_pipes}\n"
        f"[pipe.{_MAIN_PIPE}]\n"
        'type = "PipeSequence"\n'
        'description = "Answers a letter"\n'
        f"inputs = {{ {inputs} }}\n"
        f'output = "{output}"\n'
        "steps = [\n"
        f"{steps_text}"
        "]\n"
    )


_POLISH_STEP = '{ pipe = "polish_reply", result = "reply" }'

# The main sequence batching `answer_one_letter`, a sequence routing one letter, over the letters it is given.
_ANSWER_ONE_LETTER = """
[pipe.answer_one_letter]
type = "PipeSequence"
description = "Routes one letter, then polishes the reply"
inputs = { letter = "Text" }
output = "Text"
steps = [
  { pipe = "route_letter", result = "routed" },
  { pipe = "polish_reply", result = "reply" },
]
"""


class NestedResultShape(NamedTuple):
    """A main sequence whose step stores a nested sequence's output under `routed`, and the runs it must answer."""

    mthds_content: str
    # Each run: its inputs, and the text of the main sequence's output.
    runs: list[tuple["PipelineInputs", str]]


_SHAPES = [
    pytest.param(
        NestedResultShape(
            mthds_content=_bundle(inputs='letter = "Text"', output="Text", steps=['{ pipe = "invite", result = "routed" }', _POLISH_STEP]),
            runs=[({"letter": "hello"}, "Polished: Invitation after Notes on hello")],
        ),
        id="a-nested-sequence-step",
    ),
    pytest.param(
        NestedResultShape(
            mthds_content=_bundle(inputs='letter = "Text"', output="Text", steps=['{ pipe = "route_letter", result = "routed" }', _POLISH_STEP]),
            runs=[
                ({"letter": "invite"}, "Polished: Invitation after Notes on invite"),
                ({"letter": "reject"}, "Polished: Rejection after Notes on reject"),
            ],
        ),
        id="a-condition-whose-outcomes-are-sequences",
    ),
]


def _load_main_sequence(*, mthds_content: str, library_id: str) -> PipeSequence:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="replies.mthds")
    pipes = get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    sequences = [pipe for pipe in pipes if isinstance(pipe, PipeSequence) and pipe.code == _MAIN_PIPE]
    assert len(sequences) == 1
    return sequences[0]


async def _run(*, mthds_content: str, inputs: "PipelineInputs", run_mode: PipeRunMode = PipeRunMode.LIVE) -> WorkingMemory:
    response = await PipelexMTHDSProtocol(pipe_run_mode=run_mode).execute(mthds_contents=[mthds_content], inputs=inputs)
    return response.pipe_output.working_memory


class TestNestedSequenceResult:
    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize("shape", _SHAPES)
    async def test_the_step_result_holds_the_nested_sequence_output(self, load_empty_library: Callable[[], str], shape: NestedResultShape) -> None:
        """Regression (L-261005-675170): the outer step's result holds the nested sequence's output, beside the nested steps' own results,
        and every name the typed flow says the main sequence always stores is in its memory after the run.
        """
        main_sequence = _load_main_sequence(mthds_content=shape.mthds_content, library_id=load_empty_library())
        always_written_names = {name for name, memory_write in main_sequence.memory_writes().items() if memory_write.is_always_written}
        assert "routed" in always_written_names

        for inputs, expected_output in shape.runs:
            memory = await _run(mthds_content=shape.mthds_content, inputs=inputs)

            assert memory.get_main_stuff().as_str == expected_output
            nested_result_name = "rejection" if "Rejection" in expected_output else "invitation"
            assert memory.get_stuff(nested_result_name).as_str == memory.get_stuff("routed").as_str
            assert memory.list_missing_names(names=always_written_names) == []

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize("shape", _SHAPES)
    async def test_the_dry_run_reads_the_step_result(self, shape: NestedResultShape) -> None:
        """Regression (L-261005-675170): the dry run of a step reading the result of a nested sequence step no longer fails as
        `pipe.input_unresolved`.
        """
        await validate_bundle(mthds_contents=[shape.mthds_content], mthds_sources=["replies.mthds"])

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_a_batch_over_a_branch_routing_to_sequences(self, run_mode: PipeRunMode) -> None:
        """Regression (L-261005-675170): a batch whose branch reads the result of a condition step whose outcomes are sequences
        runs, live and dry, and validates.
        """
        mthds_content = _bundle(
            inputs='letters = "Text[]"',
            output="Text[]",
            steps=['{ pipe = "answer_one_letter", batch_over = "letters", batch_as = "letter", result = "replies" }'],
            extra_pipes=_ANSWER_ONE_LETTER,
        )
        await validate_bundle(mthds_contents=[mthds_content], mthds_sources=["replies.mthds"])

        letters: PipelineInputs = {"letters": ["invite", "reject"]}
        memory = await _run(mthds_content=mthds_content, inputs=letters, run_mode=run_mode)

        replies = memory.main_stuff_as_list(item_type=TextContent).items
        assert len(replies) == 2
        if run_mode.is_live:
            assert [reply.text for reply in replies] == [
                "Polished: Invitation after Notes on invite",
                "Polished: Rejection after Notes on reject",
            ]

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_stale_value_under_the_step_result_is_replaced(self) -> None:
        """Regression (L-261005-675170): when an earlier step stored the step's result name, the step after the nested sequence reads
        the nested sequence's output, never the earlier value.
        """
        mthds_content = _bundle(
            inputs='letter = "Text"',
            output="Text",
            steps=['{ pipe = "draft_notes", result = "routed" }', '{ pipe = "invite", result = "routed" }', _POLISH_STEP],
        )

        memory = await _run(mthds_content=mthds_content, inputs={"letter": "hello"})

        assert memory.get_main_stuff().as_str == "Polished: Invitation after Notes on hello"

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    @pytest.mark.parametrize(
        ("pipe_code", "expected_output"),
        [
            pytest.param("invite", "Invitation after Notes on hello", id="a-nested-sequence-step"),
            pytest.param("draft_notes", "Notes on hello", id="an-operator-step"),
        ],
    )
    async def test_a_step_result_named_main_stuff(self, run_mode: PipeRunMode, pipe_code: str, expected_output: str) -> None:
        """Regression: a step whose result is named `main_stuff` stores its output as the main stuff, rather than failing to alias
        `main_stuff` to itself.
        """
        mthds_content = _bundle(inputs='letter = "Text"', output="Text", steps=[f'{{ pipe = "{pipe_code}", result = "main_stuff" }}'])

        memory = await _run(mthds_content=mthds_content, inputs={"letter": "hello"}, run_mode=run_mode)

        assert "main_stuff" in memory.root
        if run_mode.is_live:
            assert memory.get_main_stuff().as_str == expected_output

    @pytest.mark.asyncio(loop_scope="class")
    async def test_an_absent_nested_output_replaces_a_stale_value(self) -> None:
        """Regression (L-261005-675170): a nested sequence whose output is absent resolves the step's result as absent, rather than
        leaving the value an earlier step stored under that name for the next step to read.
        """
        mthds_content = _bundle(
            inputs='letter = "Text", draft = "Text?"',
            output="Text?",
            steps=['{ pipe = "draft_notes", result = "routed" }', '{ pipe = "keep_draft", result = "routed" }', _POLISH_STEP],
        )

        memory = await _run(mthds_content=mthds_content, inputs={"letter": "hello"})
        assert isinstance(memory.resolve_stuff("routed"), AbsenceRecord)
        assert isinstance(memory.resolve_main_stuff(), AbsenceRecord)

        memory = await _run(mthds_content=mthds_content, inputs={"letter": "hello", "draft": "my draft"})
        assert memory.get_main_stuff().as_str == "Polished: my draft"
