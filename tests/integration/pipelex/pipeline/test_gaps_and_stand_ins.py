"""A dry run on mock inputs over a list with gaps: each batch item reads the address given for it, and a stand-in for one its method names."""

from pathlib import Path

import pytest
from pytest_mock import MockerFixture, MockType

from pipelex.config import get_config
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.stored_value_output import load_stored_values_of_output
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipeline.dry_run_pipeline import dry_run_pipeline
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri import uri_bytes

NOTE = "Water the plants on Monday."
LETTER = "Dear neighbour, thank you."

_METHOD = """
domain = "answering_letters"
description = "Answer letters, some of which may be missing"
main_pipe = "answer_letters"

[pipe.answer_letters]
type = "PipeSequence"
description = "Answers each letter beside a note, then signs each answer"
inputs = {{ letters = "Text?[]", topic = "Text" }}
output = "Text?[]"
steps = [
  {{ pipe = "answer_letter", batch_over = "letters", batch_as = "letter", result = "answers" }},
  {{ pipe = "sign_answer", batch_over = "answers", batch_as = "answer", result = "signed_answers" }},
]

[pipe.answer_letter]
type = "PipeSequence"
description = "Points at a note, then reads it beside the letter"
inputs = {{ letter = "Text", topic = "Text" }}
output = "Text??"
steps = [
  {{ pipe = "point_at_note", result = "note" }},
  {{ pipe = "read_both", result = "answer" }},
]

[pipe.point_at_note]
type = "PipeCompose"
description = "Names where the note is"
output = "Text"

[pipe.point_at_note.construct]
url = "{note_url}"

[pipe.read_both]
type = "PipeCompose"
description = "Reads the letter and the note"
inputs = {{ letter = "Text", note = "Text", topic = "Text" }}
output = "Text"
template = "{{{{ letter }}}} / {{{{ note }}}} / {{{{ topic }}}}"

[pipe.sign_answer]
type = "PipeCompose"
description = "Signs an answer"
inputs = {{ answer = "Text" }}
output = "Text"
template = "{{{{ answer }}}}, signed"

[pipe.point_at_notes]
type = "PipeBatch"
description = "Names where the note of each letter is"
inputs = {{ letters = "Text?[]" }}
output = "Text?[]"
branch_pipe_code = "point_at_note_of"
input_list_name = "letters"
input_item_name = "letter"

[pipe.point_at_note_of]
type = "PipeCondition"
description = "Names where the note of a letter is, whatever the letter says"
inputs = {{ letter = "Text" }}
output = "Text"
expression = "letter.text"
default_outcome = "point_at_note"
outcomes = {{ Hello = "point_at_note" }}
"""

_MISSING_LETTER = {"_absent": True, "variable_name": "letter", "kind": "not_provided", "reason": "The letter never came"}


async def _run(*, mthds_content: str, letters: list[object], pipe_code: str | None = None) -> list[TextContent | GapContent]:
    runner = PipelexMTHDSProtocol(
        pipe_run_mode=PipeRunMode.DRY,
        execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, mock_inputs=True),
    )
    response = await runner.execute(pipe_code=pipe_code, mthds_contents=[mthds_content], inputs={"letters": {"concept": "Text", "content": letters}})
    content = response.pipe_output.main_stuff.content
    output_load = await load_stored_values_of_output(content=content, read_scope=None, storage_provider=get_storage_provider())
    assert output_load.is_loaded
    return response.pipe_output.main_stuff_as_list_with_gaps(item_type=TextContent).items


@pytest.mark.asyncio(loop_scope="class")
class TestGapsAndStandIns:
    @pytest.fixture
    def read_spy(self, mocker: MockerFixture) -> MockType:
        """Counts the reads that reach the bytes at an address."""
        return mocker.spy(uri_bytes, "load_bytes_and_mime_type_from_any_uri")

    @pytest.fixture
    def mthds_content(self, tmp_path: Path) -> str:
        note_path = tmp_path / "note.txt"
        note_path.write_text(NOTE)
        return _METHOD.format(note_url=note_path)

    async def test_a_batch_whose_items_read_a_named_note_validates_without_reading_it(self, mthds_content: str, read_spy: MockType) -> None:
        report = await validate_bundles_in_process(mthds_contents=[mthds_content])
        assert report.graph_spec is not None
        await dry_run_pipeline([mthds_content])
        assert read_spy.await_count == 0

    async def test_each_slot_reads_the_letter_it_was_given_and_a_stand_in_for_the_note(
        self, tmp_path: Path, mthds_content: str, read_spy: MockType
    ) -> None:
        letter_path = tmp_path / "letter.txt"
        letter_path.write_text(LETTER)
        letters: list[object] = [{"url": str(letter_path)}, _MISSING_LETTER, {"text": "Hello"}]

        first, never_came, last = await _run(mthds_content=mthds_content, letters=letters)

        assert isinstance(first, TextContent)
        assert first.require_text().startswith(LETTER)
        assert first.require_text().endswith(", signed")
        assert NOTE not in first.require_text()
        assert isinstance(never_came, GapContent)
        assert not never_came.is_due_to_failure
        assert isinstance(last, TextContent)
        assert last.require_text().startswith("Hello / ")
        assert NOTE not in last.require_text()
        assert read_spy.await_count == 1

    async def test_a_letter_that_cannot_be_read_fails_the_dry_run(self, mthds_content: str) -> None:
        """A dry run tolerates no failure, so an output declared `Text??` leaves no gap for the letter."""
        with pytest.raises(PipelineExecutionError, match="no_such_letter"):
            await _run(mthds_content=mthds_content, letters=[{"text": "Hello"}, {"url": "pipelex-storage://letters/no_such_letter.txt"}])

    async def test_a_list_with_gaps_whose_items_name_the_note_renders_their_stand_ins(self, mthds_content: str, read_spy: MockType) -> None:
        pointed, gap = await _run(mthds_content=mthds_content, letters=[{"text": "Hello"}, _MISSING_LETTER], pipe_code="point_at_notes")
        assert isinstance(pointed, TextContent)
        assert pointed.require_text()
        assert NOTE not in pointed.require_text()
        assert isinstance(gap, GapContent)
        assert read_spy.await_count == 0
