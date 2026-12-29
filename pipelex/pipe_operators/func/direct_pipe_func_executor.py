import asyncio
import shutil
import tempfile
from contextlib import AbstractAsyncContextManager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from mthds.method_tree.exceptions import MethodTreeRefusedError, TreeSourceError
from mthds.method_tree.models import MethodTree
from mthds.method_tree.written_tree import read_written_tree
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex import log
from pipelex.codegen.emitters.python_structures import emit_python_structures
from pipelex.codegen.resolved_concepts import resolve_concepts_from_crate
from pipelex.core.concepts.refused_search import work_refusal_under
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.method_trees.exceptions import TreePythonError
from pipelex.core.method_trees.tree_files import write_call_files
from pipelex.core.method_trees.tree_python import TREE_PYTHON_HOLD
from pipelex.core.stuffs.stored_value_loader import load_stored_values
from pipelex.core.stuffs.stored_value_storer import store_large_values
from pipelex.core.stuffs.stored_value_walker import find_unloaded_stored_values
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_library_manager, get_required_pipe
from pipelex.kernel.func_ops import coerce_function_output, invoke_function
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.pipe_func_call_files import read_pipe_func_call_files
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files
from pipelex.pipe_operators.func.exceptions import PipeFuncExecutionError, PipeFuncRaisedError
from pipelex.pipe_operators.func.pipe_func import PipeFunc
from pipelex.pipe_operators.func.pipe_func_call_context import get_pipe_func_call_in_flight
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionRequest, PipeFuncExecutionResponse
from pipelex.pipe_operators.func.pipe_func_executor_protocol import PipeFuncExecutionResult, PipeFuncExecutorProtocol
from pipelex.pipe_operators.func.pipe_func_input_files import memory_with_input_files, read_input_file_paths
from pipelex.pipe_operators.func.pipe_func_returned_files import (
    ReturnedFilesCall,
    configured_returned_file_limits,
    mark_returned_files,
    received_file_addresses,
    returned_files_directory,
    store_returned_files,
)
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.runtime_bridge.primitives.rehydration import rehydrate_library_and_memory
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.storage_scope import GENERATED_CONTENT_LEAF

if TYPE_CHECKING:
    from collections.abc import Sequence

# The library id the transported run rebuilds under. Internal to one process (a fresh sandbox box or a
# one-shot subprocess), so a fixed id is safe — there is no other library to collide with.
TRANSPORTED_LIBRARY_ID = "pipe_func_transported_lib"


def resolve_pipe_func(*, pipe_code: str) -> PipeFunc:
    """The `PipeFunc` step of the current library a call names.

    Raises:
        PipeFuncExecutionError: The step the call names is not a `PipeFunc`.
    """
    pipe = get_required_pipe(pipe_code=pipe_code)
    if not isinstance(pipe, PipeFunc):
        msg = f"The pipe '{pipe_code}' a PipeFunc call names is a {pipe.type}, not a PipeFunc."
        raise PipeFuncExecutionError(msg)
    return pipe


