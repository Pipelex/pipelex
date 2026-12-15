import asyncio
import shutil
import sys
from collections.abc import Generator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import httpx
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
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_library_manager, scoped_current_library
from pipelex.libraries.pipe_func_call_files import read_pipe_func_call_files
from pipelex.pipe_operators.func import pipe_func_transported_entrypoint
from pipelex.pipe_operators.func.direct_pipe_func_executor import TRANSPORTED_LIBRARY_ID, DirectPipeFuncExecutor
from pipelex.pipe_operators.func.exceptions import PipeFuncInputFileError, PipeFuncRaisedError, PipeFuncTransportError
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionRequest, PipeFuncExecutionResponse
from pipelex.pipe_operators.func.pipe_func_execution_transport import build_pipe_func_execution_request, write_input_files_for_sandbox
from pipelex.pipe_operators.func.pipe_func_input_files import INPUT_FILES_MANIFEST_NAME
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.pipelex import Pipelex
from pipelex.pipeline.exceptions import PipelineInputFileFormatError
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint, FetchedFileConstraints
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.misc.fetched_file_checks import fetched_file_constraints_in_force
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri.exceptions import UriReadRefusedError
from tests.unit.pipelex.tools.misc.served_response import served_response

READ_SCOPE = "org_abc"
STORAGE_URI_SCHEME = "pipelex-storage://"
BUDGET_KEY = f"{READ_SCOPE}/uploads/aaa/budget.xlsx"
ANNEX_KEY = f"{READ_SCOPE}/uploads/bbb/budget.xlsx"
BUDGET_HTTP_URL = "https://example.com/budget"
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
UNDECLARED_KEY = f"{READ_SCOPE}/uploads/ccc/undeclared.xlsx"

_BUDGET_MTHDS = """\
domain = "budget_demo"
description = "A step whose function opens workbooks"

[pipe.total_budget]
type = "PipeFunc"
description = "Add up the first cell of each workbook"
inputs = { budget = "Document", annexes = "Document[]", memo = "Document?" }
output = "Text"
function_name = "budget_funcs.totals.total_budget"
"""

_BUDGET_FUNC = """\
import openpyxl
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
def total_budget(working_memory: WorkingMemory) -> TextContent:
    documents = [working_memory.get_stuff_as_document(name="budget")]
    documents += working_memory.get_stuff_as_list(name="annexes", item_type=DocumentContent).items
    total = 0
    for document in documents:
        workbook = openpyxl.load_workbook(working_memory.file_path(document))
        total += workbook.active["A1"].value
    return TextContent(text=f"total={total}")
"""


def _workbook(*, amount: int) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet["A1"] = amount
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def storage(mocker: MockerFixture) -> InMemoryStorageProvider:
    provider = InMemoryStorageProvider()
    provider.root[BUDGET_KEY] = _workbook(amount=40)
    provider.root[ANNEX_KEY] = _workbook(amount=2)
    provider.root[UNDECLARED_KEY] = _workbook(amount=1000)
    mocker.patch("pipelex.pipe_operators.func.pipe_func_execution_transport.get_storage_provider", return_value=provider)
    return provider


