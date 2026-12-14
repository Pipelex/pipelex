"""A file a step's slot receives by an http(s) address is judged against the slot's file formats when the runtime fetches
it, on the response's `Content-Type`, else its first bytes, before anything parses it (spec: mthds-format.md, "File
Formats", the first read).
"""

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files, make_fetched_input_constraints
from pipelex.pipeline.exceptions import PipelineInputFileFormatError, PipeReceivedFileFormatError
from pipelex.tools.misc.fetched_file_checks import fetched_file_constraints_in_force
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from tests.unit.pipelex.pipe_machinery.received_table import (
    CALLERS_FILES,
    CALLERS_TABLE,
    CSV_BYTES,
    PRODUCED_TABLE,
    TABLE_URL,
    XLSX_BYTES,
    XLSX_MEDIA_TYPE,
    fetch_workbook,
    served_transport,
    table_constraints,
)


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
        with checking_fetched_files(constraints=table_constraints()), pytest.raises(PipelineInputFileFormatError) as raised:
            await fetch_file_and_content_type_from_url_httpx(TABLE_URL, transport=served_transport(content=XLSX_BYTES, content_type=content_type))
        assert raised.value.own_error_code == "input.invalid"
        assert raised.value.problem_params() == {"input": "table", "field": "mime_type"}
        assert str(raised.value) == (
            f"Input 'table' of pipe 'read_scores' holds a file in none of the formats its slot takes: mime_type: {XLSX_MEDIA_TYPE} (takes csv)"
        )

    async def test_a_csv_response_passes_a_csv_only_slot(self):
        with checking_fetched_files(constraints=table_constraints()):
            raw_bytes, _ = await fetch_file_and_content_type_from_url_httpx(
                TABLE_URL, transport=served_transport(content=CSV_BYTES, content_type="text/csv")
            )
        assert raw_bytes == CSV_BYTES

    async def test_a_url_no_slot_receives_is_not_judged(self):
        with checking_fetched_files(constraints=table_constraints()):
            assert await fetch_workbook(url="https://example.com/other") == XLSX_BYTES

    async def test_a_step_with_no_http_file_puts_nothing_in_force(self):
        constraints = table_constraints(url="pipelex-storage://org_a/run_1/scores.csv")
        assert constraints == ()
        with checking_fetched_files(constraints=constraints):
            assert fetched_file_constraints_in_force() == ()

    async def test_a_file_a_step_produced_is_refused_as_the_method_s(self):
        with (
            checking_fetched_files(constraints=table_constraints(entry_file_reads=PRODUCED_TABLE)),
            pytest.raises(PipeReceivedFileFormatError) as raised,
        ):
            await fetch_workbook()
        assert raised.value.own_error_code == "pipe.output_invalid"
        assert raised.value.problem_params() == {"pipe": "read_scores", "output_concept": "native.Document", "fields": ["mime_type"]}

    async def test_a_file_the_caller_gave_is_refused_as_the_caller_s(self):
        with (
            checking_fetched_files(constraints=table_constraints(entry_file_reads=CALLERS_TABLE)),
            pytest.raises(PipelineInputFileFormatError) as raised,
        ):
            await fetch_workbook()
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
