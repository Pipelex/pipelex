"""The table a step's slot receives by an http(s) address, what the slot holds it to, and the workbook its address serves."""

from collections.abc import Sequence
from pathlib import Path

import httpx

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipe_machinery.received_file_formats import make_fetched_input_constraints
from pipelex.system.entry_file_reads import EntryFileRead, EntryFileReads, entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraints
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


def table_memory(*, url: str) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    memory.add_new_stuff(name="table", stuff=StuffFactory.make_stuff(concept=document, content=DocumentContent(url=url), name="table"))
    return memory


def table_constraints(
    *, pipe_code: str = "read_scores", formats: Sequence[str] = ("csv",), url: str = TABLE_URL, entry_file_reads: EntryFileReads = CALLERS_FILES
) -> FetchedFileConstraints:
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    return make_fetched_input_constraints(
        pipe_code=pipe_code,
        input_specs=InputStuffSpecs(root={"table": StuffSpec(concept=document, file_formats=list(formats))}),
        working_memory=table_memory(url=url),
        entry_file_reads=entry_file_reads,
    )


def served_transport(*, content: bytes, content_type: str | None) -> httpx.MockTransport:
    headers = {"Content-Type": content_type} if content_type is not None else {}
    return httpx.MockTransport(lambda _request: served_response(content=content, headers=headers))


async def fetch_workbook(*, url: str = TABLE_URL) -> bytes:
    raw_bytes, _ = await fetch_file_and_content_type_from_url_httpx(url, transport=served_transport(content=XLSX_BYTES, content_type=XLSX_MEDIA_TYPE))
    return raw_bytes