@contextmanager
def _budget_request(
    *,
    tmp_path: Path,
    annex_key: str = ANNEX_KEY,
    function_source: str = _BUDGET_FUNC,
    budget_url: str = f"{STORAGE_URI_SCHEME}{BUDGET_KEY}",
    constraints: FetchedFileConstraints = (),
) -> Generator[PipeFuncExecutionRequest, None, None]:
    """The request a sandbox-hosted deployment builds for the step, its library open while the call runs."""
    method_dir = tmp_path / "budget_method"
    (method_dir / "budget_funcs").mkdir(parents=True)
    (method_dir / "budget.mthds").write_text(_BUDGET_MTHDS, encoding="utf-8")
    (method_dir / "budget_funcs" / "totals.py").write_text(function_source, encoding="utf-8")

    document_concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    working_memory = WorkingMemoryFactory.make_from_multiple_stuffs(
        [
            StuffFactory.make_stuff(concept=document_concept, content=DocumentContent(url=budget_url), name="budget"),
            StuffFactory.make_stuff(
                concept=document_concept,
                content=ListContent[DocumentContent](
                    items=[DocumentContent(url=f"{STORAGE_URI_SCHEME}{annex_key}"), DocumentContent(url=f"{STORAGE_URI_SCHEME}{BUDGET_KEY}")]
                ),
                name="annexes",
            ),
            StuffFactory.make_stuff(
                concept=document_concept, content=DocumentContent(url=f"{STORAGE_URI_SCHEME}{UNDECLARED_KEY}"), name="undeclared"
            ),
        ]
    )
    pipe_func_config = get_config().interpreter.pipe_func
    previous_mode = pipe_func_config.execution_mode
    pipe_func_config.execution_mode = "local_sandbox"
    library_manager = get_library_manager()
    try:
        build_library_id, _ = library_manager.open_library()
        try:
            with scoped_current_library(library_id=build_library_id):
                library_manager.load_libraries(library_id=build_library_id, library_dirs=[method_dir])
                yield build_pipe_func_execution_request(
                    job_metadata=JobMetadata(
                        run_metadata=RunMetadata(storage_scope="org_abc/mt_1/run_1", read_scope=READ_SCOPE, user_id="user", pipeline_run_id="run"),
                        fetched_file_constraints=constraints,
                    ),
                    pipe_code="budget_demo.total_budget",
                    function_name="budget_funcs.totals.total_budget",
                    working_memory=working_memory,
                    pipe_run_params=PipeRunParams(run_mode=PipeRunMode.LIVE, pipe_stack_limit=10, max_pipe_runs=1000, batch_max_concurrency=None),
                )
        finally:
            library_manager.teardown(library_id=build_library_id)
    finally:
        pipe_func_config.execution_mode = previous_mode


def _budget_constraint(*, url: str = BUDGET_HTTP_URL, pipe_code: str = "total_budget") -> FetchedFileConstraint:
    """What the step, whose `budget` takes workbooks alone, holds the file at `url` to once it is fetched."""
    return FetchedFileConstraint(
        url_digest=entry_file_url_digest(url=url),
        pipe_code=pipe_code,
        slot_name="budget",
        mime_type_path="mime_type",
        formats=("xlsx",),
        concept_ref="native.Document",
        is_callers=True,
    )


def _serve_at_every_address(*, mocker: MockerFixture, content: bytes, content_type: str) -> None:
    transport = httpx.MockTransport(lambda _request: served_response(content=content, headers={"Content-Type": content_type}))
    mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=transport)


def _write_for_sandbox(*, request: PipeFuncExecutionRequest, directory: Path, max_file_bytes: int = 10**6, max_total_bytes: int = 10**7) -> list[str]:
    directory.mkdir()
    manifest = asyncio.run(
        write_input_files_for_sandbox(request=request, directory=directory, max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes)
    )
    return [input_file.path for input_file in manifest.files]


def _run_in_sandbox(
    *, mocker: MockerFixture, request: PipeFuncExecutionRequest, work_dir: Path, input_files_dir: Path | None
) -> PipeFuncExecutionResponse:
    """Run the entrypoint as a sandbox runs it, and read its response back."""
    request_path = work_dir / "request.json"
    result_path = work_dir / "result.json"
    tree_root = work_dir / "tree"
    tree_root.mkdir()
    request_path.write_text(request.model_dump_json(), encoding="utf-8")
    assert request.tree_digest is not None
    call_files = asyncio.run(read_pipe_func_call_files(tree_digest=request.tree_digest, read_scope=None))
    write_call_files(files=call_files, destination=tree_root)
    argv = ["pipe_func_transported_entrypoint", str(request_path), str(result_path), str(tree_root)]
    if input_files_dir is not None:
        argv.append(str(input_files_dir))
    mocker.patch.object(sys, "argv", argv)
    mocker.patch.object(Pipelex, "make")
    mocker.patch.object(Pipelex, "teardown_if_needed")
    with scoped_current_library(library_id=TRANSPORTED_LIBRARY_ID):
        try:
            pipe_func_transported_entrypoint.main()
        finally:
            get_library_manager().teardown(library_id=TRANSPORTED_LIBRARY_ID)
    return PipeFuncExecutionResponse.model_validate_json(result_path.read_text(encoding="utf-8"))


