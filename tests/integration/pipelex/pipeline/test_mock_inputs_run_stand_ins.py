"""A dry run on mock inputs gives a step reading the text at an address its method names a stand-in, as a validation does.

The addresses in the inputs the caller gave are read, as in any run.
"""

from pathlib import Path

import pytest
from pytest_mock import MockerFixture, MockType

from pipelex.cli.agent_cli.commands.run._run_core import run_pipeline_core
from pipelex.cli.commands.run._run_core import _execute_run  # pyright: ignore[reportPrivateUsage]
from pipelex.config import get_config
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_output import load_stored_values_of_output
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri import uri_bytes

READ_SCOPE = "org_abc"
NOTE = "Water the plants on Monday."
LETTER = "Dear neighbour, thank you."

_METHOD = """
domain = "answering_letters"
description = "Read a letter beside a note"
main_pipe = "answer"

[pipe.answer]
type = "PipeSequence"
description = "Point at a note, then read it beside the letter"
inputs = {{ letter = "Text", topic = "Text" }}
output = "Text"
steps = [
  {{ pipe = "point_at_note", result = "note" }},
  {{ pipe = "read_both", result = "answer" }},
]

[pipe.point_at_note]
type = "PipeCompose"
description = "Name where the note is"
output = "Text"

[pipe.point_at_note.construct]
url = "{note_url}"

[pipe.read_both]
type = "PipeCompose"
description = "Read the letter and the note"
inputs = {{ letter = "Text", note = "Text", topic = "Text" }}
output = "Text"
template = "{{{{ letter }}}} / {{{{ note }}}} / {{{{ topic }}}}"
"""


_REMINDER_METHOD = """
domain = "reminders"
description = "Read the note a reminder points at"
main_pipe = "remind"

[concept.Reminder]
description = "{note_url}"

[concept.Reminder.structure]
subject = {{ type = "text", description = "What it is about", required = true }}
source = {{ type = "text", description = "Where the note is", default_value = "{note_url}" }}

[pipe.remind]
type = "PipeSequence"
description = "Point at the note of the reminder, then read it"
inputs = {{ reminder = "Reminder" }}
output = "Text"
steps = [
  {{ pipe = "point_at_note", result = "note" }},
  {{ pipe = "read_note", result = "read" }},
]

[pipe.point_at_note]
type = "PipeCompose"
description = "Name where the note is"
inputs = {{ reminder = "Reminder" }}
output = "Text"

[pipe.point_at_note.construct]
url = {{ from = "reminder.source" }}

[pipe.read_note]
type = "PipeCompose"
description = "Read the note"
inputs = {{ note = "Text" }}
output = "Text"
template = "Note: {{{{ note }}}}"
"""


_PLACES_METHOD = """
domain = "places"
description = "Read the note of the first place"
main_pipe = "read_first"

[pipe.read_first]
type = "PipeSequence"
description = "Point at the note of the first place, then read it"
inputs = { places = "JSON" }
output = "Text"
steps = [
  { pipe = "point_at_first", result = "note" },
  { pipe = "read_note", result = "read" },
]

[pipe.point_at_first]
type = "PipeCompose"
description = "Name where the note of the first place is"
inputs = { places = "JSON" }
output = "Text"

[pipe.point_at_first.construct]
url = { template = "{{ places.json_obj.keys() | first }}" }

[pipe.read_note]
type = "PipeCompose"
description = "Read the note"
inputs = { note = "Text" }
output = "Text"
template = "Note: {{ note }}"
"""


_FACTS_METHOD = """
domain = "facts"
description = "Point at the facts"
main_pipe = "point_at_facts"

[pipe.point_at_facts]
type = "PipeCompose"
description = "Name where the facts are"
output = "JSON"

[pipe.point_at_facts.construct]
url = "{note_url}"
mime_type = "text/plain"
"""


def _runner(*, pipe_run_mode: PipeRunMode = PipeRunMode.DRY, mock_inputs: bool = True, read_scope: str | None = None) -> PipelexMTHDSProtocol:
    return PipelexMTHDSProtocol(
        pipe_run_mode=pipe_run_mode,
        execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, mock_inputs=mock_inputs),
        user_id="user_1",
        storage_scope=f"{READ_SCOPE}/run_1",
        read_scope=read_scope,
    )


