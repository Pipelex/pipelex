"""A file a step's slot receives by an http(s) address is judged against the slot's file formats when the runtime fetches
it, on the response's `Content-Type`, else its first bytes, before anything parses it (spec: mthds-format.md, "File
Formats", the first read), in the step's own process and in one the step's constraints were carried to.
"""

from collections.abc import Sequence
from contextvars import Context
from pathlib import Path

import httpx
import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files, make_fetched_input_constraints
from pipelex.pipeline.exceptions import PipelineInputFileFormatError, PipeReceivedFileFormatError
from pipelex.system.entry_file_reads import EntryFileRead, EntryFileReads, entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraints
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.tools.misc.fetched_file_checks import fetched_file_constraints_in_force
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from tests.unit.pipelex.tools.misc.served_response import served_response

CSV_BYTES = Path("tests/data/documents/Team-Scores.csv").read_bytes()
XLSX_BYTES = Path("tests/data/documents/Office-Budget.xlsx").read_bytes()
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# No run setup recorded the run's files, so every file is the caller's.
CALLERS_FILES = EntryFileReads(reads=None)
TABLE_URL = "https://example.com/scores"
# The run's setup recorded the caller's files, and the table is not one of them: an earlier step produced it.
PRODUCED_TABLE = EntryFileReads(reads=[EntryFileRead(url_digest=entry_file_url_digest(url="https://example.com/brief.pdf"), is_read=False)])
CALLERS_TABLE = EntryFileReads(reads=[EntryFileRead(url_digest=entry_file_url_digest(url=TABLE_URL), is_read=False)])


def _memory(*, url: str) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    memory.add_new_stuff(name="table", stuff=StuffFactory.make_stuff(concept=document, content=DocumentContent(url=url), name="table"))
    return memory


def _constraints(
    *, pipe_code: str = "read_scores", formats: Sequence[str] = ("csv",), url: str = TABLE_URL, entry_file_reads: EntryFileReads = CALLERS_FILES
) -> FetchedFileConstraints:
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    return make_fetched_input_constraints(
        pipe_code=pipe_code,
        input_specs=InputStuffSpecs(root={"table": StuffSpec(concept=document, file_formats=list(formats))}),
        working_memory=_memory(url=url),
        entry_file_reads=entry_file_reads,
    )


def _served(*, content: bytes, content_type: str | None) -> httpx.MockTransport:
    headers = {"Content-Type": content_type} if content_type is not None else {}
    return httpx.MockTransport(lambda _request: served_response(content=content, headers=headers))


async def _fetch_workbook(*, url: str = TABLE_URL) -> bytes:
    raw_bytes, _ = await fetch_file_and_content_type_from_url_httpx(url, transport=_served(content=XLSX_BYTES, content_type=XLSX_MEDIA_TYPE))
    return raw_bytes


def _carried_to_another_process(*, constraints: FetchedFileConstraints) -> FetchedFileConstraints:
    """The constraints as another process reads them from the job's metadata a call carried there."""
    run_metadata = RunMetadata(storage_scope="org_abc/mt_1/run_1", read_scope="org_abc", user_id="user", pipeline_run_id="run")
    sent = JobMetadata(run_metadata=run_metadata, fetched_file_constraints=constraints).model_dump_json()
    return JobMetadata.model_validate_json(sent).fetched_file_constraints