@pytest.mark.usefixtures("storage")
class TestPipeFuncSandboxInputFiles:
    def test_a_sandboxed_function_opens_the_workbooks_the_host_wrote(self, tmp_path: Path, mocker: MockerFixture) -> None:
        host_dir = tmp_path / "host_files"
        with _budget_request(tmp_path=tmp_path) as request:
            # One file for the budget, which the annexes name too, and none for the document no input declares.
            assert _write_for_sandbox(request=request, directory=host_dir) == ["1/budget.xlsx", "2/budget.xlsx"]
            # The sandbox client carries the directory over, to a path of the sandbox's own.
            sandbox_dir = tmp_path / "sandbox_files"
            shutil.copytree(host_dir, sandbox_dir)
            shutil.rmtree(host_dir)
            response = _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, input_files_dir=sandbox_dir)

        assert response.output_memory_raw["root"]["main_stuff"]["content"] == {"text": "total=82"}
        assert str(sandbox_dir) not in response.model_dump_json()

    def test_a_process_that_reaches_the_storage_reads_the_files_itself(
        self, tmp_path: Path, mocker: MockerFixture, storage: InMemoryStorageProvider
    ) -> None:
        mocker.patch("pipelex.pipe_operators.func.direct_pipe_func_executor.get_storage_provider", return_value=storage)
        with _budget_request(tmp_path=tmp_path) as request, scoped_current_library(library_id=TRANSPORTED_LIBRARY_ID):
            try:
                response = asyncio.run(DirectPipeFuncExecutor().run_pipe_func_transported(request=request))
            finally:
                get_library_manager().teardown(library_id=TRANSPORTED_LIBRARY_ID)

        output_url = response.output_memory_raw["root"]["main_stuff"]["content"]["url"]
        assert storage.root[output_url.removeprefix(STORAGE_URI_SCHEME)] == b"total=82"

    def test_a_call_without_the_directory_still_runs_and_refuses_to_give_a_path(self, tmp_path: Path, mocker: MockerFixture) -> None:
        with _budget_request(tmp_path=tmp_path) as request, pytest.raises(PipeFuncRaisedError) as exc_info:
            _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, input_files_dir=None)

        assert "WorkingMemoryFileNotHandedOverError" in str(exc_info.value)

    def test_a_function_asking_for_an_undeclared_input_is_refused(self, tmp_path: Path, mocker: MockerFixture) -> None:
        function_source = _BUDGET_FUNC.replace('get_stuff_as_document(name="budget")', 'get_stuff_as_document(name="undeclared")')
        with _budget_request(tmp_path=tmp_path, function_source=function_source) as request:
            files_dir = tmp_path / "files"
            _write_for_sandbox(request=request, directory=files_dir)
            with pytest.raises(PipeFuncRaisedError) as exc_info:
                _run_in_sandbox(mocker=mocker, request=request, work_dir=tmp_path, input_files_dir=files_dir)

        assert "none of the inputs the PipeFunc step declares" in str(exc_info.value.__cause__)

    def test_a_foreign_key_is_refused_on_the_host(self, tmp_path: Path) -> None:
        with _budget_request(tmp_path=tmp_path, annex_key="org_other/uploads/annex.xlsx") as request, pytest.raises(UriReadRefusedError) as exc_info:
            _write_for_sandbox(request=request, directory=tmp_path / "files")

        assert exc_info.value.resolve_error_code() == CoreCode.SECURITY_INPUT_URL_REFUSED
        assert list((tmp_path / "files").iterdir()) == []

    @pytest.mark.parametrize(
        ("max_file_bytes", "max_total_bytes", "field"), [(10, 10**7, "budget"), (10**6, 6000, "annexes[0]")], ids=["one_file", "the_call"]
    )
    def test_the_limits_the_host_gives_are_enforced(self, tmp_path: Path, max_file_bytes: int, max_total_bytes: int, field: str) -> None:
        with _budget_request(tmp_path=tmp_path) as request, pytest.raises(PipeFuncInputFileError) as exc_info:
            _write_for_sandbox(request=request, directory=tmp_path / "files", max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes)

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_TOO_LARGE
        assert exc_info.value.field == field
        assert list((tmp_path / "files").iterdir()) == []

    def test_a_fetched_file_of_another_format_is_refused_wherever_the_files_are_written(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The request alone carries what the step holds the file to: nothing is in force where the host writes the files."""
        _serve_at_every_address(mocker=mocker, content=PNG_BYTES, content_type="image/png")
        with _budget_request(tmp_path=tmp_path, budget_url=BUDGET_HTTP_URL, constraints=(_budget_constraint(),)) as built_request:
            request = PipeFuncExecutionRequest.model_validate_json(built_request.model_dump_json())
            assert fetched_file_constraints_in_force() == ()
            with pytest.raises(PipelineInputFileFormatError) as exc_info:
                _write_for_sandbox(request=request, directory=tmp_path / "files")

        assert exc_info.value.own_error_code == CoreCode.INPUT_INVALID
        assert exc_info.value.problem_params() == {"input": "budget", "field": "mime_type"}
        assert "image/png (takes xlsx)" in str(exc_info.value)
        assert list((tmp_path / "files").iterdir()) == []
        assert fetched_file_constraints_in_force() == ()

    def test_a_fetched_file_of_the_input_s_format_is_written(self, tmp_path: Path, mocker: MockerFixture) -> None:
        _serve_at_every_address(mocker=mocker, content=_workbook(amount=40), content_type=XLSX_MEDIA_TYPE)
        with _budget_request(tmp_path=tmp_path, budget_url=BUDGET_HTTP_URL, constraints=(_budget_constraint(),)) as request:
            assert len(_write_for_sandbox(request=request, directory=tmp_path / "files")) == 3

    def test_a_request_with_no_constraint_takes_whatever_its_address_serves(self, tmp_path: Path, mocker: MockerFixture) -> None:
        _serve_at_every_address(mocker=mocker, content=PNG_BYTES, content_type="image/png")
        with _budget_request(tmp_path=tmp_path, budget_url=BUDGET_HTTP_URL) as request:
            assert request.job_metadata.fetched_file_constraints == ()
            assert len(_write_for_sandbox(request=request, directory=tmp_path / "files")) == 3

    def test_the_request_carries_every_constraint_in_force(self, tmp_path: Path) -> None:
        """Those on a file its memory does not show included: an address may sit in a text kept in the run's storage."""
        enclosing = _budget_constraint(pipe_code="main")
        on_another_file = _budget_constraint(url="https://example.com/another.xlsx", pipe_code="main")
        own = _budget_constraint()
        with _budget_request(tmp_path=tmp_path, budget_url=BUDGET_HTTP_URL, constraints=(enclosing, on_another_file, own)) as request:
            assert request.job_metadata.fetched_file_constraints == (enclosing, on_another_file, own)

    def test_a_process_that_reads_the_files_itself_holds_them_to_the_request(
        self, tmp_path: Path, mocker: MockerFixture, storage: InMemoryStorageProvider
    ) -> None:
        mocker.patch("pipelex.pipe_operators.func.direct_pipe_func_executor.get_storage_provider", return_value=storage)
        _serve_at_every_address(mocker=mocker, content=PNG_BYTES, content_type="image/png")
        with (
            _budget_request(tmp_path=tmp_path, budget_url=BUDGET_HTTP_URL, constraints=(_budget_constraint(),)) as request,
            scoped_current_library(library_id=TRANSPORTED_LIBRARY_ID),
        ):
            try:
                with pytest.raises(PipelineInputFileFormatError):
                    asyncio.run(DirectPipeFuncExecutor().run_pipe_func_transported(request=request))
            finally:
                get_library_manager().teardown(library_id=TRANSPORTED_LIBRARY_ID)

    def test_a_missing_file_names_its_input(self, tmp_path: Path) -> None:
        with (
            _budget_request(tmp_path=tmp_path, annex_key=f"{READ_SCOPE}/uploads/missing.xlsx") as request,
            pytest.raises(PipeFuncInputFileError, match=r"'annexes\[0\]'") as exc_info,
        ):
            _write_for_sandbox(request=request, directory=tmp_path / "files")

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_REFERENCE_NOT_FOUND
        assert exc_info.value.input_name == "annexes"

    def test_a_call_whose_inputs_hold_no_file_still_gets_a_manifest(self, tmp_path: Path) -> None:
        with _budget_request(tmp_path=tmp_path) as request:
            empty_request = request.model_copy(update={"working_memory_raw": WorkingMemoryFactory.make_empty().dump_for_transport()})
            assert _write_for_sandbox(request=empty_request, directory=tmp_path / "files") == []

        assert [path.name for path in (tmp_path / "files").iterdir()] == [INPUT_FILES_MANIFEST_NAME]

    def test_a_request_naming_no_step_of_its_crate_is_refused(self, tmp_path: Path) -> None:
        with _budget_request(tmp_path=tmp_path) as request, pytest.raises(PipeFuncTransportError):
            _write_for_sandbox(request=request.model_copy(update={"pipe_code": "budget_demo.other"}), directory=tmp_path / "files")