class DirectPipeFuncExecutor(PipeFuncExecutorProtocol):
    """The ``direct`` execution mode: import the step's function in this process and run it here.

    The free, in-process, trusted mode core owns (mirrors ``DirectOrchestrator`` on the orchestration
    axis). It is used for local runs and inside a sandbox box, where the call's files were written to
    disk; a sandbox-dispatching executor from the out-of-tree plugin runs it out-of-process instead when
    ``execution_mode`` names a sandbox backend.

    The function is the step's own: the `PipeFunc` imports it by its import path, under the process's
    hold on its method tree's Python, and checks it (`PipeFunc.bind_function`). What running it *means*
    — async-vs-sync dispatch and the str/list -> StuffContent coercion — is the kernel's
    (``invoke_function``, then ``coerce_function_output``), so this executor is what is left once
    that is factored out: the in-process wiring of the live arm, and the whole transported arm below.
    """

    @override
    async def run_pipe_func(
        self,
        *,
        job_metadata: JobMetadata,
        pipe_code: str,
        function_name: str,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
    ) -> PipeFuncExecutionResult:
        # The step names the inputs it declares and its output's concept for its call in flight, as it names its function;
        # a call that names none finds the step in the current library.
        call_in_flight = get_pipe_func_call_in_flight(pipe_ref=pipe_code)
        input_names: Sequence[str]
        output_concept_ref: str
        if call_in_flight is not None:
            input_names = call_in_flight.input_names
            output_concept_ref = call_in_flight.output_concept_ref
        else:
            pipe_func = resolve_pipe_func(pipe_code=pipe_code)
            input_names = pipe_func.inputs.declared_names
            output_concept_ref = pipe_func.output.concept.concept_ref
        async with (
            memory_with_input_files(
                working_memory=working_memory,
                input_names=input_names,
                read_scope=job_metadata.run_metadata.read_scope,
                storage_provider=get_storage_provider(),
            ) as call_memory,
            returned_files_directory() as returned_dir,
        ):
            returned_files = ReturnedFilesCall(
                directory=returned_dir,
                received=received_file_addresses(working_memory=call_memory, input_names=input_names),
                output_concept_ref=output_concept_ref,
            )
            execution_result = await self._run_pipe_func(
                job_metadata=job_metadata,
                pipe_code=pipe_code,
                function_name=function_name,
                working_memory=call_memory.with_returned_files_directory(directory=returned_dir),
                is_storage_reachable=True,
            )
            await self._store_output(
                job_metadata=job_metadata,
                pipe_code=pipe_code,
                content=execution_result.content,
                returned_files=returned_files,
                is_storage_reachable=True,
            )
            return execution_result

    async def _run_pipe_func(
        self,
        *,
        job_metadata: JobMetadata,
        pipe_code: str,
        function_name: str,
        working_memory: WorkingMemory,
        is_storage_reachable: bool,
    ) -> PipeFuncExecutionResult:
        """Run the step's function here, loading the stored values it may read first.

        The function reads its memory synchronously, so every stored `Text`, `Markdown`, `Html` or `JSON` value the
        memory holds is loaded before it runs, under the run's read scope. That needs the run's storage, which a sandbox
        does not reach: there, `is_storage_reachable` is false, and the host that dispatched the call loaded them on its
        side (`inline_stored_values_for_sandbox` in `pipe_func_execution_transport`). What the function returned is then
        `_store_output`'s.

        `working_memory` is the call's own view of the memory, which holds the local copies of the files of the step's
        declared inputs and the directory where the function writes the files it returns: its caller wrote the copies
        before this, so a file that cannot be read fails the call before the function runs, and deletes both after it.
        """
        if is_storage_reachable:
            await self._load_stored_values(job_metadata=job_metadata, working_memory=working_memory)
        log.verbose(f"Running PipeFunc in-process with function '{function_name}'")
        # The step imported and checked its function before the run (its `_validate_before_run`), and names it for its
        # call in flight; a call that names none, the transported run's, finds the step in the current library, which
        # binds it once. The call itself — async/sync dispatch, return coercion — is the kernel's, so an out-of-process
        # executor and this one share one definition of what running a function means. What the function raised is
        # marked as its own, `PipeFuncRaisedError`, so the operator, which decorates the failure with the pipe's inputs
        # and output, tells it from a failure of this seam, which keeps its own code.
        call_in_flight = get_pipe_func_call_in_flight(pipe_ref=pipe_code)
        function = call_in_flight.function if call_in_flight else resolve_pipe_func(pipe_code=pipe_code).bind_function()
        try:
            function_output = await invoke_function(function=function, memory=working_memory)
        except Exception as exc:
            # Case (2), unbounded code: the function is arbitrary user code whose exception surface cannot be
            # enumerated. Whatever it raised is its failure, a coded Pipelex error a helper raised inside it included.
            # The message names the exception's class alone: its text is the function's own, which can quote the
            # run's inputs, and `pipe.function_raised` declares no parameter to carry it.
            # The one exception is a value the work policy refused to search as the function built it: the limit is the
            # runtime's, and the caller reads the policy's refusal, as for a value any other step makes.
            work_refusal = work_refusal_under(exc=exc)
            if work_refusal is not None:
                raise work_refusal from None
            msg = f"The function raised {type(exc).__name__}"
            raise PipeFuncRaisedError(msg).with_params(function=function_name) from exc
        # Outside the function's failure: the kernel's coercion refusing what the function returned is the step's
        # output failing, `FuncOutputTypeError` with `pipe.output_invalid`, whatever shape it refused.
        call_result = coerce_function_output(function=function, function_output=function_output, function_name=function_name)
        return PipeFuncExecutionResult(
            content=call_result.content,
            function_module=call_result.function_module,
            function_qualname=call_result.function_qualname,
        )

    @staticmethod
    async def _store_output(
        *,
        job_metadata: JobMetadata,
        pipe_code: str,
        content: StuffContent,
        returned_files: ReturnedFilesCall,
        is_storage_reachable: bool,
    ) -> None:
        """Check the addresses of what the function returned, and store the files it wrote and the large values it returned.

        Where this process reaches the run's storage, every file content of the output is held to the step's received
        files, to web addresses, kept as references, and to the files the function wrote, each of which is checked and
        stored under `{storage_scope}/generated/` (`store_returned_files`), and every inline value past the inline
        threshold is stored there too, so a large output travels as its reference. A sandbox reaches no
        storage: there, the paths of the files the function wrote are only made relative to their directory
        (`mark_returned_files`), and the host that dispatched the call does the rest once
        its client brought the directory back (`store_large_values_of_sandbox_response` in `pipe_func_execution_transport`).

        It runs after the function's deadline, which is the function's own.

        Raises:
            PipeFuncReturnedFileError: An address of the output, or a file the function wrote, is refused.
        """
        if not is_storage_reachable:
            mark_returned_files(content=content, directory=returned_files.directory)
            return
        await store_returned_files(
            content=content,
            directory=returned_files.directory,
            received=returned_files.received,
            storage_provider=get_storage_provider(),
            storage_scope=job_metadata.run_metadata.storage_scope,
            limits=configured_returned_file_limits(),
            pipe_code=pipe_code,
            output_concept_ref=returned_files.output_concept_ref,
        )
        await store_large_values(
            roots={"output": content},
            storage_provider=get_storage_provider(),
            storage_scope=job_metadata.run_metadata.storage_scope,
            leaf=GENERATED_CONTENT_LEAF,
        )

    @staticmethod
    async def _load_stored_values(*, job_metadata: JobMetadata, working_memory: WorkingMemory) -> None:
        """Load every stored value the memory holds, which the function may read, under the run's read scope.

        Raises:
            UriReadRefusedError: A stored value's URL is outside the run's read scope.
            UriTextTooLargeError: A stored value is past `[runtime.network] max_fetch_bytes`.
            UriTextNotUtf8Error: The stored bytes of a value are not UTF-8.
            StoredValueUnreadableError: A stored text is not a value of its content's kind.
        """
        stored_values = find_unloaded_stored_values(roots={stuff_name: stuff.content for stuff_name, stuff in working_memory.root.items()})
        await load_stored_values(
            stored_values=stored_values,
            read_scope=job_metadata.run_metadata.read_scope,
            storage_provider=get_storage_provider(),
        )

    @override
    async def run_pipe_func_transported(self, *, request: PipeFuncExecutionRequest) -> PipeFuncExecutionResponse:
        """Read and write the call's files, rebuild the library + memory, run the one PipeFunc, transport the output.

        The far-from-caller half of out-of-process execution, and the single source of truth for it: a
        sandbox box runs exactly this (its entrypoint is a thin shell over this call), and it pulls in
        no sandbox code — pure open core — so a box needs only ``pipelex`` installed. Unlike the
        runner/worker, it deliberately imports and executes customer code, because it runs INSIDE the
        isolation boundary. The output rides back wrapped in a working memory so it round-trips with its
        concept (and thus its dynamic-class identity), rebound against the receiver's registry.

        The call's files are read through the method file store under the run's read scope, which this process must
        reach, and written into a fresh temporary directory, removed on every path. A sandbox, which reaches no store,
        receives them from its client instead, unpacked into the directory `run_pipe_func_transported_at` runs in.
        """
        # Resolved, so the root the hold puts on sys.path is the one the import system reports for its modules
        # (`/var` is `/private/var` on macOS).
        tree_root = Path(tempfile.mkdtemp(prefix="pipelex_pipe_func_")).resolve()
        try:
            if request.tree_digest is not None:
                call_files = await read_pipe_func_call_files(tree_digest=request.tree_digest, read_scope=request.job_metadata.run_metadata.read_scope)
                write_call_files(files=call_files, destination=tree_root)
            # This process reads the method file store, so it reaches the run's storage too.
            return await self.run_pipe_func_transported_at(request=request, tree_root=tree_root, is_storage_reachable=True)
        finally:
            shutil.rmtree(tree_root, ignore_errors=True)

    async def run_pipe_func_transported_at(
        self,
        *,
        request: PipeFuncExecutionRequest,
        tree_root: Path,
        is_storage_reachable: bool = False,
        input_files_dir: Path | None = None,
        returned_files_dir: Path | None = None,
    ) -> PipeFuncExecutionResponse:
        """Run a transported call with its Python root at `tree_root`, a directory holding the files of the call's tree.

        The caller wrote the files of the tree the request names there, every one but the `.mthds` files, at their tree
        paths (`read_pipe_func_call_files`, `write_call_files`): a sandbox client unpacks them into the sandbox itself,
        such as from one archive per call, and hands the directory over. The directory is the call's import root: it goes
        first on `sys.path` under the process's hold on its Python, and the function is imported from it under its real
        import path.

        `is_storage_reachable` says whether this process reaches the run's storage, as a process reading the method file
        store does: the stored values the memory holds are then loaded before the function runs, and the large values it
        returns stored. A sandbox reaches no storage, so it leaves it false, the default: its host inlines the stored values
        before the call (`inline_stored_values_for_sandbox`) and stores the large output after it
        (`store_large_values_of_sandbox_response`).

        `input_files_dir` is the directory of the files of the step's declared inputs, with their manifest, as the host
        wrote it (`write_input_files_for_sandbox`) and its sandbox client carried it over: the function opens them through
        `working_memory.file_path(document)`. Left out, a process that reaches the run's storage reads the files itself, as
        a local run does, and one that does not hands the function none, so `file_path` refuses every file.

        `returned_files_dir` is the directory where the function writes the files it returns (`new_file_path`), an existing
        one the sandbox client brings back to the host once the call is over, the paths in the response then naming them
        relative to it (`mark_returned_files`); the host checks and stores them (`store_large_values_of_sandbox_response`).
        Left out, the call writes them in a temporary directory of its own, deleted when it ends: a process that reaches the
        run's storage stores them itself before that, and in one that does not, the host refuses every file the function
        wrote, since none comes back.

        Raises:
            PipeFuncExecutionError: The call's files cannot be read back as a tree, the manifest of its input files names a
                file outside their directory or does not read as one, or the function runs past its timeout.
            PipeFuncInputFileError: A file of the step's declared inputs cannot be read, in a process that reads them itself.
            PipelineInputFileFormatError: A file the caller gave, fetched here, is in none of the formats an input holding it
                takes.
            PipeReceivedFileFormatError: A file an earlier step produced, fetched here, is in none of them.
            PipeFuncRaisedError: The function raised; its parameters name the function and the step.
        """
        self._write_generated_structures(crate=request.crate, tree_root=tree_root)
        try:
            tree = read_written_tree(tree_root)
        except (MethodTreeRefusedError, TreeSourceError) as exc:
            msg = f"The files of the PipeFunc call for pipe '{request.pipe_code}' cannot be read back as a method tree: {exc}"
            raise PipeFuncExecutionError(msg) from exc

        # The call's Python is held for the transported library until the run ends, and unloaded before its directory
        # is removed.
        TREE_PYTHON_HOLD.acquire(tree=tree, holder=TRANSPORTED_LIBRARY_ID, label=f"the method tree of the call to '{request.pipe_code}'")
        try:
            # The step called is built in the tree written here, which holds none of its tree's bundles; it is the only
            # step `_run_transported` builds.
            written_pipe_trees = {request.pipe_code: tree} if request.tree_digest is not None else {}
            # A file this process fetches for the call is held to what the request carries, wherever it was built.
            with checking_fetched_files(constraints=request.job_metadata.fetched_file_constraints):
                return await self._run_transported(
                    request=request,
                    written_pipe_trees=written_pipe_trees,
                    is_storage_reachable=is_storage_reachable,
                    input_files_dir=input_files_dir,
                    returned_files_dir=returned_files_dir,
                )
        finally:
            TREE_PYTHON_HOLD.release(holder=TRANSPORTED_LIBRARY_ID)
            TREE_PYTHON_HOLD.unload_if_unheld()

    @staticmethod
    def _write_generated_structures(*, crate: LibraryCrate, tree_root: Path) -> None:
        """Generate the method's concept structure classes from the crate as the `structures` module, unless the call shipped one.

        The .mthds is the single source of truth for them (`resolve_concepts_from_crate` reads the crate's
        ConceptBlueprints, `emit_python_structures` projects a `structures.py`), so a PipeFunc can
        `from structures import <domain>__<Concept>` without the method having to store or transport a
        hand-written copy that could drift from the .mthds. A file the method actually shipped at the
        same path wins — never clobber customer source.

        Domain-qualified class names are forced (`atlas_devis__PricedQuote`): the runtime ALWAYS qualifies a
        concept's structure class (`concept.structure_class_name`), and that is the exact name a
        PipeFunc's return-type validation checks against.
        """
        qualified_library = resolve_concepts_from_crate(crate).with_qualified_names()
        for emitted in emit_python_structures(qualified_library):
            generated_target = tree_root / emitted.filename
            if generated_target.exists():
                log.verbose(f"The structures file '{emitted.filename}' the method shipped was kept over the generated one")
                continue
            generated_target.parent.mkdir(parents=True, exist_ok=True)
            generated_target.write_text(emitted.content, encoding="utf-8")

    async def _run_transported(
        self,
        *,
        request: PipeFuncExecutionRequest,
        written_pipe_trees: dict[str, MethodTree],
        is_storage_reachable: bool,
        input_files_dir: Path | None,
        returned_files_dir: Path | None,
    ) -> PipeFuncExecutionResponse:
        # The crate was validated where it was assembled. Only its concepts and the one step called are built here: the
        # concepts type the memory and the output, and the step binds its function. No other step is, since building a
        # step runs its static checks, and those of a sibling depend on an environment this process need not have, such
        # as a `PipeDocGen` step's document engine, or name files of trees this process never receives.
        step_crate = request.crate.restricted_to_pipe(pipe_ref=request.pipe_code)
        if step_crate is None:
            msg = f"The crate of the PipeFunc call holds no pipe '{request.pipe_code}'"
            raise PipeFuncExecutionError(msg)
        working_memory = rehydrate_library_and_memory(
            library_id=TRANSPORTED_LIBRARY_ID,
            crate=step_crate,
            working_memory_raw=request.working_memory_raw,
            is_crate_prevalidated=True,
            written_pipe_trees=written_pipe_trees,
        )
        if working_memory is None:
            msg = f"Transported rehydration produced no working memory for pipe '{request.pipe_code}'"
            raise PipeFuncExecutionError(msg)

        pipe_func = resolve_pipe_func(pipe_code=request.pipe_code)
        try:
            pipe_func.bind_function()
        except TreePythonError as exc:
            msg = f"PipeFunc '{request.pipe_code}' cannot call its function '{request.function_name}': {exc.message}"
            raise PipeFuncExecutionError(msg) from exc

        memory_scope: AbstractAsyncContextManager[WorkingMemory]
        if input_files_dir is not None:
            memory_scope = nullcontext(working_memory.with_file_paths(file_paths=read_input_file_paths(directory=input_files_dir)))
        elif is_storage_reachable:
            memory_scope = memory_with_input_files(
                working_memory=working_memory,
                input_names=pipe_func.inputs.declared_names,
                read_scope=request.job_metadata.run_metadata.read_scope,
                storage_provider=get_storage_provider(),
            )
        else:
            memory_scope = nullcontext(working_memory)

        # Runaway-code guard: time out the PipeFunc if it runs past the request's (plan-dependent)
        # deadline. Best-effort in-process — a blocking sync function keeps its worker thread; the
        # hard kill is the execution boundary's job (the sandbox destroys the box, the subprocess is
        # terminated). The files of the inputs are read before the deadline starts, which is the function's own.
        returned_files_scope: AbstractAsyncContextManager[Path] = (
            nullcontext(returned_files_dir) if returned_files_dir is not None else returned_files_directory()
        )
        try:
            async with memory_scope as call_memory, returned_files_scope as returned_dir:
                returned_files = ReturnedFilesCall(
                    directory=returned_dir,
                    received=received_file_addresses(working_memory=call_memory, input_names=pipe_func.inputs.declared_names),
                    output_concept_ref=pipe_func.output.concept.concept_ref,
                )
                execution_result = await asyncio.wait_for(
                    self._run_pipe_func(
                        job_metadata=request.job_metadata,
                        pipe_code=request.pipe_code,
                        function_name=request.function_name,
                        working_memory=call_memory.with_returned_files_directory(directory=returned_dir),
                        is_storage_reachable=is_storage_reachable,
                    ),
                    timeout=request.timeout_seconds,
                )
                await self._store_output(
                    job_metadata=request.job_metadata,
                    pipe_code=request.pipe_code,
                    content=execution_result.content,
                    returned_files=returned_files,
                    is_storage_reachable=is_storage_reachable,
                )
        except TimeoutError as exc:
            msg = f"PipeFunc '{request.function_name}' exceeded its {request.timeout_seconds}s timeout"
            raise (
                PipeFuncExecutionError(msg)
                .with_error_code(CoreCode.PIPE_FUNCTION_TIMED_OUT)
                .with_params(function=request.function_name, timeout=request.timeout_seconds)
            ) from exc
        except PipeFuncRaisedError as exc:
            # The function's own failure names its step here: no router locates it in the process that runs the call, and
            # the problem a sandbox reports for it (`pipe_func_raised_report`) is taken as it is where the call was made.
            exc.with_params(pipe=pipe_func.code)
            raise

        # Wrap the output in a memory so it round-trips with its concept (and thus its class identity).
        pipe = get_library_manager().get_library(library_id=TRANSPORTED_LIBRARY_ID).pipe_library.get_required_pipe(pipe_code=request.pipe_code)
        output_stuff = StuffFactory.make_stuff(concept=pipe.output.concept, content=execution_result.content)
        working_memory.set_new_main_stuff(stuff=output_stuff)

        return PipeFuncExecutionResponse(
            output_memory_raw=working_memory.dump_for_transport(),
            function_module=execution_result.function_module,
            function_qualname=execution_result.function_qualname,
        )
