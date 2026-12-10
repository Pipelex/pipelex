"""A file a step's slot receives by an http(s) address is judged against the slot's file formats when the runtime fetches
it, on the response's `Content-Type`, else its first bytes, before anything parses it (spec: mthds-format.md, "File
Formats", the first read).
"""

from pathlib import Path

import httpx
import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipe_machinery.received_file_formats import make_fetched_input_check
from pipelex.pipeline.exceptions import PipelineInputFileFormatError, PipeReceivedFileFormatError
from pipelex.system.entry_file_reads import EntryFileRead, EntryFileReads, entry_file_url_digest
from pipelex.tools.misc.fetched_file_checks import checking_fetched_files
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from tests.unit.pipelex.tools.misc.served_response import served_response

CSV_BYTES = Path("tests/data/documents/Team-Scores.csv").read_bytes()
XLSX_BYTES = Path("tests/data/documents/Office-Budget.xlsx").read_bytes()
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# No run setup recorded the run's files, so every file is the caller's.
CALLERS_FILES = EntryFileReads(reads=None)
TABLE_URL = "https://example.com/scores"


def _memory(*, url: str) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    memory.add_new_stuff(name="table", stuff=StuffFactory.make_stuff(concept=document, content=DocumentContent(url=url), name="table"))
    return memory


def _csv_only_inputs() -> InputStuffSpecs:
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    return InputStuffSpecs(root={"table": StuffSpec(concept=document, file_formats=["csv"])})


def _served(*, content: bytes, content_type: str | None) -> httpx.MockTransport:
    headers = {"Content-Type": content_type} if content_type is not None else {}
    return httpx.MockTransport(lambda _request: served_response(content=content, headers=headers))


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
        check = make_fetched_input_check(
            pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url=TABLE_URL), entry_file_reads=CALLERS_FILES
        )
        with checking_fetched_files(check=check), pytest.raises(PipelineInputFileFormatError) as raised:
            await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=XLSX_BYTES, content_type=content_type))
        assert raised.value.own_error_code == "input.invalid"
        assert raised.value.problem_params() == {"input": "table", "field": "mime_type"}
        assert "read_scores" in str(raised.value)

    async def test_a_csv_response_passes_a_csv_only_slot(self):
        check = make_fetched_input_check(
            pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url=TABLE_URL), entry_file_reads=CALLERS_FILES
        )
        with checking_fetched_files(check=check):
            raw_bytes, _ = await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=CSV_BYTES, content_type="text/csv"))
        assert raw_bytes == CSV_BYTES

    async def test_a_url_no_slot_receives_is_not_judged(self):
        check = make_fetched_input_check(
            pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url=TABLE_URL), entry_file_reads=CALLERS_FILES
        )
        with checking_fetched_files(check=check):
            await fetch_file_and_content_type_from_url_httpx(
                "https://example.com/other", transport=_served(content=XLSX_BYTES, content_type=XLSX_MEDIA_TYPE)
            )

    async def test_a_step_with_no_http_file_puts_no_check_in_force(self):
        check = make_fetched_input_check(
            pipe_code="read_scores",
            input_specs=_csv_only_inputs(),
            working_memory=_memory(url="pipelex-storage://org_a/run_1/scores.csv"),
            entry_file_reads=CALLERS_FILES,
        )
        assert check is None

    async def test_a_file_a_step_produced_is_refused_as_the_method_s(self):
        """The run's setup recorded the caller's files, and this address is not one of them: an earlier step produced it."""
        callers_other_file = EntryFileRead(url_digest=entry_file_url_digest(url="https://example.com/brief.pdf"), is_read=False)
        check = make_fetched_input_check(
            pipe_code="read_scores",
            input_specs=_csv_only_inputs(),
            working_memory=_memory(url=TABLE_URL),
            entry_file_reads=EntryFileReads(reads=[callers_other_file]),
        )
        with checking_fetched_files(check=check), pytest.raises(PipeReceivedFileFormatError) as raised:
            await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=XLSX_BYTES, content_type=XLSX_MEDIA_TYPE))
        assert raised.value.own_error_code == "pipe.output_invalid"
        assert raised.value.problem_params() == {"pipe": "read_scores", "output_concept": "native.Document", "fields": ["mime_type"]}

    async def test_a_file_the_caller_gave_is_refused_as_the_caller_s(self):
        callers_file = EntryFileRead(url_digest=entry_file_url_digest(url=TABLE_URL), is_read=False)
        check = make_fetched_input_check(
            pipe_code="read_scores",
            input_specs=_csv_only_inputs(),
            working_memory=_memory(url=TABLE_URL),
            entry_file_reads=EntryFileReads(reads=[callers_file]),
        )
        with checking_fetched_files(check=check), pytest.raises(PipelineInputFileFormatError) as raised:
            await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=XLSX_BYTES, content_type=XLSX_MEDIA_TYPE))
        assert raised.value.own_error_code == "input.invalid"
