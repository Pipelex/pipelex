"""A skipped sequence whose result is stored under a name its own steps store too.

Its result is the last thing a sequence stores, so it holds the name when the sequence runs. It holds it when the sequence is
skipped as well: the absence of the inner step's value does not take the place of the sequence's empty list.
"""

import pytest

from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.list_content import ListContent
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

_OPERATORS = """
domain = "lifted_name"
description = "A skipped sequence sharing a name with its steps"
main_pipe = "main"

[pipe.shout]
type = "PipeCompose"
description = "Writes a sentence louder"
inputs = { sentence = "Text" }
output = "Text"
template = "$sentence!"

[pipe.shout_word]
type = "PipeCompose"
description = "Writes a word louder"
inputs = { word = "Text" }
output = "Text"
template = "$word!"
"""

_SHOUT_AS_WORDS = '{ pipe = "shout", result = "words" }'
_CALL_AS_WORDS = '{ pipe = "skipped", result = "words" }'


def _sequence(code: str, *steps: str, output: str, sentence: str) -> str:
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


async def _run_without_sentence(*, bundle: str, mode: PipeRunMode) -> PipeOutput:
    """Every pipe is skipped, or runs over an empty list, so a live run calls no model."""
    response = await PipelexMTHDSProtocol(pipe_run_mode=mode).execute(mthds_contents=[_OPERATORS + bundle], inputs={})
    return response.pipe_output


@pytest.mark.parametrize("mode", [pytest.param(PipeRunMode.DRY, id="dry"), pytest.param(PipeRunMode.LIVE, id="live")])
@pytest.mark.asyncio(loop_scope="class")
class TestLiftedOutputSharingAName:
    @pytest.mark.parametrize(
        ("skipped_steps", "later_steps"),
        [
            pytest.param([_SHOUT_AS_WORDS], [], id="the-last-inner-step"),
            pytest.param([_SHOUT_AS_WORDS, '{ pipe = "shout", result = "louder" }'], [], id="an-earlier-inner-step"),
            pytest.param(
                [_SHOUT_AS_WORDS],
                ['{ pipe = "shout_word", batch_over = "words", batch_as = "word", result = "louder" }'],
                id="read-by-a-later-batch",
            ),
        ],
    )
    async def test_a_skipped_sequence_keeps_its_empty_list(self, skipped_steps: list[str], later_steps: list[str], mode: PipeRunMode) -> None:
        """Regression: the name held the absence of the inner step's value, so the run ended absent and a later batch failed."""
        bundle = _sequence("skipped", *skipped_steps, output="Text[]", sentence="Text") + _sequence(
            "main", _CALL_AS_WORDS, *later_steps, output="Text[]", sentence="Text?"
        )

        pipe_output = await _run_without_sentence(bundle=bundle, mode=mode)

        for stuff in (pipe_output.working_memory.resolve_stuff("words"), pipe_output.working_memory.resolve_main_stuff()):
            assert not isinstance(stuff, AbsenceRecord)
            content = stuff.content
            assert isinstance(content, ListContent)
            assert content.nb_items == 0

    async def test_a_skipped_sequence_giving_one_value_records_its_absence(self, mode: PipeRunMode) -> None:
        bundle = _sequence("skipped", _SHOUT_AS_WORDS, output="Text?", sentence="Text") + _sequence(
            "main", _CALL_AS_WORDS, output="Text?", sentence="Text?"
        )

        pipe_output = await _run_without_sentence(bundle=bundle, mode=mode)

        for record in (pipe_output.working_memory.resolve_stuff("words"), pipe_output.working_memory.resolve_main_stuff()):
            assert isinstance(record, AbsenceRecord)
            assert record.variable_name == "words"
            assert record.kind == AbsenceKind.SKIPPED
            assert record.producing_pipe == "skipped"
            assert record.reason == "skipped because input 'sentence' is absent"
            assert record.upstream is not None
            assert record.upstream.variable_name == "sentence"
            assert record.upstream.kind == AbsenceKind.NOT_PROVIDED
