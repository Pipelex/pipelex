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
from pipelex.pipeline.exceptions import PipelineInputFileFormatError
from pipelex.tools.misc.fetched_file_checks import checking_fetched_files
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from tests.unit.pipelex.tools.misc.served_response import served_response

CSV_BYTES = Path("tests/data/documents/Team-Scores.csv").read_bytes()
XLSX_BYTES = Path("tests/data/documents/Office-Budget.xlsx").read_bytes()
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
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
        check = make_fetched_input_check(pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url=TABLE_URL))
        with checking_fetched_files(check=check), pytest.raises(PipelineInputFileFormatError) as raised:
            await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=XLSX_BYTES, content_type=content_type))
        assert raised.value.own_error_code == "input.invalid"
        assert raised.value.problem_params() == {"input": "table", "field": "mime_type"}
        assert "read_scores" in str(raised.value)

    async def test_a_csv_response_passes_a_csv_only_slot(self):
        check = make_fetched_input_check(pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url=TABLE_URL))
        with checking_fetched_files(check=check):
            raw_bytes, _ = await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=_served(content=CSV_BYTES, content_type="text/csv"))
        assert raw_bytes == CSV_BYTES

    async def test_a_url_no_slot_receives_is_not_judged(self):
        check = make_fetched_input_check(pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url=TABLE_URL))
        with checking_fetched_files(check=check):
            await fetch_file_and_content_type_from_url_httpx(
                "https://example.com/other", transport=_served(content=XLSX_BYTES, content_type=XLSX_MEDIA_TYPE)
            )

    async def test_a_step_with_no_http_file_puts_no_check_in_force(self):
        check = make_fetched_input_check(
            pipe_code="read_scores", input_specs=_csv_only_inputs(), working_memory=_memory(url="pipelex-storage://org_a/run_1/scores.csv")
        )
        assert check is None
