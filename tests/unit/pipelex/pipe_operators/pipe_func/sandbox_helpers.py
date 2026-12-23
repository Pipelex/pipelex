import asyncio
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.method_trees.tree_files import write_call_files
from pipelex.interpreter_hub import get_library_manager, scoped_current_library
from pipelex.libraries.pipe_func_call_files import read_pipe_func_call_files
from pipelex.pipe_operators.func import pipe_func_transported_entrypoint
from pipelex.pipe_operators.func.direct_pipe_func_executor import TRANSPORTED_LIBRARY_ID
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionRequest, PipeFuncExecutionResponse
from pipelex.pipe_operators.func.pipe_func_execution_transport import build_pipe_func_execution_request
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.pipelex import Pipelex
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode


@contextmanager
def sandbox_hosted_request(
    *,
    method_dir: Path,
    mthds: str,
    function_source: str,
    pipe_code: str,
    function_name: str,
    working_memory: WorkingMemory,
    job_metadata: JobMetadata,
) -> Generator[PipeFuncExecutionRequest, None, None]:
    """The request a sandbox-hosted deployment builds for a step, its library open while the call runs.

    The method is written in `method_dir`: its bundle, and `function_source` as the module `function_name` names.
    """
    module_path = method_dir.joinpath(*function_name.split(".")[:-1]).with_suffix(".py")
    module_path.parent.mkdir(parents=True)
    module_path.write_text(function_source, encoding="utf-8")
    (method_dir / "bundle.mthds").write_text(mthds, encoding="utf-8")

    pipe_func_config = get_config().interpreter.pipe_func
    previous_mode = pipe_func_config.execution_mode
    pipe_func_config.execution_mode = "local_sandbox"
    library_manager = get_library_manager()
    try:
        build_library_id, _ = library_manager.open_library()
        try:
            # Scoped, so a later test in the same worker never inherits the id of a library this helper tore down.
            with scoped_current_library(library_id=build_library_id):
                library_manager.load_libraries(library_id=build_library_id, library_dirs=[method_dir])
                yield build_pipe_func_execution_request(
                    job_metadata=job_metadata,
                    pipe_code=pipe_code,
                    function_name=function_name,
                    working_memory=working_memory,
                    pipe_run_params=PipeRunParams(
                        run_mode=PipeRunMode.LIVE, pipe_stack_limit=10, max_pipe_runs=1000, max_loop_turns=10, batch_max_concurrency=None
                    ),
                )
        finally:
            library_manager.teardown(library_id=build_library_id)
    finally:
        pipe_func_config.execution_mode = previous_mode


def run_entrypoint(
    *,
    mocker: MockerFixture,
    request: PipeFuncExecutionRequest,
    work_dir: Path,
    input_files_dir: Path | None = None,
    returned_files_dir: Path | None = None,
) -> Path:
    """Run the entrypoint as a sandbox runs it: its arguments are the request, the result file, the unpacked call files and the directories given.

    The test session's Pipelex stands in for the one the entrypoint boots in a sandbox. Returns the result file's path.
    """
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
    if returned_files_dir is not None:
        assert input_files_dir is not None, "The entrypoint takes the returned files' directory after the input files' one"
        argv.append(str(returned_files_dir))
    mocker.patch.object(sys, "argv", argv)
    mocker.patch.object(Pipelex, "make")
    mocker.patch.object(Pipelex, "teardown_if_needed")
    with scoped_current_library(library_id=TRANSPORTED_LIBRARY_ID):
        try:
            pipe_func_transported_entrypoint.main()
        finally:
            get_library_manager().teardown(library_id=TRANSPORTED_LIBRARY_ID)
    return result_path


def run_in_sandbox(
    *,
    mocker: MockerFixture,
    request: PipeFuncExecutionRequest,
    work_dir: Path,
    input_files_dir: Path | None = None,
    returned_files_dir: Path | None = None,
) -> PipeFuncExecutionResponse:
    """Run the entrypoint as a sandbox runs it, and read its response back."""
    result_path = run_entrypoint(
        mocker=mocker, request=request, work_dir=work_dir, input_files_dir=input_files_dir, returned_files_dir=returned_files_dir
    )
    return PipeFuncExecutionResponse.model_validate_json(result_path.read_text(encoding="utf-8"))
