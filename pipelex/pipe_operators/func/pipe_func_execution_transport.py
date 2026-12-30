from pathlib import Path
from typing import Any, cast

from mthds.protocol.problem.registry import CoreCode
from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME, WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.held_values import count_held_values
from pipelex.core.stuffs.stored_value_loader import StoredValuesBudget, load_stored_values
from pipelex.core.stuffs.stored_value_storer import store_large_values
from pipelex.core.stuffs.stored_value_walker import find_unloaded_stored_values
from pipelex.core.stuffs.stuff import Stuff
from pipelex.errors.code_location import reported_raise_site
from pipelex.errors.problem import DiagnosticCause, PipelexProblem, ProblemDiagnostics, ProblemView, cap_problem_text, make_problem
from pipelex.interpreter_hub import get_current_library, get_library_manager, get_required_concept
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.libraries.concepts_libraries import typed_by_crate_concepts, typed_by_crate_concepts_off_loop
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files
from pipelex.pipe_operators.func.exceptions import PipeFuncRaisedError, PipeFuncTransportError
from pipelex.pipe_operators.func.pipe_func_execution_dtos import (
    DEFAULT_PIPE_FUNC_TIMEOUT_SECONDS,
    PipeFuncExecutionRequest,
    PipeFuncExecutionResponse,
    PipeFuncRaisedReport,
)
from pipelex.pipe_operators.func.pipe_func_executor_protocol import PipeFuncExecutionResult
from pipelex.pipe_operators.func.pipe_func_input_files import (
    PipeFuncInputFilesManifest,
    find_input_files,
    write_input_files,
    write_input_files_manifest,
)
from pipelex.pipe_operators.func.pipe_func_returned_files import (
    configured_returned_file_limits,
    received_file_addresses,
    returned_file_paths,
    store_returned_files,
)
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.storage_scope import GENERATED_CONTENT_LEAF
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, has_work_policy, is_work_policy_askable

# The transport DTOs (``PipeFuncExecutionRequest`` / ``PipeFuncExecutionResponse``) live in the leaf
# ``pipe_func_execution_dtos`` module so the executor protocol can reference them without a hub cycle;
# they are re-exported here (and genuinely used by the builders below), so existing
# ``from ...pipe_func_execution_transport import PipeFuncExecutionRequest`` imports keep working.

MAX_REPORTED_CAUSES = 10
"""The most causes the diagnostics of a function's report keep: the first ones, nearest the error the function raised.

A report's causes are the cause chain of what the function raised, which Python built and which is a handful of errors
deep in practice, but the report is a file the function can write itself, with any number of causes in it, and none of
them may travel whole into a stored run report. The first cause is the class of what the function raised, which the
problem's message names too.
"""


def build_pipe_func_execution_request(
    *,
    job_metadata: JobMetadata,
    pipe_code: str,
    function_name: str,
    working_memory: WorkingMemory,
    pipe_run_params: PipeRunParams,
    timeout_seconds: float = DEFAULT_PIPE_FUNC_TIMEOUT_SECONDS,
) -> PipeFuncExecutionRequest:
    """Package one PipeFunc call for out-of-process execution: the current library's crate, the call's tree, and the transported inputs.

    Shared by every out-of-process executor — the in-process sandbox one and the Temporal in-workflow
    one — so the request shape is defined once. Reads the crate from the current library via the
    library manager; both the ``load_libraries`` (hosted dir-load) and the ``load_from_crate``
    (transported, workflow) paths make it available through ``get_crate``. Building the request is
    pure/deterministic, so it is safe to call inside a Temporal workflow before dispatching.

    ``timeout_seconds`` is the PipeFunc kill-timeout that rides on the request. **The timeout is
    plugin-configured**: core has no key for it — ``[interpreter.pipe_func]`` holds ``execution_mode``
    and the limits on returned files — and each out-of-process executor reads it from its own plugin configuration
    root (our Daytona plugin's ``pipe_func_timeout_seconds``, for one). Callers that have one pass it;
    it falls back to the module default otherwise.

    The request's job metadata carries every constraint in force for the step, its own and its enclosing pipes', so
    whatever fetches a file for the call holds it to the same file formats wherever it runs
    (`pipelex.system.fetched_file_constraints`).
    """
    library_id = get_current_library()
    crate = get_library_manager().get_crate(library_id=library_id)
    if crate is None:
        msg = f"Cannot run PipeFunc '{function_name}' out-of-process: no crate is available for the current library '{library_id}'."
        raise PipeFuncTransportError(msg)

    # The call names its own Python root by digest: the method tree its step was read from, or the tree of the files
    # submitted beside the bundles parsed from content strings. No file's bytes travel with it.
    tree_bundle_ref = crate.tree_bundles.get(pipe_code)
    return PipeFuncExecutionRequest(
        crate=crate,
        tree_digest=tree_bundle_ref.tree_digest if tree_bundle_ref is not None else None,
        working_memory_raw=working_memory.dump_for_transport(),
        pipe_code=pipe_code,
        function_name=function_name,
        job_metadata=job_metadata,
        pipe_run_params=pipe_run_params,
        timeout_seconds=timeout_seconds,
    )


