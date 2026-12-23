import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.config import get_config
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, HeldFile
from pipelex.core.method_trees.tree_files import write_call_files
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_library_manager, scoped_current_library, set_current_library
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.pipe_func_call_files import read_pipe_func_call_files
from pipelex.pipe_operators.func.direct_pipe_func_executor import TRANSPORTED_LIBRARY_ID, DirectPipeFuncExecutor
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionRequest, PipeFuncExecutionResponse
from pipelex.pipe_operators.func.pipe_func_execution_transport import build_pipe_func_execution_request
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode

# A method whose ONLY custom source is the PipeFunc — its output structure (Greeting) is a concept
# declared in the .mthds, NOT a shipped .py. The box must regenerate `structures.py` from the crate's
# concepts so the func's `from structures import greet_demo__Greeting` resolves.
_GREET_MTHDS = """\
domain = "greet_demo"
description = "Greeting demo for structure regeneration"

[concept.Greeting]
description = "A greeting"
[concept.Greeting.structure]
text = { type = "text", description = "the greeting text", required = true }

[pipe.greet]
type = "PipeFunc"
description = "Build a greeting via customer code"
output = "Greeting"
function_name = "greet_demo_funcs.greeting.greet_it"
"""

_GREET_FUNC = """\
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.system.registries.func_registry import pipe_func

from greet_demo_funcs.wording import GREETING_TEXT
from structures import greet_demo__Greeting


@pipe_func()
async def greet_it(working_memory: WorkingMemory) -> greet_demo__Greeting:
    return greet_demo__Greeting(text=GREETING_TEXT)
"""

_GREET_WORDING = 'GREETING_TEXT = "hello from generated structures"\n'


def _job_metadata() -> JobMetadata:
    return JobMetadata(run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="user", pipeline_run_id="run"))


def _dry_run_params() -> PipeRunParams:
    return PipeRunParams(run_mode=PipeRunMode.DRY, pipe_stack_limit=10, max_pipe_runs=1000, max_loop_turns=10, batch_max_concurrency=None)


_HOLDER = "test_direct_executor_workdir"


@contextmanager
def _held_call_files(*, files: dict[str, str]) -> Generator[str, None, None]:
    """Hold a tree of these files in the local method file store, as the library that built a call does, and name it by digest."""
    tree = LOCAL_METHOD_FILES.hold_files(
        holder=_HOLDER, files={tree_path: HeldFile.of_bytes(data=source.encode("utf-8")) for tree_path, source in files.items()}
    )
    try:
        yield tree.digest
    finally:
        LOCAL_METHOD_FILES.release(holder=_HOLDER)


def _missing_pipe_request(*, tree_digest: str) -> PipeFuncExecutionRequest:
    return PipeFuncExecutionRequest(
        crate=LibraryCrate(),
        tree_digest=tree_digest,
        working_memory_raw={},
        pipe_code="missing_pipe",
        function_name="missing_funcs.missing_func",
        job_metadata=_job_metadata(),
        pipe_run_params=_dry_run_params(),
    )


async def _run_transported(*, request: PipeFuncExecutionRequest, tree_root: Path | None = None) -> PipeFuncExecutionResponse:
    library_id = TRANSPORTED_LIBRARY_ID
    with scoped_current_library(library_id=library_id):
        try:
            if tree_root is None:
                return await DirectPipeFuncExecutor().run_pipe_func_transported(request=request)
            return await DirectPipeFuncExecutor().run_pipe_func_transported_at(request=request, tree_root=tree_root)
        finally:
            get_library_manager().teardown(library_id=library_id)


@contextmanager
def _greet_request(*, tmp_path: Path) -> Generator[PipeFuncExecutionRequest, None, None]:
    """The request a sandbox-hosted deployment builds for the greet step of a method folder holding its Python.

    The library that built it stays open while the call runs, as a run's library does: it holds the method's tree, whose
    files the call reads through the method file store.
    """
    method_dir = tmp_path / "greet_method"
    (method_dir / "greet_demo_funcs").mkdir(parents=True)
    (method_dir / "greet.mthds").write_text(_GREET_MTHDS, encoding="utf-8")
    (method_dir / "greet_demo_funcs" / "greeting.py").write_text(_GREET_FUNC, encoding="utf-8")
    (method_dir / "greet_demo_funcs" / "wording.py").write_text(_GREET_WORDING, encoding="utf-8")

    pipe_func_config = get_config().interpreter.pipe_func
    previous_mode = pipe_func_config.execution_mode
    pipe_func_config.execution_mode = "local_sandbox"
    library_manager = get_library_manager()
    try:
        build_library_id, _ = library_manager.open_library()
        set_current_library(library_id=build_library_id)
        try:
            library_manager.load_libraries(library_id=build_library_id, library_dirs=[method_dir])
            yield build_pipe_func_execution_request(
                job_metadata=_job_metadata(),
                # Qualified, as PipeFunc sends it: the transported library is keyed by pipe_ref and its lookup is strict.
                pipe_code="greet_demo.greet",
                function_name="greet_demo_funcs.greeting.greet_it",
                working_memory=WorkingMemoryFactory.make_empty(),
                pipe_run_params=_dry_run_params(),
            )
        finally:
            library_manager.teardown(library_id=build_library_id)
    finally:
        pipe_func_config.execution_mode = previous_mode


