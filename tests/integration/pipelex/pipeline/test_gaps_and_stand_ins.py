"""A dry run on mock inputs over a list with gaps: each batch item reads the address given for it, and a stand-in for one its method names."""

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pytest_mock import MockerFixture, MockType

from pipelex.config import get_config
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.stored_value_output import load_stored_values_of_output
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipeline.dry_run_pipeline import dry_run_pipeline
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri import uri_bytes

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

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

# Each reader gets the letters, the notes the method names for them and the scans it names for them, all with their gaps.
_READERS_METHOD = '''
domain = "reading_letters"
description = "Read a list of letters, some of which may be missing, beside the files the method names for them"
main_pipe = "read_letters"

[pipe.read_letters]
type = "PipeSequence"
description = "Points at a note and a scan for each letter, then reads them all"
inputs = {{ letters = "Text?[]", topic = "Text" }}
output = "Text"
steps = [
  {{ pipe = "point_at_note", batch_over = "letters", batch_as = "letter", result = "notes" }},
  {{ pipe = "point_at_scan", batch_over = "letters", batch_as = "letter", result = "scans" }},
  {{ pipe = "summarize", result = "summary" }},
  {{ pipe = "list_letters", result = "listing" }},
]

[pipe.point_at_note]
type = "PipeCondition"
description = "Names where the note of a letter is, whatever the letter says"
inputs = {{ letter = "Text" }}
output = "Text?"
expression = "letter.text"
default_outcome = "name_note"
outcomes = {{ Hello = "name_note" }}

[pipe.name_note]
type = "PipeCompose"
description = "Names where the note is"
output = "Text"

[pipe.name_note.construct]
url = "{note_url}"

[pipe.point_at_scan]
type = "PipeCondition"
description = "Names where the scan of a letter is, whatever the letter says"
inputs = {{ letter = "Text" }}
output = "Document?"
expression = "letter.text"
default_outcome = "name_scan"
outcomes = {{ Hello = "name_scan" }}

[pipe.name_scan]
type = "PipeCompose"
description = "Names where the scan is"
output = "Document"

[pipe.name_scan.construct]
url = "{scan_url}"

[pipe.summarize]
type = "PipeLLM"
description = "Summarizes the letters beside their notes and scans"
inputs = {{ letters = "Text?[]", notes = "Text?[]", scans = "Document?[]" }}
output = "Text"
prompt = """
@letters
{{% for note in notes %}}{{% if note %}}{{{{ note.text }}}}{{% else %}}no note{{% endif %}}
{{% endfor %}}
$scans
"""

[pipe.list_letters]
type = "PipeCompose"
description = "Lists the letters and their notes"
inputs = {{ letters = "Text?[]", notes = "Text?[]", summary = "Text", topic = "Text" }}
output = "Text"
template = """
{{% for letter in letters %}}{{% if letter %}}[{{{{ letter }}}}]{{% else %}}[gone]{{% endif %}}{{% endfor %}}
{{% for note in notes %}}{{% if note %}}<{{{{ note }}}}>{{% else %}}<none>{{% endif %}}{{% endfor %}}
{{{{ summary }}}} {{{{ topic }}}}
"""
'''

_MISSING_LETTER = {"_absent": True, "variable_name": "letter", "kind": "not_provided", "reason": "The letter never came"}


async def _execute(*, mthds_content: str, letters: list[object], pipe_code: str | None = None) -> PipelexRunResultExecute:
    runner = PipelexMTHDSProtocol(
        pipe_run_mode=PipeRunMode.DRY,
        execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, mock_inputs=True),
    )
    return await runner.execute(pipe_code=pipe_code, mthds_contents=[mthds_content], inputs={"letters": {"concept": "Text", "content": letters}})


async def _run(*, mthds_content: str, letters: list[object], pipe_code: str | None = None) -> list[TextContent | GapContent]:
    response = await _execute(mthds_content=mthds_content, letters=letters, pipe_code=pipe_code)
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

    async def test_a_letter_that_cannot_be_read_leaves_a_gap_in_a_live_run_and_fails_the_dry_run(self, tmp_path: Path, mthds_content: str) -> None:
        """A dry run tolerates no failure, even one that an output declared `Text??` turns into a gap in a live run."""
        letter_path = tmp_path / "letter.txt"
        letter_path.write_bytes(b"\xff\xfe not a text")
        letters: list[object] = [{"text": "Hello"}, {"url": str(letter_path)}]

        inputs: PipelineInputs = {"letters": {"concept": "Text", "content": letters}, "topic": "Neighbours"}
        response = await PipelexMTHDSProtocol().execute(mthds_contents=[mthds_content], inputs=inputs)
        answered, unreadable = response.pipe_output.main_stuff_as_list_with_gaps(item_type=TextContent).items
        assert isinstance(answered, TextContent)
        assert isinstance(unreadable, GapContent)
        assert unreadable.is_due_to_failure

        with pytest.raises(PipelineExecutionError, match="not UTF-8"):
            await _run(mthds_content=mthds_content, letters=letters)

    async def test_a_list_with_gaps_whose_items_name_the_note_renders_their_stand_ins(self, mthds_content: str, read_spy: MockType) -> None:
        pointed, gap = await _run(mthds_content=mthds_content, letters=[{"text": "Hello"}, _MISSING_LETTER], pipe_code="point_at_notes")
        assert isinstance(pointed, TextContent)
        assert pointed.require_text()
        assert NOTE not in pointed.require_text()
        assert isinstance(gap, GapContent)
        assert read_spy.await_count == 0

    async def test_templates_and_prompts_over_lists_with_gaps_read_no_file_the_method_names(self, tmp_path: Path, read_spy: MockType) -> None:
        note_path = tmp_path / "note.txt"
        note_path.write_text(NOTE)
        letter_path = tmp_path / "letter.txt"
        letter_path.write_text(LETTER)
        mthds_content = _READERS_METHOD.format(note_url=note_path, scan_url=tmp_path / "no_such_scan.pdf")
        await validate_bundles_in_process(mthds_contents=[mthds_content])
        await dry_run_pipeline([mthds_content])
        assert read_spy.await_count == 0

        letters: list[object] = [{"url": str(letter_path)}, _MISSING_LETTER, {"text": "Hello"}]
        response = await _execute(mthds_content=mthds_content, letters=letters)

        listed_letters, listed_notes = response.pipe_output.main_stuff_as_str.strip().splitlines()[:2]
        assert listed_letters == f"[{LETTER}][gone][Hello]"
        assert listed_notes.count("<none>") == 1
        assert NOTE not in listed_notes
        # The prompt and the template each read the letter given by its address, whose text the first read keeps.
        assert read_spy.await_count == 1