def pipe_func_execution_result_from_response(response: PipeFuncExecutionResponse) -> PipeFuncExecutionResult:
    """Rebind a transported response into a PipeFuncExecutionResult against THIS process's registry.

    The output rode back as a transported working memory whose main stuff is the PipeFunc output;
    hydrating it here resolves the stuff's concept ref through the current library and rebinds the
    class from that concept's ``structure_class_name`` (present for native and inline-structure
    concepts; a customer output class shipped only as .py is a known, deferred limitation).

    Raises:
        WorkRefusedError: The work policy refuses to rebuild a memory of its size. In workflow code only
            the run's own policy is asked, the memory having been read before in the activity that ran the call.
    """
    _ask_to_rebuild_response(response=response, caller_identity=get_current_caller_identity())
    content = _hydrate_response_output(response=response).content
    return PipeFuncExecutionResult(
        content=content,
        function_module=response.function_module,
        function_qualname=response.function_qualname,
    )


async def inline_stored_values_for_sandbox(
    *, request: PipeFuncExecutionRequest, budget: StoredValuesBudget | None = None
) -> PipeFuncExecutionRequest:
    """The request with every stored value its memory holds read from the run's storage and held inline: what a sandbox can read.

    A sandbox reaches no storage, so a stored `Text`, `Markdown`, `Html` or `JSON` value would reach the function there as
    a reference it cannot read. A host dispatching a call to a sandbox calls this where it reaches the run's storage, in
    the activity running the call on a host runtime, before handing the request over, and
    `store_large_values_of_sandbox_response` on the response once the sandbox returns it. The function receives its
    whole memory, so every stored value of it is loaded, under the run's read scope, a bounded number at a time. The
    inline request goes to the sandbox by upload, never through a workflow's history.

    The memory is typed by the run's own library when this process holds it, such as in a local run, and otherwise by
    a library loaded from the crate's concepts (`typed_by_crate_concepts_off_loop`).

    A value may be given by an http(s) address rather than a storage URL, and is then fetched here. When an input of the
    step or of an enclosing pipe holds a file at that same address, the response is judged against that input's
    `file_formats`, on the constraints the request carries, as `write_input_files_for_sandbox` judges a file.

    With a `budget`, the values loaded are held to a total in bytes of text and in JSON values, each checked before a text
    is parsed, and parsed off the event loop. A value the memory already holds inline is not counted.

    Args:
        request: The call's request, as `build_pipe_func_execution_request` built it.
        budget: The most the stored values may hold together, `None` for the runtime's general limits alone.

    Returns:
        A copy of the request whose memory holds every value inline; the request itself when it holds no stored value.

    Raises:
        UriReadRefusedError: A stored value's URL is outside the run's read scope.
        UriTextTooLargeError: A stored value is past `[runtime.network] max_fetch_bytes`.
        StoredValuesBudgetError: The stored values hold more together than `budget`, as `input.too_large`.
        UriTextNotUtf8Error: The stored bytes of a value are not UTF-8.
        StoredValueUnreadableError: A stored text is not a value of its content's kind.
        PipelineInputFileFormatError: A value's address serves a file the caller also gave, in none of the formats an input
            holding that file takes.
        PipeReceivedFileFormatError: It serves one an earlier step produced, in none of them.
    """
    async with typed_by_crate_concepts_off_loop(crate=request.crate):
        working_memory = hydrate_working_memory(request.working_memory_raw)
        stored_values = find_unloaded_stored_values(roots={stuff_name: stuff.content for stuff_name, stuff in working_memory.root.items()})
        if not stored_values:
            return request
        with checking_fetched_files(constraints=request.job_metadata.fetched_file_constraints):
            await load_stored_values(
                stored_values=stored_values,
                read_scope=request.job_metadata.run_metadata.read_scope,
                storage_provider=get_storage_provider(),
                budget=budget,
            )
        for stored_value in stored_values:
            stored_value.content.hold_value_inline()
        return request.model_copy(update={"working_memory_raw": working_memory.dump_for_transport()})


