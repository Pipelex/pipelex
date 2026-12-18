import asyncio
import sys
from collections.abc import Generator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import openpyxl
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.method_trees.tree_files import write_call_files
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_library_manager, scoped_current_library
from pipelex.libraries.concepts_libraries import typed_by_crate_concepts
from pipelex.libraries.pipe_func_call_files import read_pipe_func_call_files
from pipelex.pipe_operators.func import pipe_func_transported_entrypoint
from pipelex.pipe_operators.func.direct_pipe_func_executor import TRANSPORTED_LIBRARY_ID
from pipelex.pipe_operators.func.exceptions import PipeFuncReturnedFileError, PipeFuncTransportError
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionRequest, PipeFuncExecutionResponse
from pipelex.pipe_operators.func.pipe_func_execution_transport import (
    build_pipe_func_execution_request,
    pipe_func_execution_result_from_response,
    returned_file_paths_of_sandbox_response,
    store_large_values_of_sandbox_response,
    write_input_files_for_sandbox,
)
from pipelex.pipe_operators.func.pipe_func_returned_files import RETURNED_FILE_URL_PREFIX
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.pipelex import Pipelex
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.unit.pipelex.pipe_operators.pipe_func.returned_files_helpers import XLSX_MIME_TYPE, workbook_bytes

READ_SCOPE = "org_abc"
STORAGE_SCOPE = "org_abc/mt_1/run_1"
STORAGE_URI_SCHEME = "pipelex-storage://"
FOREIGN_URL = "pipelex-storage://another_org/uploads/secret/budget.xlsx"
CHOSEN_URL = "https://example.com/budgets/2026"

_BUDGET_MTHDS = """\
domain = "budget_demo"
description = "A step whose function fills the budget workbook"

[pipe.fill_budget]
type = "PipeFunc"
description = "Add a row to the budget workbook"
inputs = { budget = "Document" }
output = "Document"
function_name = "budget_funcs.fill.fill_budget"

[pipe.forge_address]
type = "PipeFunc"
description = "Return the address of a file the step was never given"
inputs = { budget = "Document" }
output = "Document"
function_name = "budget_funcs.fill.forge_address"

[pipe.choose_address]
type = "PipeFunc"
description = "Return a document at a web address the function chose"
inputs = { budget = "Document" }
output = "Document"
function_name = "budget_funcs.fill.choose_address"
"""

_BUDGET_FUNC = f"""\
import openpyxl

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
def fill_budget(working_memory: WorkingMemory) -> DocumentContent:
    budget = working_memory.get_stuff_as_document(name="budget")
    workbook = openpyxl.load_workbook(working_memory.file_path(budget))
    workbook.worksheets[0].append(["Food", 120])
    path = working_memory.new_file_path(name="budget.xlsx")
    workbook.save(path)
    return DocumentContent(url=str(path))


@pipe_func()
def forge_address(working_memory: WorkingMemory) -> DocumentContent:
    budget = working_memory.get_stuff_as_document(name="budget")
    budget.url = "{FOREIGN_URL}"
    return budget


@pipe_func()
def choose_address(working_memory: WorkingMemory) -> DocumentContent:
    return DocumentContent(url="{CHOSEN_URL}")
"""


@contextmanager
def _budget_request(*, tmp_path: Path, budget_url: str, pipe_code: str, function_name: str) -> Generator[PipeFuncExecutionRequest, None, None]:
    """The request a sandbox-hosted deployment builds for the step, its library open while the call runs."""
    method_dir = tmp_path / "budget_method"
    (method_dir / "budget_funcs").mkdir(parents=True)
    (method_dir / "budget.mthds").write_text(_BUDGET_MTHDS, encoding="utf-8")
    (method_dir / "budget_funcs" / "fill.py").write_text(_BUDGET_FUNC, encoding="utf-8")

    pipe_func_config = get_config().interpreter.pipe_func
    previous_mode = pipe_func_config.execution_mode
    pipe_func_config.execution_mode = "local_sandbox"
    library_manager = get_library_manager()
    try:
        build_library_id, _ = library_manager.open_library()
        try:
            with scoped_current_library(library_id=build_library_id):
                library_manager.load_libraries(library_id=build_library_id, library_dirs=[method_dir])
                budget_stuff = StuffFactory.make_stuff(
                    concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT),
                    content=DocumentContent(url=budget_url),
                    name="budget",
                )
                yield build_pipe_func_execution_request(
                    job_metadata=JobMetadata(
                        run_metadata=RunMetadata(storage_scope=STORAGE_SCOPE, read_scope=READ_SCOPE, user_id="user", pipeline_run_id="run"),
                    ),
                    pipe_code=pipe_code,
                    function_name=function_name,
                    working_memory=WorkingMemoryFactory.make_from_single_stuff(budget_stuff),
                    pipe_run_params=PipeRunParams(run_mode=PipeRunMode.LIVE, pipe_stack_limit=10, max_pipe_runs=1000, batch_max_concurrency=None),
                )
        finally:
            library_manager.teardown(library_id=build_library_id)
    finally:
        pipe_func_config.execution_mode = previous_mode