@pytest.mark.asyncio(loop_scope="class")
class TestFetchedInputFormats:
    @pytest.mark.parametrize(
        "content_type",
        [
            pytest.param(XLSX_MEDIA_TYPE, id="its-content-type-names-a-workbook"),
            pytest.param("application/octet-stream", id="no-usable-content-type-its-bytes-are-a-workbook"),
        ],
    )
    async def test_a_csv_only_slot_refuses_a_workbook_response_before_it_is_parsed(self, content_type: str):
        with checking_fetched_files(constraints=_constraints()), pytest.raises(PipelineInputFileFormatError) as raised:
            await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=XLSX_BYTES, content_type=content_type))
        assert raised.value.own_error_code == "input.invalid"
        assert raised.value.problem_params() == {"input": "table", "field": "mime_type"}
        assert str(raised.value) == (
            f"Input 'table' of pipe 'read_scores' holds a file in none of the formats its slot takes: mime_type: {XLSX_MEDIA_TYPE} (takes csv)"
        )

    async def test_a_csv_response_passes_a_csv_only_slot(self):
        with checking_fetched_files(constraints=_constraints()):
            raw_bytes, _ = await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=CSV_BYTES, content_type="text/csv"))
        assert raw_bytes == CSV_BYTES

    async def test_a_url_no_slot_receives_is_not_judged(self):
        with checking_fetched_files(constraints=_constraints()):
            assert await _fetch_workbook(url="https://example.com/other") == XLSX_BYTES

    async def test_a_step_with_no_http_file_puts_nothing_in_force(self):
        constraints = _constraints(url="pipelex-storage://org_a/run_1/scores.csv")
        assert constraints == ()
        with checking_fetched_files(constraints=constraints):
            assert fetched_file_constraints_in_force() == ()

    async def test_a_file_a_step_produced_is_refused_as_the_method_s(self):
        with checking_fetched_files(constraints=_constraints(entry_file_reads=PRODUCED_TABLE)), pytest.raises(PipeReceivedFileFormatError) as raised:
            await _fetch_workbook()
        assert raised.value.own_error_code == "pipe.output_invalid"
        assert raised.value.problem_params() == {"pipe": "read_scores", "output_concept": "native.Document", "fields": ["mime_type"]}

    async def test_a_file_the_caller_gave_is_refused_as_the_caller_s(self):
        with checking_fetched_files(constraints=_constraints(entry_file_reads=CALLERS_TABLE)), pytest.raises(PipelineInputFileFormatError) as raised:
            await _fetch_workbook()
        assert raised.value.own_error_code == "input.invalid"

    async def test_a_file_a_plural_slot_holds_twice_is_one_constraint(self):
        memory = WorkingMemoryFactory.make_empty()
        document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
        tables = ListContent[DocumentContent](items=[DocumentContent(url=TABLE_URL), DocumentContent(url=TABLE_URL)])
        memory.add_new_stuff(name="tables", stuff=StuffFactory.make_stuff(concept=document, content=tables, name="tables"))
        constraints = make_fetched_input_constraints(
            pipe_code="read_scores",
            input_specs=InputStuffSpecs(root={"tables": StuffSpec(concept=document, file_formats=["csv"])}),
            working_memory=memory,
            entry_file_reads=CALLERS_FILES,
        )
        assert [constraint.slot_name for constraint in constraints] == ["tables"]

    async def test_a_constraint_holds_what_the_judgment_reads_of_the_value(self):
        memory = WorkingMemoryFactory.make_empty()
        audio = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.AUDIO)
        recording = AudioContent(url="https://example.com/call", mime_type="audio/mpeg", filename="call.mp3")
        memory.add_new_stuff(name="call", stuff=StuffFactory.make_stuff(concept=audio, content=recording, name="call"))
        (constraint,) = make_fetched_input_constraints(
            pipe_code="listen",
            input_specs=InputStuffSpecs(root={"call": StuffSpec(concept=audio, file_formats=["mp3"])}),
            working_memory=memory,
            entry_file_reads=CALLERS_FILES,
        )
        assert constraint.is_recording is True
        assert constraint.declared_mime_type == "audio/mpeg"
        assert constraint.file_name == "call.mp3"
        assert constraint.formats == ("mp3",)
        assert constraint.concept_ref == "native.Audio"


@pytest.mark.asyncio(loop_scope="class")
class TestFetchedInputFormatsInAnotherProcess:
    @pytest.mark.parametrize(
        ("entry_file_reads", "expected_error"),
        [
            pytest.param(CALLERS_TABLE, PipelineInputFileFormatError, id="the-caller-s-file"),
            pytest.param(PRODUCED_TABLE, PipeReceivedFileFormatError, id="a-file-a-step-produced"),
        ],
    )
    async def test_the_refusal_is_the_one_the_step_s_own_process_raises(
        self, entry_file_reads: EntryFileReads, expected_error: type[PipelineInputFileFormatError | PipeReceivedFileFormatError]
    ):
        constraints = _constraints(entry_file_reads=entry_file_reads)
        with checking_fetched_files(constraints=constraints), pytest.raises(expected_error) as raised_here:
            await _fetch_workbook()

        # Another process starts with nothing in force.
        assert Context().run(fetched_file_constraints_in_force) == ()
        assert fetched_file_constraints_in_force() == ()
        assert await _fetch_workbook() == XLSX_BYTES
        carried = _carried_to_another_process(constraints=constraints)
        with checking_fetched_files(constraints=carried), pytest.raises(expected_error) as raised_there:
            await _fetch_workbook()

        assert str(raised_there.value) == str(raised_here.value)
        assert raised_there.value.problem_params() == raised_here.value.problem_params()

    async def test_the_enclosing_pipe_s_constraint_is_carried_and_judged_first(self):
        """The inner step takes a workbook and the pipe enclosing it does not: the refusal names the enclosing pipe."""
        outer = _constraints(pipe_code="main", formats=["csv"])
        inner = _constraints(pipe_code="read_scores", formats=["pdf"])
        with checking_fetched_files(constraints=outer), checking_fetched_files(constraints=inner):
            in_force = fetched_file_constraints_in_force()
        assert [constraint.pipe_code for constraint in in_force] == ["main", "read_scores"]
        assert fetched_file_constraints_in_force() == ()

        with (
            checking_fetched_files(constraints=_carried_to_another_process(constraints=in_force)),
            pytest.raises(PipelineInputFileFormatError, match="of pipe 'main'"),
        ):
            await _fetch_workbook()

    async def test_constraints_carried_into_the_process_that_made_them_are_in_force_once(self):
        constraints = _constraints()
        with (
            checking_fetched_files(constraints=constraints),
            checking_fetched_files(constraints=_carried_to_another_process(constraints=constraints)),
        ):
            assert fetched_file_constraints_in_force() == constraints