async def write_input_files_for_sandbox(
    *, request: PipeFuncExecutionRequest, directory: Path, max_file_bytes: int, max_total_bytes: int
) -> PipeFuncInputFilesManifest:
    """Write the files of the step's declared inputs, and their manifest, into `directory` for a sandbox to receive.

    A sandbox reaches no storage and holds no secret, so the host reads the files. A host dispatching a call to a sandbox
    calls this where it reaches the run's storage, before a sandbox is provisioned, so a file that cannot be read or is
    past a limit costs no sandbox. Its client then carries the whole directory over, each file at the path it has here,
    and the process that runs the call there takes the directory's path (`run_pipe_func_transported_at`, or the last
    argument of `pipe_func_transported_entrypoint`). The host deletes the directory once the files are sent.

    The files are those of the inputs the step declares, at any depth of them, and no other file of the run: the memory
    the request carries is the run's whole memory. Each is read under the run's read scope, one at a time through the
    disk, and a URL several values name is written once. A file fetched from an http(s) URL is judged against the
    `file_formats` of the step's input and of every enclosing pipe's input that holds it, on the constraints the request
    carries in its job metadata, so the refusal is the same in the step's own process and in any other, such as a
    worker's activity. A host has nothing to put in force first.

    Args:
        request: The call's request, as `build_pipe_func_execution_request` or `inline_stored_values_for_sandbox` gives it.
        directory: An existing, empty directory of the host's, which the caller deletes on every path.
        max_file_bytes: The most bytes one file may hold. A file at an http(s) URL is held to
            `[runtime.network] max_fetch_bytes` as well.
        max_total_bytes: The most bytes the files of the call may hold together.

    Returns:
        The manifest, as written to `manifest.json` in the directory. It is written for a call whose inputs hold no file
        too, with an empty list, and its `files` then tells the host that there is nothing to send.

    Raises:
        PipeFuncTransportError: The request's crate holds no step of the code the request names.
        UriReadRefusedError: A file's URL is a storage key outside the run's read scope, or a local path, on a scoped run.
        SsrfBlockedError: An http(s) URL, or one of its redirects, leads to a private address.
        PipeFuncInputFileError: A file does not exist, cannot be read, or passes a limit; it names the step's input.
        PipelineInputFileFormatError: A fetched file the caller gave is in none of the formats an input holding it takes;
            it names that input.
        PipeReceivedFileFormatError: A fetched file an earlier step produced is in none of them.
    """
    pipe_blueprint = request.crate.pipes.get(request.pipe_code)
    if pipe_blueprint is None:
        msg = f"The crate of the PipeFunc call holds no pipe '{request.pipe_code}'"
        raise PipeFuncTransportError(msg)
    async with typed_by_crate_concepts_off_loop(crate=request.crate):
        files_to_read = find_input_files(
            working_memory=hydrate_working_memory(request.working_memory_raw),
            input_names=list(pipe_blueprint.input_names),
        )
    with checking_fetched_files(constraints=request.job_metadata.fetched_file_constraints):
        manifest = await write_input_files(
            files_to_read=files_to_read,
            directory=directory,
            read_scope=request.job_metadata.run_metadata.read_scope,
            storage_provider=get_storage_provider(),
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
    await write_input_files_manifest(manifest=manifest, directory=directory)
    return manifest


async def store_large_values_of_sandbox_response(
    *, request: PipeFuncExecutionRequest, response: PipeFuncExecutionResponse, returned_files_dir: Path | None = None
) -> PipeFuncExecutionResponse:
    """The sandbox's response with its output alone: its addresses checked, the files the function wrote and its large values stored.

    The counterpart of `inline_stored_values_for_sandbox` and `write_input_files_for_sandbox`, called by the host once the
    sandbox returned, where it reaches the run's storage. The sandbox reaches no storage, so what the function returned
    comes back as it left it, and is held here to what a function run in this process would be held to:

    - **Every address is checked.** Each document, image or audio the output holds, at any depth, must carry the
      unchanged address of a file of the step's declared inputs, read from the request rather than from anything the
      sandbox sent, name a file the function wrote, or be a web address. Any other fails the step as
      `pipe.output_invalid`, naming the field.
    - **The files the function wrote are checked and stored.** The sandbox client brings back the directory the function
      wrote them in, the one it named as the entrypoint's fifth argument, and passes it here as `returned_files_dir`. Each
      file is held to `[interpreter.pipe_func] max_returned_file_bytes`, and the files of the call together to
      `max_returned_files_bytes`, its type is read from its bytes and must be one a function may return, it may hold no
      macro, and its name may not hold a path; it is then stored under `{storage_scope}/generated/`, and the output carries
      its stored address (`pipe_func_returned_files`).
    - **Its large values are stored** under `{storage_scope}/generated/`, as a function run in this process would have
      them, so the output crosses into a workflow's history as its reference.

    The response keeps the output alone, the memory's main stuff, which is all its reader takes
    (`pipe_func_execution_result_from_response`), since the rest is the memory the sandbox received, inline. A dry run's
    storage scope stores nothing.

    Args:
        request: The request the call was made with, whose crate types the output, whose step's inputs say which addresses
            the output may carry, and whose run's scope stores it.
        response: The response the sandbox returned.
        returned_files_dir: The directory of the files the function wrote, as the sandbox client brought it back to this
            host, which the caller deletes once this returns. `None` when the client brings none back: a file the function
            wrote then fails the step.

    Returns:
        The response whose output memory holds the output alone, its files and large values as references.

    Raises:
        PipeFuncTransportError: The request's crate holds no step of the code the request names, the response names
            another concept than the step's output, or the function wrote a file and no directory was brought back.
        PipeFuncReturnedFileError: An address of the output is neither a received file, nor one the function wrote, nor a
            web address, or a file the function wrote is refused; it names the fields.
    """
    pipe_blueprint = request.crate.pipes.get(request.pipe_code)
    if pipe_blueprint is None:
        msg = f"The crate of the PipeFunc call holds no pipe '{request.pipe_code}'"
        raise PipeFuncTransportError(msg)
    async with typed_by_crate_concepts_off_loop(crate=request.crate):
        received = received_file_addresses(
            working_memory=hydrate_working_memory(request.working_memory_raw), input_names=list(pipe_blueprint.input_names)
        )
        output_stuff = _sandbox_output_stuff(request=request, response=response)
        storage_scope = request.job_metadata.run_metadata.storage_scope
        await store_returned_files(
            content=output_stuff.content,
            directory=returned_files_dir,
            received=received,
            storage_provider=get_storage_provider(),
            storage_scope=storage_scope,
            limits=configured_returned_file_limits(),
            pipe_code=request.pipe_code,
            output_concept_ref=output_stuff.concept.concept_ref,
        )
        await store_large_values(
            roots={"output": output_stuff.content},
            storage_provider=get_storage_provider(),
            storage_scope=storage_scope,
            leaf=GENERATED_CONTENT_LEAF,
        )
        output_memory = WorkingMemoryFactory.make_empty()
        output_memory.set_new_main_stuff(stuff=output_stuff)
        return response.model_copy(update={"output_memory_raw": output_memory.dump_for_transport()})


def returned_file_paths_of_sandbox_response(*, request: PipeFuncExecutionRequest, response: PipeFuncExecutionResponse) -> list[str]:
    """The paths of the files the function wrote, relative to the call's directory of returned files, as the response names them.

    A sandbox client brings back only these from the sandbox, before it calls `store_large_values_of_sandbox_response`:
    every other file of the directory is no file the function returned. The paths are what the sandbox sent: one that is
    absolute, empty or climbs out of the directory fails the step here, as `pipe.output_invalid`, a client still follows no link out of the directory
    when it copies a file, and the host checks each path again when it stores the files.

    Args:
        request: The request the call was made with, whose crate types the output.
        response: The response the sandbox returned.

    Returns:
        Each distinct path once, with forward slashes, such as `k2x9/filled.xlsx`, in sorted order.

    Raises:
        PipeFuncTransportError: The response names another concept than the step's output.
        PipeFuncReturnedFileError: The response names a path that is no plain path inside the directory, which only a
            function forging it makes; it names the field.
    """
    with typed_by_crate_concepts(crate=request.crate):
        output_stuff = _sandbox_output_stuff(request=request, response=response)
    return returned_file_paths(content=output_stuff.content, pipe_code=request.pipe_code, output_concept_ref=output_stuff.concept.concept_ref)


def _ask_to_rebuild_response(*, response: PipeFuncExecutionResponse, caller_identity: CallerIdentity | None) -> None:
    """Ask the work policy before the memory a response carries, which the called process wrote, is rebuilt into values.

    Raises:
        WorkRefusedError: The policy refuses a memory of its size.
    """
    if is_work_policy_askable():
        nb_values = count_held_values(value=response.output_memory_raw)
        check_work(place=WorkPlace.FUNCTION_RESPONSE_READ, amounts={WorkMeasure.VALUES: nb_values}, caller_identity=caller_identity)


def _hydrate_response_output(*, response: PipeFuncExecutionResponse) -> Stuff:
    """The output a response carries, its memory's main stuff, rebuilt by its concept's class.

    What the function returned was never checked here before, so the pattern searches of its fields, list items included,
    share one budget, as a generated output's do. The rest of the memory is what the call received: it is left as it is,
    so that an input's own searches take nothing from the output's budget.
    """
    memory_raw = response.output_memory_raw
    stuffs_raw: dict[str, Any] = memory_raw.get("root", {})
    aliases: dict[str, str] = memory_raw.get("aliases", {})
    main_stuff_name = MAIN_STUFF_NAME if MAIN_STUFF_NAME in stuffs_raw else aliases.get(MAIN_STUFF_NAME, MAIN_STUFF_NAME)
    output_root = {main_stuff_name: stuffs_raw[main_stuff_name]} if main_stuff_name in stuffs_raw else {}
    with charging_pattern_searches_to(budget=PatternSearchBudget.for_output(lets_work_refusals_out=True)):
        output_memory = hydrate_working_memory({"root": output_root, "aliases": aliases})
    return output_memory.get_main_stuff()


def _sandbox_output_stuff(*, request: PipeFuncExecutionRequest, response: PipeFuncExecutionResponse) -> Stuff:
    """The output a sandbox returned, typed by the concept the step declares, under the crate's concepts.

    The response names the output's concept, and the sandbox wrote it: a response naming another concept than the step's
    output could type an address as plain data that no check reads, so it is refused.

    Raises:
        PipeFuncTransportError: The crate holds no pipe of the request's code, or the response names another concept.
        WorkRefusedError: The work policy refuses to rebuild a memory of its size.
    """
    _ask_to_rebuild_response(response=response, caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=request.job_metadata.run_metadata))
    pipe_blueprint = request.crate.pipes.get(request.pipe_code)
    if pipe_blueprint is None:
        msg = f"The crate of the PipeFunc call holds no pipe '{request.pipe_code}'"
        raise PipeFuncTransportError(msg)
    domain_code = request.pipe_code.rpartition(".")[0]
    declared_concept = get_required_concept(
        concept_ref=ConceptFactory.make_concept_ref_with_domain_from_concept_ref_or_code(
            domain_code=domain_code,
            concept_ref_or_code=parse_concept_with_multiplicity(pipe_blueprint.output).concept_ref_or_code,
        )
    )
    output_stuff = _hydrate_response_output(response=response)
    if output_stuff.concept.concept_ref != declared_concept.concept_ref:
        msg = (
            f"The sandbox's response to the PipeFunc call of '{request.pipe_code}' names the concept "
            f"'{output_stuff.concept.concept_ref}' for its output, where the step declares '{declared_concept.concept_ref}'"
        )
        raise PipeFuncTransportError(msg)
    return output_stuff