@pytest.mark.asyncio(loop_scope="class")
class TestMockInputsRunStandIns:
    @pytest.fixture
    def read_spy(self, mocker: MockerFixture) -> MockType:
        """Counts the reads that reach the bytes at an address."""
        return mocker.spy(uri_bytes, "load_bytes_and_mime_type_from_any_uri")

    @pytest.fixture
    def note_url(self, tmp_path: Path) -> str:
        note_path = tmp_path / "note.txt"
        note_path.write_text(NOTE)
        return str(note_path)

    @pytest.mark.parametrize("read_scope", [None, READ_SCOPE])
    async def test_a_step_reading_the_note_the_method_names_gets_a_stand_in(self, note_url: str, read_scope: str | None, read_spy: MockType) -> None:
        for url in (note_url, "pipelex-storage://org_abc/assets/note.txt", "https://example.com/note.txt"):
            response = await _runner(read_scope=read_scope).execute(mthds_contents=[_METHOD.format(note_url=url)])
            assert NOTE not in response.pipe_output.main_stuff_as_str
        assert read_spy.await_count == 0

    async def test_both_command_lines_use_the_stand_ins(self, tmp_path: Path, note_url: str, read_spy: MockType) -> None:
        mthds_content = _METHOD.format(note_url=note_url)
        bundle_path = tmp_path / "answering_letters.mthds"
        bundle_path.write_text(mthds_content)
        for pipe_code in ("answer", "point_at_note"):
            await run_pipeline_core(
                pipe_code, mthds_contents=[mthds_content], dry_run=True, mock_inputs=True, graph=True, output_dir_override=tmp_path / "agent"
            )
            await _execute_run(
                pipe_code=pipe_code,
                bundle_path=str(bundle_path),
                inputs=None,
                save_working_memory=True,
                working_memory_path=None,
                save_main_stuff=True,
                no_pretty_print=False,
                graph=True,
                graph_full_data=True,
                output_dir=str(tmp_path / "human"),
                dry_run=True,
                mock_usage=False,
                mock_inputs=True,
                library_dir=None,
                costs=False,
            )
        assert read_spy.await_count == 0
        saved_paths = [path for path in tmp_path.rglob("*") if path.is_file() and path != tmp_path / "note.txt"]
        assert len(saved_paths) > 1
        assert not [path for path in saved_paths if NOTE in path.read_text(encoding="utf-8")]

    async def test_an_output_naming_an_address_renders_its_stand_in(self, note_url: str, read_spy: MockType) -> None:
        response = await _runner().execute(pipe_code="point_at_note", mthds_contents=[_METHOD.format(note_url=note_url)])
        content = response.pipe_output.main_stuff.content
        output_load = await load_stored_values_of_output(content=content, read_scope=None, storage_provider=get_storage_provider())
        assert output_load.is_loaded
        assert read_spy.await_count == 0

    async def test_a_json_output_renders_its_stand_in_whatever_mime_type_it_declares(self, note_url: str, read_spy: MockType) -> None:
        mthds_content = _FACTS_METHOD.format(note_url=note_url)
        response = await _runner().execute(mthds_contents=[mthds_content])
        content = response.pipe_output.main_stuff.content
        assert isinstance(content, JSONContent)
        assert (content.url, content.mime_type) == (note_url, "text/plain")
        output_load = await load_stored_values_of_output(content=content, read_scope=None, storage_provider=get_storage_provider())
        assert output_load.is_loaded
        assert content.require_json_obj()
        assert read_spy.await_count == 0

    async def test_an_output_naming_a_url_no_reader_takes_leaves_the_run_successful(self) -> None:
        url = "data:text/plain,hello"
        response = await _runner().execute(pipe_code="point_at_note", mthds_contents=[_METHOD.format(note_url=url)])
        content = response.pipe_output.main_stuff.content
        assert isinstance(content, TextContent)
        assert content.url == url

    async def test_a_letter_given_beside_mock_inputs_is_read_and_the_note_the_method_names_is_a_stand_in(
        self, tmp_path: Path, note_url: str, read_spy: MockType
    ) -> None:
        letter_path = tmp_path / "letter.txt"
        letter_path.write_text(LETTER)
        stored_url = await get_storage_provider().store(data=LETTER.encode("utf-8"), key=f"{READ_SCOPE}/assets/letter.txt")
        for letter_url, read_scope in ((str(letter_path), None), (stored_url, READ_SCOPE)):
            read_spy.reset_mock()
            response = await _runner(read_scope=read_scope).execute(
                mthds_contents=[_METHOD.format(note_url=note_url)], inputs={"letter": {"concept": "Text", "content": {"url": letter_url}}}
            )
            answer = response.pipe_output.main_stuff_as_str
            assert LETTER in answer
            assert NOTE not in answer
            assert read_spy.await_count == 1

    async def test_an_address_given_as_a_key_is_read(self, note_url: str, read_spy: MockType) -> None:
        response = await _runner().execute(
            mthds_contents=[_PLACES_METHOD], inputs={"places": {"concept": "JSON", "content": {"json_obj": {note_url: "garden"}}}}
        )
        assert response.pipe_output.main_stuff_as_str == f"Note: {NOTE}"
        assert read_spy.await_count == 1

    @pytest.mark.parametrize("is_source_given", [True, False])
    async def test_a_source_left_to_the_default_of_the_method_is_not_an_address_given(
        self, note_url: str, is_source_given: bool, read_spy: MockType
    ) -> None:
        content = {"subject": "Plants", "source": note_url} if is_source_given else {"subject": "Plants"}
        response = await _runner().execute(
            mthds_contents=[_REMINDER_METHOD.format(note_url=note_url)], inputs={"reminder": {"concept": "Reminder", "content": content}}
        )
        assert (NOTE in response.pipe_output.main_stuff_as_str) is is_source_given
        assert read_spy.await_count == (1 if is_source_given else 0)

    async def test_a_letter_given_outside_the_read_scope_is_refused(self, note_url: str) -> None:
        # The letter is really stored there, so that only the scope can refuse it, never a missing file.
        letter_url = await get_storage_provider().store(data=LETTER.encode("utf-8"), key="org_xyz/assets/letter.txt")
        with pytest.raises(PipelineExecutionError, match="it names a stored file this run may not read"):
            await _runner(read_scope=READ_SCOPE).execute(
                mthds_contents=[_METHOD.format(note_url=note_url)],
                inputs={"letter": {"concept": "Text", "content": {"url": letter_url}}},
            )

    @pytest.mark.parametrize(("pipe_run_mode", "mock_inputs"), [(PipeRunMode.LIVE, True), (PipeRunMode.DRY, False)])
    async def test_a_live_run_and_a_dry_run_on_given_inputs_read_the_note(self, note_url: str, pipe_run_mode: PipeRunMode, mock_inputs: bool) -> None:
        response = await _runner(pipe_run_mode=pipe_run_mode, mock_inputs=mock_inputs).execute(
            mthds_contents=[_METHOD.format(note_url=note_url)], inputs={"letter": LETTER, "topic": "Neighbours"}
        )
        assert response.pipe_output.main_stuff_as_str == f"{LETTER} / {NOTE} / Neighbours"