def _run_in_sandbox(
    *, mocker: MockerFixture, request: PipeFuncExecutionRequest, work_dir: Path, returned_files_dir: Path | None
) -> PipeFuncExecutionResponse:
    """Run the entrypoint as a sandbox runs it, with the input files the host wrote, and read its response back."""
    request_path = work_dir / "request.json"
    result_path = work_dir / "result.json"
    tree_root = work_dir / "tree"
    tree_root.mkdir()
    input_files_dir = work_dir / "input_files"
    input_files_dir.mkdir()
    request_path.write_text(request.model_dump_json(), encoding="utf-8")
    assert request.tree_digest is not None
    call_files = asyncio.run(read_pipe_func_call_files(tree_digest=request.tree_digest, read_scope=None))
    write_call_files(files=call_files, destination=tree_root)
    asyncio.run(write_input_files_for_sandbox(request=request, directory=input_files_dir, max_file_bytes=1_000_000, max_total_bytes=2_000_000))
    argv = ["pipe_func_transported_entrypoint", str(request_path), str(result_path), str(tree_root), str(input_files_dir)]
    if returned_files_dir is not None:
        argv.append(str(returned_files_dir))
    mocker.patch.object(sys, "argv", argv)
    mocker.patch.object(Pipelex, "make")
    mocker.patch.object(Pipelex, "teardown_if_needed")
    with scoped_current_library(library_id=TRANSPORTED_LIBRARY_ID):
        try:
            pipe_func_transported_entrypoint.main()
        finally:
            get_library_manager().teardown(library_id=TRANSPORTED_LIBRARY_ID)
    return PipeFuncExecutionResponse.model_validate_json(result_path.read_text(encoding="utf-8"))


def _stored_budget(*, storage: InMemoryStorageProvider) -> str:
    return asyncio.run(storage.store(data=workbook_bytes(), key=f"{READ_SCOPE}/uploads/{uuid4().hex}/budget.xlsx", content_type=XLSX_MIME_TYPE))