def pipe_func_raised_report(*, error: PipeFuncRaisedError) -> PipeFuncRaisedReport:
    """The report a transported call writes to its result file when the function it calls raised `error`.

    The problem is `error`'s in the operator's view, built where the function ran: its code is `pipe.function_raised`,
    its parameters name the function and the step, and its diagnostics name the class of what the function raised and
    never its text, which can quote the run's inputs.
    """
    return PipeFuncRaisedReport(problem=error.to_problem(view=ProblemView.OPERATOR).to_wire())


def read_pipe_func_raised_report(*, result_json: str | bytes) -> PipelexProblem | None:
    """The problem of a function that raised in a transported call, read from the call's result file; `None` when it holds none.

    An out-of-process executor reads the result file of a call whose sandbox exited non-zero with it: a report means the
    function itself raised, and the executor raises a Pipelex error carrying the problem, which the step then reports
    as `pipe.function_raised`; no report means the sandbox failed another way, and the failure keeps a code of its own.

    The file was written where the function ran, and the function can write it too, so only what `pipe.function_raised`
    lets it say is kept: a report of another code is no report, the sentences, the domain, the verdict and the step
    are rendered again from the registry with the parameters the code declares, and the diagnostics keep the class of
    the error, its message, the classes and codes of its first :data:`MAX_REPORTED_CAUSES` causes, every one of these
    texts capped at :data:`~pipelex.errors.problem.MAX_PROBLEM_TEXT_LENGTH` characters, where it was raised as far as
    each location names code by names and lines (:func:`~pipelex.errors.code_location.reported_raise_site`), and the
    runtime's version when it is a public version number (:func:`_reported_runtime_version`).

    Args:
        result_json: The content of the result file.

    Returns:
        The problem in the operator's view, or `None` when the file holds no report of the function's failure.

    Raises:
        WorkRefusedError: The work policy refuses to parse a file of its size. The question names the caller current where
            the executor reads the file.
    """
    if has_work_policy():
        nb_bytes = len(result_json) if isinstance(result_json, bytes) else len(result_json.encode("utf-8"))
        check_work(place=WorkPlace.FUNCTION_RESPONSE_READ, amounts={WorkMeasure.BYTES: nb_bytes})
    try:
        report = PipeFuncRaisedReport.model_validate_json(result_json)
    except ValidationError:
        return None
    # The raise site is read apart, as it was written, so a malformed location drops itself and never the report.
    written_problem = dict(report.problem)
    written_diagnostics: Any = written_problem.get("diagnostics")
    written_raised_at: Any = None
    if isinstance(written_diagnostics, dict):
        kept_diagnostics = dict(cast("dict[str, Any]", written_diagnostics))
        written_raised_at = kept_diagnostics.pop("raised_at", None)
        written_problem["diagnostics"] = kept_diagnostics
    try:
        written = PipelexProblem.model_validate(written_problem)
    except ValidationError:
        return None
    if written.code != CoreCode.PIPE_FUNCTION_RAISED:
        return None
    diagnostics: ProblemDiagnostics | None = None
    if written.diagnostics is not None:
        causes: list[DiagnosticCause] = []
        for cause in (written.diagnostics.causes or [])[:MAX_REPORTED_CAUSES]:
            code = cap_problem_text(text=cause.code) if cause.code is not None else None
            causes.append(DiagnosticCause(error_class=cap_problem_text(text=cause.error_class), code=code))
        diagnostics = ProblemDiagnostics(
            error_class=cap_problem_text(text=written.diagnostics.error_class),
            message=cap_problem_text(text=written.diagnostics.message),
            causes=causes or None,
            raised_at=reported_raise_site(written=written_raised_at),
            runtime_version=_reported_runtime_version(written=written.diagnostics.runtime_version),
        )
    return make_problem(
        code=CoreCode.PIPE_FUNCTION_RAISED,
        view=ProblemView.OPERATOR,
        params=written.params.as_wire() if written.params is not None else None,
        diagnostics=diagnostics,
    )


def _reported_runtime_version(*, written: str | None) -> str | None:
    """The runtime version a function's report names, kept only when it is a public version number; `None` otherwise.

    The version rides the metadata view of the problem too (`problem_metadata`), which holds no sentence and no name a
    user wrote, while a report is a file the function can write itself. A version number, normalized and with no local
    label, is digits and a release marker at most, so it says nothing else; a text that is no such number, or that the
    cap at `MAX_PROBLEM_TEXT_LENGTH` characters cuts, is dropped rather than kept.
    """
    if written is None:
        return None
    try:
        version = Version(cap_problem_text(text=written))
    except InvalidVersion:
        return None
    if version.local is not None:
        return None
    return str(version)
