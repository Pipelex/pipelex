import asyncio
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.exceptions import StoredValuesBudgetError
from pipelex.core.stuffs.held_values import count_held_values
from pipelex.core.stuffs.stored_value_loader import StoredValuesBudget
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.libraries.concepts_libraries import typed_by_crate_concepts
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionRequest
from pipelex.pipe_operators.func.pipe_func_execution_transport import (
    inline_stored_values_for_sandbox,
    pipe_func_execution_result_from_response,
    store_large_values_of_sandbox_response,
)
from pipelex.pipeline.exceptions import PipelineInputFileFormatError
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.fetched_file_constraints import FetchedFileConstraint, FetchedFileConstraints
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.misc.fetched_file_checks import fetched_file_constraints_in_force
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.helpers.recording_work_policy import recording_work_policy
from tests.unit.pipelex.pipe_operators.pipe_func.sandbox_helpers import run_in_sandbox, sandbox_hosted_request
from tests.unit.pipelex.tools.misc.served_response import served_response

READ_SCOPE = "org_abc"
STORAGE_SCOPE = "org_abc/mt_1/run_1"
STORAGE_URI_SCHEME = "pipelex-storage://"
# Past the default inline threshold of 4096 bytes, whatever the test configuration sets it to.
NOTES_TEXT = "A long note the caller stored, one line after another.\n" * 120
SUMMARY_PREFIX = "Summary of the notes: "

_NOTES_MTHDS = """\
domain = "notes_demo"
description = "A step whose function reads a long note"

[pipe.summarize_notes]
type = "PipeFunc"
description = "Summarize the notes through customer code"
inputs = { notes = "Text" }
output = "Text"
function_name = "notes_funcs.summary.summarize_notes"
"""

_NOTES_FUNC = f"""\
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
async def summarize_notes(working_memory: WorkingMemory) -> TextContent:
    notes = working_memory.get_stuff_as_text(name="notes").require_text()
    return TextContent(text="{SUMMARY_PREFIX}" + notes.upper())
"""


@contextmanager
def _notes_request(*, tmp_path: Path, notes_url: str, constraints: FetchedFileConstraints = ()) -> Generator[PipeFuncExecutionRequest, None, None]:
    """The request a sandbox-hosted deployment builds for the step, its notes a stored text, its library open while the call runs."""
    notes_stuff = StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
        content=TextContent(url=notes_url),
        name="notes",
    )
    with sandbox_hosted_request(
        method_dir=tmp_path / "notes_method",
        mthds=_NOTES_MTHDS,
        function_source=_NOTES_FUNC,
        pipe_code="notes_demo.summarize_notes",
        function_name="notes_funcs.summary.summarize_notes",
        working_memory=WorkingMemoryFactory.make_from_single_stuff(notes_stuff),
        job_metadata=JobMetadata(
            run_metadata=RunMetadata(storage_scope=STORAGE_SCOPE, read_scope=READ_SCOPE, user_id="user", pipeline_run_id="run"),
            fetched_file_constraints=constraints,
        ),
    ) as request:
        yield request