class TestPipeFuncSandboxReturnedFiles:
    def test_a_workbook_a_sandboxed_function_returns_is_stored_by_the_host(self, tmp_path: Path, mocker: MockerFixture) -> None:
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        budget_url = _stored_budget(storage=storage)
        sandbox_returned = tmp_path / "box_returned"
        sandbox_returned.mkdir()

        with _budget_request(
            tmp_path=tmp_path, budget_url=budget_url, pipe_code="budget_demo.fill_budget", function_name="budget_funcs.fill.fill_budget"
        ) as request:
            sandbox_response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, returned_files_dir=sandbox_returned)

        # The sandbox names the file by its path in the directory, which the client brings back to wherever the host keeps it.
        returned_url = sandbox_response.output_memory_raw["root"]["main_stuff"]["content"]["url"]
        assert returned_url.startswith(RETURNED_FILE_URL_PREFIX)
        returned_paths = returned_file_paths_of_sandbox_response(request=request, response=sandbox_response)
        assert returned_paths == [returned_url.removeprefix(RETURNED_FILE_URL_PREFIX)]
        assert (sandbox_returned / returned_paths[0]).is_file()
        host_returned = tmp_path / "host_returned"
        sandbox_returned.rename(host_returned)

        stored_response = asyncio.run(
            store_large_values_of_sandbox_response(request=request, response=sandbox_response, returned_files_dir=host_returned)
        )

        with typed_by_crate_concepts(crate=request.crate):
            document = pipe_func_execution_result_from_response(stored_response).content
        assert isinstance(document, DocumentContent)
        assert document.url.startswith(f"{STORAGE_URI_SCHEME}{STORAGE_SCOPE}/generated/")
        assert document.mime_type == XLSX_MIME_TYPE
        workbook = openpyxl.load_workbook(BytesIO(storage.root[document.url.removeprefix(STORAGE_URI_SCHEME)]))
        assert [list(row) for row in workbook.worksheets[0].iter_rows(values_only=True)] == [["Rent", 900], ["Food", 120]]

    def test_a_host_bringing_no_directory_back_refuses_a_written_file(self, tmp_path: Path, mocker: MockerFixture) -> None:
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        budget_url = _stored_budget(storage=storage)

        with _budget_request(
            tmp_path=tmp_path, budget_url=budget_url, pipe_code="budget_demo.fill_budget", function_name="budget_funcs.fill.fill_budget"
        ) as request:
            sandbox_response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, returned_files_dir=None)

        with pytest.raises(PipeFuncTransportError):
            asyncio.run(store_large_values_of_sandbox_response(request=request, response=sandbox_response))

    def test_a_web_address_a_sandboxed_function_chose_is_kept_by_the_host(self, tmp_path: Path, mocker: MockerFixture) -> None:
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        budget_url = _stored_budget(storage=storage)

        with _budget_request(
            tmp_path=tmp_path, budget_url=budget_url, pipe_code="budget_demo.choose_address", function_name="budget_funcs.fill.choose_address"
        ) as request:
            sandbox_response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, returned_files_dir=None)

        stored_response = asyncio.run(store_large_values_of_sandbox_response(request=request, response=sandbox_response))

        with typed_by_crate_concepts(crate=request.crate):
            document = pipe_func_execution_result_from_response(stored_response).content
        assert isinstance(document, DocumentContent)
        assert document.url == CHOSEN_URL
        assert document.public_url == CHOSEN_URL

    def test_an_address_changed_in_the_sandbox_is_refused_by_the_host(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The function rewrites the address of the document it received: the host reads the received ones from the request."""
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        budget_url = _stored_budget(storage=storage)

        with _budget_request(
            tmp_path=tmp_path, budget_url=budget_url, pipe_code="budget_demo.forge_address", function_name="budget_funcs.fill.forge_address"
        ) as request:
            sandbox_response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, returned_files_dir=None)

        with pytest.raises(PipeFuncReturnedFileError) as exc_info:
            asyncio.run(store_large_values_of_sandbox_response(request=request, response=sandbox_response))

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_INVALID
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {
            "pipe": "budget_demo.forge_address",
            "output_concept": "native.Document",
            "fields": ["url"],
        }

    def test_a_response_naming_another_concept_than_the_step_s_output_is_refused(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """An Image's address is a file address too, yet the host types the output by the step's concept, not the sandbox's word."""
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        budget_url = _stored_budget(storage=storage)

        with _budget_request(
            tmp_path=tmp_path, budget_url=budget_url, pipe_code="budget_demo.forge_address", function_name="budget_funcs.fill.forge_address"
        ) as request:
            sandbox_response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, returned_files_dir=None)
        sandbox_response.output_memory_raw["root"]["main_stuff"]["concept"] = "native.Image"

        with pytest.raises(PipeFuncTransportError, match=r"where the step declares 'native\.Document'"):
            asyncio.run(store_large_values_of_sandbox_response(request=request, response=sandbox_response))

    @pytest.mark.parametrize("forged_path", ["../../etc/passwd", "/etc/passwd", "a1//x.xlsx", "a1/./x.xlsx", ""])
    def test_a_returned_path_leading_out_of_the_directory_fails_the_step(self, tmp_path: Path, mocker: MockerFixture, forged_path: str) -> None:
        storage = InMemoryStorageProvider()
        mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=storage)
        budget_url = _stored_budget(storage=storage)

        with _budget_request(
            tmp_path=tmp_path, budget_url=budget_url, pipe_code="budget_demo.forge_address", function_name="budget_funcs.fill.forge_address"
        ) as request:
            sandbox_response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, returned_files_dir=None)
        sandbox_response.output_memory_raw["root"]["main_stuff"]["content"]["url"] = f"{RETURNED_FILE_URL_PREFIX}{forged_path}"

        with pytest.raises(PipeFuncReturnedFileError, match="names no file the function wrote") as exc_info:
            returned_file_paths_of_sandbox_response(request=request, response=sandbox_response)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_OUTPUT_INVALID
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True)["fields"] == ["url"]