class TestDirectExecutorWorkdir:
    @pytest.mark.asyncio
    async def test_transported_run_cleans_up_workdir_on_failure(self, tmp_path: Path, mocker: MockerFixture):
        """The directory the call's files are written into must not leak, even when the transported run fails."""
        workdir = tmp_path / "transported_workdir"
        workdir.mkdir()
        mocker.patch("tempfile.mkdtemp", return_value=str(workdir))

        with _held_call_files(files={"missing_funcs.py": "x = 1\n"}) as tree_digest, pytest.raises((PipelexError, ValidationError)):
            await _run_transported(request=_missing_pipe_request(tree_digest=tree_digest))

        assert not workdir.exists()

    @pytest.mark.asyncio
    async def test_transported_run_restores_sys_path(self, tmp_path: Path, mocker: MockerFixture):
        """No sys.path entry under the workdir may survive a transported run, even a failing one."""
        workdir = tmp_path / "transported_workdir"
        workdir.mkdir()
        mocker.patch("tempfile.mkdtemp", return_value=str(workdir))

        with _held_call_files(files={"missing_funcs/helpers.py": "x = 1\n"}) as tree_digest, pytest.raises((PipelexError, ValidationError)):
            await _run_transported(request=_missing_pipe_request(tree_digest=tree_digest))

        stale_entries = [entry for entry in sys.path if Path(entry).is_relative_to(workdir)]
        assert stale_entries == []

    @pytest.mark.asyncio
    async def test_transported_run_restores_sys_path_under_a_symlinked_temp_dir(self, tmp_path: Path, mocker: MockerFixture):
        """The call's root is resolved, so a temp dir reached through a symlink (`/var` on macOS) leaves no entry behind."""
        real_workdir = tmp_path / "real_workdir"
        real_workdir.mkdir()
        linked_workdir = tmp_path / "linked_workdir"
        linked_workdir.symlink_to(real_workdir, target_is_directory=True)
        mocker.patch("tempfile.mkdtemp", return_value=str(linked_workdir))

        with _held_call_files(files={"missing_funcs/probe.py": "x = 1\n"}) as tree_digest, pytest.raises((PipelexError, ValidationError)):
            await _run_transported(request=_missing_pipe_request(tree_digest=tree_digest))

        stale_entries = [entry for entry in sys.path if Path(entry).is_relative_to(real_workdir) or Path(entry).is_relative_to(linked_workdir)]
        assert stale_entries == []

    @pytest.mark.asyncio
    async def test_transported_run_imports_by_import_path_and_generates_concept_structures(self, tmp_path: Path):
        """A PipeFunc that imports a sibling module and its output concept's structure runs in the box.

        The call names the step's tree by digest and its files are read through the method file store, every one but
        the bundles: the function's module and the module it imports are written at their tree paths, and the box
        regenerates `structures.py` from the crate's concepts, so the method ships no copy of it that could drift from
        the .mthds.
        """
        with _greet_request(tmp_path=tmp_path) as request:
            assert request.tree_digest is not None
            call_files = await read_pipe_func_call_files(tree_digest=request.tree_digest, read_scope=None)
            assert sorted(call_files) == ["greet_demo_funcs/greeting.py", "greet_demo_funcs/wording.py"]

            response = await _run_transported(request=request)

        assert response.function_module == "greet_demo_funcs.greeting"
        assert response.function_qualname == "greet_it"
        assert "greet_demo_funcs.greeting" not in sys.modules

    @pytest.mark.asyncio
    async def test_transported_run_at_a_root_the_client_filled(self, tmp_path: Path):
        """A sandbox client may unpack the call's files itself and hand the directory over; nothing is written beside them."""
        tree_root = (tmp_path / "unpacked").resolve()
        tree_root.mkdir()
        with _greet_request(tmp_path=tmp_path) as request:
            assert request.tree_digest is not None
            write_call_files(files=await read_pipe_func_call_files(tree_digest=request.tree_digest, read_scope=None), destination=tree_root)

            response = await _run_transported(request=request, tree_root=tree_root)

        assert response.function_qualname == "greet_it"
        assert (tree_root / "structures.py").is_file()
        assert not list(tree_root.rglob("__pycache__"))

    @pytest.mark.builds_problems_without_required_params(reason="the transported call runs below the PipeFunc step, whose wrapper names the pipe")
    @pytest.mark.asyncio
    async def test_a_transported_run_past_its_deadline_names_the_function_and_the_limit(self, tmp_path: Path, mocker: MockerFixture):
        """The runaway-code guard's refusal is `pipe.function_timed_out`, naming the function and the limit it passed."""
        mocker.patch.object(DirectPipeFuncExecutor, "_run_pipe_func", side_effect=TimeoutError)

        with _greet_request(tmp_path=tmp_path) as request, pytest.raises(PipelexError) as raised:
            await _run_transported(request=request.model_copy(update={"timeout_seconds": 7}))

        caller = raised.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == CoreCode.PIPE_FUNCTION_TIMED_OUT
        assert caller.params is not None
        assert caller.params.as_wire() == {"function": "greet_demo_funcs.greeting.greet_it", "timeout": 7}