class TestPipeFuncSandboxStoredValues:
    def test_a_sandboxed_function_reads_a_stored_input_and_its_large_output_is_stored_on_the_host(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """The host inlines the stored notes before the sandbox runs, and stores the function's large output once it returns."""
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        notes_url = asyncio.run(
            storage.store(data=NOTES_TEXT.encode("utf-8"), key=f"{READ_SCOPE}/uploads/{uuid4().hex}/notes.txt", content_type="text/plain")
        )
        expected_output = SUMMARY_PREFIX + NOTES_TEXT.upper()

        with _notes_request(tmp_path=tmp_path, notes_url=notes_url) as request:
            # The request a workflow builds carries the notes as their reference alone.
            assert json.dumps(NOTES_TEXT)[1:-1] not in request.model_dump_json()
            # The host holds the run's library here, as in a local run.
            inline_request = asyncio.run(inline_stored_values_for_sandbox(request=request))
            assert notes_url not in inline_request.model_dump_json()
            assert inline_request.working_memory_raw["root"]["notes"]["content"] == {"text": NOTES_TEXT}
            sandbox_response = run_in_sandbox(mocker=mocker, request=inline_request, work_dir=tmp_path)

        # The sandbox reached no storage, so the output came back inline, beside the notes it received.
        sandbox_root = sandbox_response.output_memory_raw["root"]
        assert sandbox_root["main_stuff"]["content"] == {"text": expected_output}
        assert sandbox_root["notes"]["content"] == {"text": NOTES_TEXT}
        # Here the host holds no library of the run, as an activity on a worker: the crate's concepts type the output.
        stored_response = asyncio.run(store_large_values_of_sandbox_response(request=request, response=sandbox_response))

        # The response keeps the output alone, as its reference: neither the output nor the notes cross inline.
        stored_json = stored_response.model_dump_json()
        assert json.dumps(expected_output)[1:-1] not in stored_json
        assert json.dumps(NOTES_TEXT)[1:-1] not in stored_json
        assert set(stored_response.output_memory_raw["root"]) == {"main_stuff"}
        with typed_by_crate_concepts(crate=request.crate):
            output_content = pipe_func_execution_result_from_response(stored_response).content
        assert isinstance(output_content, TextContent)
        assert output_content.url is not None
        output_key = output_content.url.removeprefix(STORAGE_URI_SCHEME)
        assert output_key.startswith(f"{STORAGE_SCOPE}/generated/")
        assert storage.root[output_key] == expected_output.encode("utf-8")

    def test_the_memory_a_function_returned_is_asked_about_before_it_is_rebuilt(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The host states how many values the response holds, for the run's caller, before it types them."""
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        notes_url = asyncio.run(
            storage.store(data=NOTES_TEXT.encode("utf-8"), key=f"{READ_SCOPE}/uploads/{uuid4().hex}/notes.txt", content_type="text/plain")
        )
        with _notes_request(tmp_path=tmp_path, notes_url=notes_url) as request:
            inline_request = asyncio.run(inline_stored_values_for_sandbox(request=request))
            response = run_in_sandbox(mocker=mocker, request=inline_request, work_dir=tmp_path)
        nb_values = count_held_values(value=response.output_memory_raw)

        with recording_work_policy() as policy:
            asyncio.run(store_large_values_of_sandbox_response(request=request, response=response))
        with recording_work_policy(limits={WorkPlace.FUNCTION_RESPONSE_READ: nb_values - 1}):
            with pytest.raises(WorkRefusedError):
                asyncio.run(store_large_values_of_sandbox_response(request=request, response=response))
            with pytest.raises(WorkRefusedError):
                pipe_func_execution_result_from_response(response)
        # A memory that cannot be rebuilt fails in another way when it is asked about too late.
        malformed_response = response.model_copy(update={"output_memory_raw": {"root": "no memory", "aliases": 3}})
        with recording_work_policy(limits={WorkPlace.FUNCTION_RESPONSE_READ: 0}):
            with pytest.raises(WorkRefusedError):
                asyncio.run(store_large_values_of_sandbox_response(request=request, response=malformed_response))
            with pytest.raises(WorkRefusedError):
                pipe_func_execution_result_from_response(malformed_response)

        assert policy.amounts_at(place=WorkPlace.FUNCTION_RESPONSE_READ, measure=WorkMeasure.VALUES) == [nb_values]
        assert policy.requests[0].caller_identity == CallerIdentity(user_id="user")

    def test_a_request_holding_no_stored_value_is_handed_over_as_it_is(self, tmp_path: Path, mocker: MockerFixture) -> None:
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        notes_url = asyncio.run(
            storage.store(data=NOTES_TEXT.encode("utf-8"), key=f"{READ_SCOPE}/uploads/{uuid4().hex}/notes.txt", content_type="text/plain")
        )
        with _notes_request(tmp_path=tmp_path, notes_url=notes_url) as request:
            inline_request = asyncio.run(inline_stored_values_for_sandbox(request=request))
            assert asyncio.run(inline_stored_values_for_sandbox(request=inline_request)) is inline_request

    @pytest.mark.parametrize(("bytes_missing", "is_refused"), [(0, False), (1, True)])
    def test_the_values_are_held_to_the_budget_the_host_gives(
        self, tmp_path: Path, mocker: MockerFixture, bytes_missing: int, is_refused: bool
    ) -> None:
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        notes_bytes = NOTES_TEXT.encode("utf-8")
        notes_url = asyncio.run(storage.store(data=notes_bytes, key=f"{READ_SCOPE}/uploads/{uuid4().hex}/notes.txt", content_type="text/plain"))
        budget = StoredValuesBudget(max_bytes=len(notes_bytes) - bytes_missing, max_json_values=1)
        with _notes_request(tmp_path=tmp_path, notes_url=notes_url) as request:
            if is_refused:
                with pytest.raises(StoredValuesBudgetError) as exc_info:
                    asyncio.run(inline_stored_values_for_sandbox(request=request, budget=budget))
                assert exc_info.value.own_error_code == CoreCode.INPUT_TOO_LARGE
                assert exc_info.value.input_name == "notes"
            else:
                inline_request = asyncio.run(inline_stored_values_for_sandbox(request=request, budget=budget))
                assert inline_request.working_memory_raw["root"]["notes"]["content"] == {"text": NOTES_TEXT}

    @pytest.mark.parametrize(("content_type", "is_refused"), [("text/html", True), ("text/csv", False)])
    def test_a_text_at_an_address_an_enclosing_slot_holds_is_held_to_that_slot(
        self, tmp_path: Path, mocker: MockerFixture, content_type: str, is_refused: bool
    ) -> None:
        """The notes are a text at an http address the entry pipe also receives as a CSV file; the request alone says so."""
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=InMemoryStorageProvider())
        served = httpx.MockTransport(lambda _request: served_response(content=NOTES_TEXT.encode("utf-8"), headers={"Content-Type": content_type}))
        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=served)
        notes_url = "https://example.com/notes.csv"
        on_the_entry_slot = FetchedFileConstraint(
            url_digest=entry_file_url_digest(url=notes_url),
            pipe_code="main",
            slot_name="source",
            mime_type_path="mime_type",
            formats=("csv",),
            concept_ref="native.Document",
            is_callers=True,
        )
        with _notes_request(tmp_path=tmp_path, notes_url=notes_url, constraints=(on_the_entry_slot,)) as request:
            assert fetched_file_constraints_in_force() == ()
            if is_refused:
                with pytest.raises(PipelineInputFileFormatError) as exc_info:
                    asyncio.run(inline_stored_values_for_sandbox(request=request))
                assert exc_info.value.own_error_code == CoreCode.INPUT_INVALID
                assert exc_info.value.problem_params() == {"input": "source", "field": "mime_type"}
            else:
                inline_request = asyncio.run(inline_stored_values_for_sandbox(request=request))
                assert inline_request.working_memory_raw["root"]["notes"]["content"] == {"text": NOTES_TEXT}
