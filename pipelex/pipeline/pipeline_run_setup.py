from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from mthds.protocol.pipeline_inputs import PipelineInputs
from mthds.protocol.problem.registry import CoreCode

from pipelex import log
from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.declared_item_count import ensure_run_item_count_allowed, validate_requested_max_declared_item_count
from pipelex.core.pipes.declared_item_count_scope import scoped_dry_run_mock_budget, scoped_max_declared_item_count
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    get_optional_entry_pipe,
    get_own_pipes,
    get_pipeline_manager,
    get_required_entry_pipe,
    get_required_pipe,
    get_selectable_own_pipe_refs,
    set_current_library,
)
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_run_params import (
    FORCE_DRY_RUN_MODE_ENV_KEY,
    VariableMultiplicity,
    validate_max_loop_turns,
)
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.exceptions import PipeExecutionError, PipelineManagerAlreadyExistsError
from pipelex.pipeline.execution_seams import acquire_library_async, prepare_pipe_job
from pipelex.pipeline.pipe_run_order import PipeRunOrder
from pipelex.pipeline.pipeline_factory import PipelineFactory
from pipelex.runtime_hub import (
    get_event_log_override,
    get_otel_tracer,
    get_report_delegate,
    get_telemetry_manager,
    resolve_effective_run_mode,
)
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.configuration.configs import PipelineExecutionConfig
from pipelex.system.environment import get_optional_env
from pipelex.system.exceptions import RunParameterError, WorkRefusedError
from pipelex.system.job_metadata import validate_method_id, validate_pipeline_run_id, validate_request_id
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.run_extras import validate_run_extras
from pipelex.system.storage_scope import (
    LOCAL_STORAGE_SCOPE,
    validate_read_scope,
    validate_storage_scope,
    validate_storage_scope_within_read_scope,
)
from pipelex.system.telemetry.current_span import host_span_to_join
from pipelex.system.telemetry.events import EventName, EventProperty
from pipelex.system.telemetry.otel_factory import OtelFactory
from pipelex.system.template_bindings import TemplateBinding, validate_template_bindings
from pipelex.system.work_policy import is_work_policy_askable
from pipelex.tools.log.error_fields import error_fields
from pipelex.tracing.event_log_factory import make_event_log

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.system.job_metadata import OtelContext
    from pipelex.system.trace_context import TraceContext
    from pipelex.tracing.event_log_protocol import EventLogProtocol


class ValidatedRunParameters(NamedTuple):
    """The parameters a host states for a run, each validated, as `validate_run_parameters` returns them."""

    extras: dict[str, str]
    method_id: str | None
    max_declared_item_count: int | None
    max_loop_turns: int | None
    template_bindings: list[TemplateBinding]
    storage_scope: str
    read_scope: str | None


def validate_run_parameters(
    *,
    extras: dict[str, str] | None,
    method_id: str | None,
    max_declared_item_count: int | None,
    max_loop_turns: int | None,
    template_bindings: list[TemplateBinding] | None,
    output_multiplicity: VariableMultiplicity | None,
    storage_scope: str,
    read_scope: str | None,
) -> ValidatedRunParameters:
    """Validate the parameters a host states for a run, before anything of the run is registered, loaded or opened.

    The one statement of these checks, shared by the run's setup (`pipeline_run_setup`) and by a host that hands a run to
    an orchestrator without loading its method (`make_pipe_run_order`), so a start refuses a malformed request with the
    error the setup would have raised, and the setup, run on a worker, refuses the same values again.

    Raises:
        RunParameterError: The extras, a scope, a method id, a maximum declared item count, the template bindings or a
            pairing of scopes no run may take.
        DeclaredItemCountLimitError: The run's `output_multiplicity` asks for more items than the maximum in force.
    """
    # Validate the extras HERE, before the setup causes anything observable.
    #
    # `RunMetadata` validates them too, and `prepare_pipe_job` validates them at
    # its own top — but BOTH run below `add_new_pipeline` and the open tracer, so
    # a malformed mapping used to abort a run that had already registered itself
    # and opened a library and a tracer. The setup's teardown releases that state.
    # What it could not take back was a trace-start event, which this seam
    # emitted from up there too until the emission moved below the job build;
    # a run's trace root is now sent by the PostHog span exporter, with the
    # run's root pipe span.
    #
    # This is the same lesson `storage_scope` learned one seam lower, and the
    # same cure: ordering, not absence, was the defect.
    validated_extras = validate_run_extras(value=extras or {})
    # And the method id beside them, which rides every span and event of the run as they do.
    if method_id is not None:
        method_id = validate_method_id(value=method_id)
    # And the maximum declared item count, which the setup's load holds the method to: a value no runtime may set, or one
    # past the deployment's ceiling on a request's maximum, is the host's bug, refused before the run registers or a
    # library opens.
    if max_declared_item_count is not None:
        max_declared_item_count = validate_requested_max_declared_item_count(value=max_declared_item_count)
    # And the limit on a loop's turns, which the run's parameters carry to every pipe it starts: one below a turn is the
    # host's bug, refused here rather than when the run's parameters are built.
    if max_loop_turns is not None:
        max_loop_turns = validate_max_loop_turns(value=max_loop_turns)
    # And the template bindings the host states for the run, which `prepare_pipe_job` checks against the method's steps.
    validated_bindings = validate_template_bindings(value=template_bindings or [])
    # And the number of outputs the run asks for itself, held to the same maximum as a count a method declares: a live
    # run asks a model for that many items, and a dry run builds that many mock items.
    if isinstance(output_multiplicity, int) and not isinstance(output_multiplicity, bool):
        with scoped_max_declared_item_count(maximum=max_declared_item_count):
            ensure_run_item_count_allowed(count=output_multiplicity, slot="the run's output, with `output_multiplicity`")

    # And the scope, for the same reason and with more at stake.
    #
    # `prepare_pipe_job` gates it too, and that gate stays — but it runs below
    # everything listed above, so until now the OPAQUE mapping was refused
    # earlier than the field that decides where a tenant's bytes land. A scope
    # carrying `..` registered a pipeline and opened a library and a tracer
    # before anything looked at it.
    #
    # ADDITIVE, never a move: the value validated here is the caller's raw one,
    # and the setup's sentinel rebinds it to something else that only the lower
    # gate sees. `LOCAL_STORAGE_SCOPE` passes this gate unharmed — it is itself
    # a valid one-segment scope — so the sentinel is not disturbed.
    storage_scope = validate_storage_scope(value=storage_scope)

    # And the read scope beside it, with its relation to the storage scope, still
    # above everything this function causes. A run with a read scope reads only
    # under it, and it reads its own outputs back, so its storage scope must lie
    # under it. The local sentinel is refused outright beside a read scope rather
    # than checked after the setup's swap: it becomes the run id, which lies under
    # no host's prefix, and a host that scopes reads scopes writes too.
    if read_scope is not None:
        read_scope = validate_read_scope(value=read_scope)
        if storage_scope == LOCAL_STORAGE_SCOPE:
            msg = (
                "A run with a read_scope must pass its own storage_scope: the local storage scope becomes the run id, "
                "which lies under no read_scope, and the run could not read what it writes."
            )
            raise RunParameterError(msg)
        validate_storage_scope_within_read_scope(storage_scope=storage_scope, read_scope=read_scope)

    return ValidatedRunParameters(
        extras=validated_extras,
        method_id=method_id,
        max_declared_item_count=max_declared_item_count,
        max_loop_turns=max_loop_turns,
        template_bindings=validated_bindings,
        storage_scope=storage_scope,
        read_scope=read_scope,
    )


async def _resolve_entry_pipe(*, pipe_code: str, caller_identity: CallerIdentity) -> "PipeAbstract":
    """The pipe a caller's code names, refused as `get_required_entry_pipe` refuses one that names none.

    That refusal offers the nearest pipes, which compares the code with every pipe of the method, so it is made off the
    event loop, for the caller the work policy is told.
    """
    pipe = get_optional_entry_pipe(pipe_code=pipe_code)
    if pipe is not None:
        return pipe
    with scoped_caller_identity(caller_identity=caller_identity):
        return await run_method_derivation(get_required_entry_pipe, pipe_code=pipe_code)


async def _ensure_pipe_io_may_be_described(*, caller_identity: CallerIdentity) -> None:
    """Ask the work policy, before the run spends anything, about the I/O artifacts it builds from its method once it ends.

    By then it is too late to refuse them: a direct run keeps its result and only notes the refusal, and an orchestrator
    builds them in workflow code, which asks nothing. They depend on the method alone, so they are built here for the
    questions their builders ask, off the event loop, and dropped. Any other failure to build them is left to the run,
    which reports it beside its result.

    Raises:
        WorkRefusedError: The work policy refuses the artifacts.
    """
    if not is_work_policy_askable():
        return
    with scoped_caller_identity(caller_identity=caller_identity):
        try:
            await run_method_derivation(build_pipe_io_artifacts, get_own_pipes())
        except WorkRefusedError:
            raise
        except Exception as build_error:  # ruff: ignore[blind-except]
            log.debug("The I/O artifacts of a run could not be measured at its setup", fields=error_fields(exc=build_error))


async def pipeline_run_setup(
    *,
    execution_config: PipelineExecutionConfig,
    library_id: str | None = None,
    library_dirs: list[str] | None = None,
    pipe_code: str | None = None,
    mthds_contents: list[str] | None = None,
    bundle_uris: list[str] | None = None,
    inputs: PipelineInputs | WorkingMemory | None = None,
    output_name: str | None = None,
    output_multiplicity: VariableMultiplicity | None = None,
    dynamic_output_concept_ref: str | None = None,
    pipe_run_mode: PipeRunMode | None = None,
    is_mock_usage: bool = False,
    user_id: str,
    storage_scope: str,
    read_scope: str | None,
    extras: dict[str, str] | None = None,
    method_id: str | None = None,
    method_address: str | None = None,
    capture_pipe_codes: bool | None = None,
    max_declared_item_count: int | None = None,
    max_loop_turns: int | None = None,
    template_bindings: list[TemplateBinding] | None = None,
    pipeline_run_id: str | None = None,
    request_id: str | None = None,
    inputs_base_dir: Path | None = None,
    library_dirs_are_callers: bool = False,
    methods_dirs: list[Path] | None = None,
    submitted_files: Mapping[str, bytes] | None = None,
    tree_listing: MethodTreeListing | None = None,
) -> tuple[PipeJob, str, str]:
    """Set up a pipeline for execution.

    This function handles all the common setup logic for both ``execute``
    and ``start``, including library setup, pipe loading, working memory
    initialization, and pipe job creation.

    Parameters
    ----------
    execution_config:
        Pipeline execution configuration including graph tracing settings.
        Must be provided by the caller (typically resolved at the entry point).
    library_id:
        Unique identifier for the library instance. If not provided, defaults to the
        execution key the runtime mints for this run (never the ``pipeline_run_id``, which a
        caller may choose and submit again). Use a custom ID when you need to manage
        multiple library instances or maintain library state across executions.
    library_dirs:
        List of directory paths to load pipe definitions from. Combined with directories
        from the ``PIPELEXPATH`` environment variable (PIPELEXPATH directories are searched
        first). When provided alongside ``mthds_contents``, definitions from both sources
        are loaded into the library.
    pipe_code:
        Code identifying the pipe to execute. Required when ``mthds_contents`` is not
        provided. When both ``mthds_contents`` and ``pipe_code`` are provided, the
        specified pipe from the MTHDS contents will be executed (overriding any
        ``main_pipe`` defined in the contents).
    mthds_contents:
        List of MTHDS file contents as strings. The pipe to execute is determined by
        ``pipe_code`` (if provided) or the ``main_pipe`` property in the first content
        that declares one. Can be combined with ``library_dirs`` to load additional
        definitions.
    bundle_uris:
        List of URIs identifying the bundles. Used to detect if bundles were already
        loaded from library directories (e.g., via PIPELEXPATH) to avoid duplicate
        domain registration. If all resolved absolute paths are already in the loaded
        MTHDS paths, the ``mthds_contents`` loading will be skipped. A content whose URI names a file on this host
        loads as read from that file, so its steps read beside it, such as a ``PipeDocGen`` step's ``template_file``.
    inputs:
        Inputs passed to the pipeline. Can be either a ``PipelineInputs`` dictionary
        or a ``WorkingMemory`` instance.
    output_name:
        Name of the output slot to write to.
    output_multiplicity:
        Output multiplicity specification. A fixed count is held to the maximum declared item count in force, the
        deployment's raised by the run's own ``max_declared_item_count``, and one past it is refused with
        ``DeclaredItemCountLimitError`` before the run registers or a library opens, since a live run asks a model for
        that many items and a dry run builds that many mock items.
    dynamic_output_concept_ref:
        Override the dynamic output concept ref.
    pipe_run_mode:
        Pipe run mode: ``PipeRunMode.LIVE`` or ``PipeRunMode.DRY``. If not specified,
        inferred from the environment variable ``PIPELEX_FORCE_DRY_RUN_MODE``. Defaults
        to ``PipeRunMode.LIVE`` if the environment variable is not set. A keyless boot
        (``needs_inference=False``) runs a LIVE request DRY, and the run's trace, its
        graph and its pipe job all state DRY.
    is_mock_usage:
        Internal sub-flag of ``run_mode=DRY`` — only CLI access is the hidden ``--mock-usage``
        test trigger (requires ``--dry-run``, not shown in --help): when True, the dry
        LLM leaves report *non-zero* synthetic usage so the end-of-run cost report renders —
        the cheap, deterministic cross-worker cost-report validation affordance. Threaded onto
        :attr:`CogtRunParams.is_mock_usage`, which rides every assignment to the leaf in both
        direct and Temporal modes. Requires a DRY run; setting it on a LIVE run fails validation.
    user_id:
        Unique identifier for the caller. REQUIRED — see the note below on why
        it no longer defaults.
    storage_scope:
        Opaque prefix under which every byte this run writes must land. REQUIRED,
        validated at ``JobMetadata`` construction. See
        :mod:`pipelex.system.storage_scope`.
    read_scope:
        Opaque prefix every storage key this run reads must lie under, which also
        forbids the run any read from the local disk. REQUIRED, and ``None`` is
        the explicit statement that the run is unscoped: a local run, or a server
        with a single tenant. A set read scope must contain ``storage_scope``, so
        a host that passes one also passes its own storage scope rather than the
        local sentinel. See :mod:`pipelex.system.storage_scope` and
        :mod:`pipelex.tools.uri.uri_read_scope`.
    extras:
        Opaque, host-supplied mapping of labels about this run — the hosted
        platform sends its organization, a single-user deployment sends nothing.
        Never read by name here; telemetry forwards it whole as the groups of
        each capture. Validated
        at the TOP of this function, above the pipeline registration and above
        the ``pipeline_execute`` event, so a malformed mapping registers nothing and
        emits nothing. Optional, and omitting it leaves the telemetry group facet empty.
        See :mod:`pipelex.system.run_extras`.
    method_id:
        The host's own id of the stored method this run belongs to, such as the
        hosted platform's bare catalog id, or ``None``. Opaque: telemetry sends it
        on every span of the run, and it is the method's identity behind each
        pipe's ``pipe_id`` (:mod:`pipelex.system.telemetry.pipe_identity`).
        Validated at the top of this function, with the extras.
    method_address:
        The full address of the published method package the run addressed, when
        the host ran a method by its address, or ``None``. Never sent: it is the
        method's identity behind each ``pipe_id`` when the run has no ``method_id``.
    capture_pipe_codes:
        Whether this run's telemetry may carry its pipe codes and output class
        names, as the host states it for this run; ``None`` falls back to the
        deployment's ``custom_posthog.tracing.capture.pipe_codes``.
    max_declared_item_count:
        The run's own maximum of items its method may declare for one slot (``Concept[N]`` or a step's
        ``nb_output``), as the host states it for this run, such as a hosted plane from the caller's plan. It only
        raises the deployment's ``[interpreter.method_limits] max_declared_item_count``: the larger of the two is in
        force, and ``None`` keeps the deployment's. The library load refuses a method declaring more, and the run
        carries it on its ``RunMetadata``, so every pipe run, in this process or a worker's, bounds its dry-run mock
        builders by it. It may not pass the deployment's ``max_declared_item_count_ceiling``: one past it is refused
        with ``RunParameterError``, as the host's bug. See :mod:`pipelex.core.pipes.declared_item_count`.
    max_loop_turns:
        The most turns the run may take round one loop of its method, as the host states it for this run, such as a
        hosted plane from the caller's plan; ``None`` keeps the deployment's ``[interpreter.pipe_run] max_loop_turns``.
        The run's ``PipeRunParams`` carry it to every pipe run, in this process or a worker's, and the turn past it is
        refused with ``PipeLoopTurnLimitError``. One below one is refused with ``RunParameterError``, as the host's bug.
    template_bindings:
        The office templates the host binds, for this run, to the template roles its ``PipeDocGen`` steps name, each
        as ``{role_key, format, sha256}``, or ``None`` for none. Validated at the top of this function; each bound file
        is checked against every step naming its role before any step starts, and the run carries the bindings and the
        verdicts on its ``RunMetadata``. See :mod:`pipelex.system.template_bindings`. They are the host's own input:
        a bound file is read through the method file store, whose local index serves a file by its hash whichever
        library of this process holds it, so a host passing on bindings a caller chose holds each hash to that
        caller's own files first, as the API server does (``require_bound_templates_held``).
    pipeline_run_id:
        Pre-generated pipeline run ID. If provided, this ID is used instead of
        generating a new one. Use this when the run record has already been created
        externally (e.g., by an API Gateway).
    request_id:
        Optional inbound ``X-Request-ID`` from the dispatcher (the value the
        external HTTP caller can use to correlate every log line and every
        problem back to its originating request). Threaded onto
        :attr:`pipelex.system.job_metadata.RunMetadata.request_id` so it
        crosses the Temporal serialization boundary intact.
    inputs_base_dir:
        Directory that bare *relative local* file paths in ``inputs`` resolve against (Smart
        Inputs D3) — the inputs file's parent when a CLI file-loaded the inputs. ``None`` for
        API/SDK callers (they pass absolute urls / storage uris). Only the shaper's file-ish /
        CSV arms consult it.
    library_dirs_are_callers:
        Whether ``library_dirs`` are the caller's own, as on a local CLI run, so a refusal while
        loading them is the caller's invalid bundle. ``False`` (a host's own directories) loads them
        untranslated. The ``mthds_contents`` are always the caller's: a refusal while loading them is
        always the ``ValidateBundleError`` verdict. See :func:`acquire_library`.
    methods_dirs:
        Directories laid out like ``.mthds/methods/`` holding the method packages the caller ships with
        ``mthds_contents``, for this run alone. An address-based reference is looked up there before the
        installed stores and fetch-on-miss, and a package found there is never installed. See
        :func:`acquire_library`.
    submitted_files:
        The files submitted with ``mthds_contents`` that their steps read, such as a ``PipeDocGen``
        step's ``template_file``, keyed by canonical bundle-relative path. The run library holds them as the
        files of the tree the contents sit at the root of, and the job's crate names that tree by its digest,
        carrying none of their bytes: the step that uses one reads it through the method file store. See
        :func:`acquire_library`.
    tree_listing:
        The run's listing of the method trees it reads, made by a caller that listed them before the run, such as a CLI
        that resolved the folder or the bundle file it runs, or a server that checked the requirements of the method it
        holds. The run loads each tree from it rather than listing it again, so the tree whose digest the run records,
        ``RunMetadata.method_tree_digest``, is the tree it loaded. ``None`` lists the trees for this run. See
        :func:`acquire_library`.

    Returns:
    -------
    tuple[PipeJob, str, str]
        A tuple containing the pipe job ready for execution, the pipeline run ID,
        and the library ID.

    Raises:
    -------
    ValidateBundleError
        The bundle was refused while it loaded, before any pipe ran: the same verdict, with the same
        located ``validation_errors``, that validating the bundle gives.

    """
    # NO `user_id or DEFAULT_USER_ID` HERE, DELIBERATELY.
    #
    # `OTelConstants.DEFAULT_USER_ID` is the string "anonymous", and it is a
    # TRACING placeholder — a label for a span with no known caller. It leaked
    # into the identity path and became a storage key prefix, so every run
    # without an authenticated caller wrote into one shared `anonymous/`
    # namespace where each tenant could read the others' outputs. The failure
    # was silent by construction: the fallback made a missing identity look
    # like a present one.
    #
    # Both fields are now required parameters, so the same mistake is a
    # TypeError at the call site instead of a shared bucket prefix in
    # production. The constant survives for telemetry only.
    if not mthds_contents and not pipe_code:
        msg = "Either pipe_code or mthds_contents must be provided to the pipeline API."
        # The request carries no method, so it has no pipe to select.
        raise PipeExecutionError(message=msg).with_error_code(CoreCode.REQUEST_PIPE_UNSPECIFIED).with_params(candidates=[])

    # Every parameter the host states for the run is validated HERE, before this function causes anything observable:
    # no pipeline registered, no library opened, no tracer, no event (`validate_run_parameters`).
    validated = validate_run_parameters(
        extras=extras,
        method_id=method_id,
        max_declared_item_count=max_declared_item_count,
        max_loop_turns=max_loop_turns,
        template_bindings=template_bindings,
        output_multiplicity=output_multiplicity,
        storage_scope=storage_scope,
        read_scope=read_scope,
    )
    extras = validated.extras
    # The caller the setup works for, current while it loads the method and shapes the inputs, as each pipe run makes it
    # current from the run's metadata.
    caller_identity = CallerIdentity.make_from_host(user_id=user_id, extras=extras)
    method_id = validated.method_id
    max_declared_item_count = validated.max_declared_item_count
    max_loop_turns = validated.max_loop_turns
    template_bindings = validated.template_bindings
    storage_scope = validated.storage_scope
    read_scope = validated.read_scope

    # TODO: rethink this, it's not forcing
    if pipe_run_mode is None:
        if run_mode_from_env := get_optional_env(key=FORCE_DRY_RUN_MODE_ENV_KEY):
            pipe_run_mode = PipeRunMode(run_mode_from_env)
        else:
            pipe_run_mode = PipeRunMode.LIVE

    # The mode the run takes, resolved ONCE, here, above everything this function opens. A keyless
    # boot forces a requested LIVE run DRY (eng review D4), and the tracer, the trace context, the
    # OTel context and the pipe job must all state the mode the pipes run in. The coercion used to
    # happen only in the run-params factory, below the tracer, so a forced-dry run stamped every
    # trace event live, and the graph built from those events said live too. The requested mode is
    # validated against `is_mock_usage` first, so the coercion cannot legalise a LIVE request
    # carrying the dry sub-flag; the factory below sees DRY and coerces nothing again.
    pipe_run_mode = resolve_effective_run_mode(requested=pipe_run_mode, is_mock_usage=is_mock_usage)

    # The run registers under its caller's id and its run id: a caller-chosen run id names a run only among that caller's
    # runs, so it refuses only a run this caller already has in flight under it.
    pipeline = get_pipeline_manager().add_new_pipeline(pipe_code=pipe_code, user_id=user_id, pipeline_run_id=pipeline_run_id)
    pipeline_run_id = pipeline.pipeline_run_id

    # A local run's scope IS its run id, and this is the only place it can be
    # decided: the runner's constructor default cannot name a run that does not
    # exist yet, and the id is minted on the line above.
    #
    # `LOCAL_STORAGE_SCOPE` is therefore a SENTINEL, not a prefix — it means "no
    # host supplied a scope", and it never reaches a storage key. A tenancy
    # segment would be ceremony on a laptop: there is exactly one tenant, so the
    # only thing the key has to separate is one run from the next.
    #
    # Without this, every local run wrote under the same scope, so anything
    # stored under a fixed name — `results/main_stuff.json`, `results/working_memory.json`
    # — was overwritten by the following run, with nothing failing to say so.
    #
    # Keyed on the sentinel EXACTLY, never a prefix test: a host that serves more
    # than one tenant passes its own scope and is untouched here.
    if storage_scope == LOCAL_STORAGE_SCOPE:
        # The rebound value is caller data too: `pipeline_run_id` is a parameter
        # of this function, so a caller passing the sentinel alongside its own id
        # chooses the storage scope through the back door. The gate above saw
        # only the sentinel, so this is the first look at what the scope has
        # actually become — and it still sits above the library, the tracer and
        # the run's first event.
        storage_scope = validate_storage_scope(value=pipeline_run_id)

    # What this execution holds in the process, its library, its graph tracer and its usage-event registration, is keyed
    # by a key minted here, and its trace events are written under it as their writer. The run id cannot key them: a
    # caller may choose it, and submit it again once the run has ended, so it names no single execution. Keyed by it, a
    # second execution under one id would read back the first one's trace events, and anything the first left at work
    # would find the second's library and tracer under the id. The run id still names the run everywhere it is reported.
    execution_key = PipelineFactory.make_execution_key()
    if not library_id:
        library_id = execution_key

    # Capture the caller's outer current-library before acquire_library overwrites it with the new id,
    # so a post-acquire failure can restore it instead of clobbering it (mirrors validate_bundle and
    # acquire_library's own load-failure teardown).
    prev_library_id = get_current_library_id_or_none()

    library_manager = get_library_manager()
    library_acquired = False
    trace_context: TraceContext | None = None
    event_log: EventLogProtocol | None = None
    success = False
    try:
        # Seam 1: open the library and load dirs + blueprints, in a worker thread, off the event loop. Owns its own
        # load-failure teardown, and leaves the library current in this context. The load holds every count the method
        # declares to the run's maximum, the worker thread reading it from its copy of this context.
        with scoped_caller_identity(caller_identity=caller_identity), scoped_max_declared_item_count(maximum=max_declared_item_count):
            library_id, qualified_main_pipe = await acquire_library_async(
                library_id=library_id,
                library_dirs=library_dirs,
                mthds_contents=mthds_contents,
                bundle_uris=bundle_uris,
                library_dirs_are_callers=library_dirs_are_callers,
                methods_dirs=methods_dirs,
                submitted_files=submitted_files,
                tree_listing=tree_listing,
            )
        library_acquired = True

        # Resolve the pipe to execute against the now-open library. A caller-supplied `pipe_code` is
        # entry-shaped — it comes from a CLI argument or an API request field, not from inside a
        # method — so a bare code still resolves across domains. `qualified_main_pipe` is already
        # domain-qualified and goes through the strict lookup.
        # Captured now because `pipe_code` is rebound to the resolved pipe's own code below, and
        # only the raw form carries a dependency alias prefix (`alias->…`).
        raw_entry_ref: str | None = pipe_code
        pipe: PipeAbstract
        if mthds_contents:
            if pipe_code:
                pipe = await _resolve_entry_pipe(pipe_code=pipe_code, caller_identity=caller_identity)
            elif qualified_main_pipe:
                # main_pipe is validated as snake_case (no dots), so acquire_library returns it already
                # domain-qualified. See PipelexBundleBlueprint.validate_main_pipe_syntax.
                pipe = get_required_pipe(pipe_code=qualified_main_pipe)
            else:
                msg = "No pipe_code provided and no main_pipe found in any of the MTHDS contents."
                # With no entry pipe to start from, the request may select any pipe of the method it sent.
                candidates = sorted(get_selectable_own_pipe_refs())
                raise PipeExecutionError(message=msg).with_error_code(CoreCode.REQUEST_PIPE_UNSPECIFIED).with_params(candidates=candidates)
        elif pipe_code:
            pipe = await _resolve_entry_pipe(pipe_code=pipe_code, caller_identity=caller_identity)
        else:
            msg = "Either provide pipe_code or mthds_contents to the pipeline API."
            raise PipeExecutionError(message=msg)

        # The entry pipe's own scope, preferred when input shaping resolves a bare concept code.
        # When the caller invoked a dependency pipe (`alias->…`), the scope carries the package
        # alias too, so the dependency's own concepts — keyed under the alias — stay reachable.
        search_scope: str = pipe.domain_code
        if raw_entry_ref and QualifiedRef.has_cross_package_prefix(raw_entry_ref):
            entry_alias, _ = QualifiedRef.split_cross_package_ref(raw_entry_ref)
            search_scope = f"{entry_alias}->{pipe.domain_code}"

        pipe_code = pipe.code

        # Initialize the tracing context if graph OR cost reporting is requested (after pipe is loaded so we
        # have domain info). The two concerns share one event-log transport and one in-memory tracer; the
        # booleans on TraceContext (emit_graph_events / emit_usage_events) say which event stream to emit.
        is_generate_graph = execution_config.is_generate_graph
        is_generate_usage = execution_config.is_generate_usage
        # The I/O artifacts are the graphspec's companions, and what the ReactFlow page shows its values from: a run that
        # writes neither builds none.
        describe_pipe_io = is_generate_graph and (
            execution_config.graph.graphs_inclusion.graphspec_json or execution_config.graph.graphs_inclusion.reactflow_html
        )
        if describe_pipe_io:
            await _ensure_pipe_io_may_be_described(caller_identity=caller_identity)
        if is_generate_graph or is_generate_usage:
            # Create the event log when tracing is enabled — it is the shared transport for both graph
            # (node/edge) events and usage (cost) events.
            config = get_config()
            tracing_config = config.runtime.tracing
            # A scoped override (see hub.scoped_event_log) is the run's transport and implies
            # tracing-enabled (D1); otherwise build the configured backend when tracing is on.
            event_log = get_event_log_override()
            store_writer_id: str | None = None
            if event_log is None and tracing_config.is_enabled:
                # The configured store keeps the events of every execution of a run id under that id; this execution
                # writes as a writer of its own, its execution key, so its events never share a store key with
                # another's, and its assembly reads back its own (`PipeRun`).
                store_writer_id = execution_key
                event_log = make_event_log(tracing_config, writer_id=store_writer_id)

            graph_tracer_manager = GraphTracerManager.get_or_create_instance()
            # The emit flags (D4) are threaded into open_tracer so the returned TraceContext is born with
            # the correct values — no post-hoc model_copy. Propagated to child contexts via copy_for_child.
            trace_context = graph_tracer_manager.open_tracer(
                graph_id=pipeline_run_id,
                data_inclusion=execution_config.graph.data_inclusion,
                pipeline_ref_domain=pipe.domain_code,
                pipeline_ref_main_pipe=pipe_code,
                # D5: in costs-only mode (--no-graph --costs) pass event_log=None so the tracer accumulates
                # the in-memory graph and keeps minting node ids, but emits NO graph events. Usage events
                # are wired separately via set_event_log below.
                event_log=event_log if is_generate_graph else None,
                workflow_id="direct",
                pipeline_run_id=pipeline_run_id,
                tracer_key=execution_key,
                store_writer_id=store_writer_id,
                emit_graph_events=is_generate_graph,
                emit_usage_events=is_generate_usage,
                describe_pipe_io=describe_pipe_io,
                run_mode=pipe_run_mode,
            )

        # Register the event log on the report delegate for usage event emission — only when cost reporting
        # is on. In graph-only mode (--graph --no-costs) the tracer owns the event_log for graph events, but
        # no usage-event context is registered, so usage events are suppressed (the runner fallback also
        # gates on emit_usage_events).
        if is_generate_usage and event_log is not None:
            get_report_delegate().set_event_log(
                context_key=execution_key,
                event_log=event_log,
                pipeline_run_id=pipeline_run_id,
            )

        # Initialize OtelContext if telemetry is enabled (not dry mode and tracer available). The run's trace is
        # decided once, here: its own trace derived from the run id, or, when the operator turned join_host_trace
        # on and the host has a current span, the host's trace under that span with the host's sampling decision.
        # The job metadata carries it from here to every pipe, across a process boundary too.
        otel_context: OtelContext | None = None
        if pipe_run_mode.is_live and get_otel_tracer() is not None:
            host_span = host_span_to_join() if get_telemetry_manager().join_host_trace else None
            otel_context = OtelFactory.make_run_otel_context(
                pipeline_run_id=pipeline_run_id,
                pipe_code=pipe_code,
                host_span=host_span,
            )

        # Seam 2: build the pipe job (pure — no registration, telemetry, graph open, or library mutation).
        # The mock inputs a run asks for are built under the run's maximum too, and within the dry run's budget of mock
        # items, which the job carries to the run: its pipes spend the same budget, not a fresh one. The run's ids are
        # bound here as `PipeRun.run` binds them later, so that a file read to check the inputs is this run's own fetch.
        with (
            log.context(request_id=request_id, pipeline_run_id=pipeline_run_id),
            scoped_caller_identity(caller_identity=caller_identity),
            scoped_max_declared_item_count(maximum=max_declared_item_count),
            scoped_dry_run_mock_budget() as run_mock_tally,
        ):
            pipe_job = await prepare_pipe_job(
                pipe=pipe,
                library_id=library_id,
                execution_config=execution_config,
                pipe_run_mode=pipe_run_mode,
                is_mock_usage=is_mock_usage,
                pipeline_run_id=pipeline_run_id,
                user_id=user_id,
                storage_scope=storage_scope,
                read_scope=read_scope,
                extras=extras,
                method_id=method_id,
                method_address=method_address,
                capture_pipe_codes=capture_pipe_codes,
                max_declared_item_count=max_declared_item_count,
                max_loop_turns=max_loop_turns,
                template_bindings=template_bindings,
                inputs=inputs,
                search_scope=search_scope,
                trace_context=trace_context,
                otel_context=otel_context,
                output_name=output_name,
                output_multiplicity=output_multiplicity,
                dynamic_output_concept_ref=dynamic_output_concept_ref,
                request_id=request_id,
                inputs_base_dir=inputs_base_dir,
            )
        pipe_job.carry_dry_run_mock_tally(tally=run_mock_tally)

        properties = {
            EventProperty.PIPELINE_RUN_ID: pipeline_run_id,
            EventProperty.PIPE_TYPE: pipe.pipe_type,
        }
        get_telemetry_manager().track_event(
            event_name=EventName.PIPELINE_EXECUTE,
            properties=properties,
            run_metadata=pipe_job.job_metadata.run_metadata,
        )

        success = True
        return pipe_job, pipeline_run_id, library_id
    finally:
        if not success:
            # Error-path-only cleanup for failures after the run was registered: tear down the graph
            # tracer and event-log state, free the pipeline-manager entry, and restore + tear down the
            # library, then let the exception propagate. Uses try/finally (not except) so a
            # BaseException — e.g. asyncio.CancelledError — is covered too. acquire_library owns
            # library teardown for its own load-time failures (the `library_acquired` guard); this
            # block owns the post-acquire window.
            try:
                # close_tracer runs before remove_pipeline, so the run id is freed only once nothing of this
                # execution is left open; the tracer is keyed by the execution key, never by the run id.
                # It can also raise — GraphTracer.teardown closes the event log, and a file-backed
                # transport's close() flushes to disk. The known OSError is suppressed below so it cannot
                # mask the original setup failure (callers type-match: runner.py wraps PipelexError into
                # PipelineExecutionError, the API maps error types to status codes — mirrors PipeRun.run).
                # The registry free and library restore still live in the inner finally as a guarantee
                # against any other teardown raise. Safe even then: close_tracer pops the tracer BEFORE
                # teardown, so no stale tracer remains under the key when the id is freed.
                if trace_context is not None:
                    tracer_manager = GraphTracerManager.get_instance()
                    if tracer_manager is not None:
                        try:
                            tracer_manager.close_tracer(execution_key)
                        except OSError as close_error:
                            # A secondary failure rides as fields with no traceback: Python chains the setup error onto
                            # it, so its traceback would print the setup error's text, which the setup error's own
                            # catcher reports, and which can quote a run's inputs.
                            log.error(
                                "The graph tracer could not be closed after the run setup failed",
                                fields=error_fields(exc=close_error),
                            )
            finally:
                if event_log is not None:
                    get_report_delegate().clear_event_log(context_key=execution_key)
                # Free the per-run registry entry so the same pipeline_run_id can be resubmitted after
                # this failure. Placed before the library block so a teardown raise cannot strand the
                # entry (remove_pipeline itself is a pop-with-default and cannot raise).
                get_pipeline_manager().remove_pipeline(user_id=user_id, pipeline_run_id=pipeline_run_id)
                if library_acquired:
                    # Restore the caller's outer current-library FIRST so the guarantee survives a teardown raise,
                    # then tear the library down — mirroring validate_bundle. set_current_library cannot take None,
                    # so route the "no outer was set" case through clear_current_library. The `!= library_id` guard
                    # covers the collision validate_bundle never hits (it always opens a fresh uuid): when the caller
                    # passed a library_id equal to its own outer current-library, "restoring" it would leave the
                    # ContextVar pointing at the library we are about to tear down — so clear instead of dangling.
                    if prev_library_id is not None and prev_library_id != library_id:
                        set_current_library(library_id=prev_library_id)
                    else:
                        clear_current_library()
                    library_manager.teardown(library_id=library_id)


def release_run_setup(*, pipe_job: PipeJob, library_id: str, prev_library_id: str | None) -> None:
    """Release what `pipeline_run_setup` registered for a run that will not run from here: handed over, or refused.

    A host that sets a run up, then hands it to an orchestrator that runs it elsewhere or fails to hand it over,
    releases the run's graph tracer and its event-log state, its registry entry, so the same `pipeline_run_id` can be
    submitted again, and its library, after restoring the caller's current library as `pipeline_run_setup` found it. A
    tracer that cannot close is logged rather than raised, so a failure the host is handling keeps propagating, and the
    rest is released whatever the tracer did.

    Args:
        pipe_job: The job `pipeline_run_setup` built.
        library_id: The library `pipeline_run_setup` returned.
        prev_library_id: The caller's current library before `pipeline_run_setup` ran, None when it had none.
    """
    run_metadata = pipe_job.job_metadata.run_metadata
    trace_context = pipe_job.job_metadata.trace_context
    try:
        if trace_context is not None:
            tracer_manager = GraphTracerManager.get_instance()
            if tracer_manager is not None:
                try:
                    tracer_manager.close_tracer(trace_context.lookup_key)
                except OSError as close_error:
                    # A secondary failure rides as fields with no traceback, for the reason the setup's own teardown gives.
                    log.error("The graph tracer could not be closed when the run setup was released", fields=error_fields(exc=close_error))
    finally:
        if trace_context is not None:
            get_report_delegate().clear_event_log(context_key=trace_context.lookup_key)
        # After the tracer, for the reason the setup's own teardown gives: the entry shields the tracer's key until then.
        get_pipeline_manager().remove_pipeline(user_id=run_metadata.user_id, pipeline_run_id=run_metadata.pipeline_run_id)
        if prev_library_id is not None and prev_library_id != library_id:
            set_current_library(library_id=prev_library_id)
        else:
            clear_current_library()
        get_library_manager().teardown(library_id=library_id)


def make_pipe_run_order(
    *,
    pipeline_run_id: str | None,
    pipe_code: str | None,
    inputs: dict[str, Any] | None,
    output_name: str | None,
    output_multiplicity: VariableMultiplicity | None,
    dynamic_output_concept_ref: str | None,
    pipe_run_mode: PipeRunMode | None,
    user_id: str,
    storage_scope: str,
    read_scope: str | None,
    extras: dict[str, str] | None,
    method_id: str | None,
    method_address: str | None,
    capture_pipe_codes: bool | None,
    max_declared_item_count: int | None,
    template_bindings: list[TemplateBinding] | None,
    request_id: str | None,
    validated_runtime_version: str | None,
    max_loop_turns: int | None = None,
) -> PipeRunOrder:
    """The order a host hands an orchestrator, every parameter it states validated and the run's id minted when it chose none.

    The checks are the ones a run's setup makes before it registers anything (`validate_run_parameters`), so a start
    refuses a malformed request with the error the setup would have raised, while loading nothing. The worker's setup
    makes them again. A run id the caller chose that this process still holds for one of the same caller's runs in
    flight is refused as the setup refuses it; a run in flight elsewhere is the orchestrator's to refuse.

    Raises:
        RunParameterError: The run id, the request id, the extras, a scope, a method id, a maximum declared item count
            or the template bindings are refused, or the scopes do not pair.
        DeclaredItemCountLimitError: `output_multiplicity` asks for more items than the maximum in force.
        PipelineManagerAlreadyExistsError: The caller's run id is still registered here for one of its runs in flight.
    """
    validated = validate_run_parameters(
        extras=extras,
        method_id=method_id,
        max_declared_item_count=max_declared_item_count,
        max_loop_turns=max_loop_turns,
        template_bindings=template_bindings,
        output_multiplicity=output_multiplicity,
        storage_scope=storage_scope,
        read_scope=read_scope,
    )
    run_id = validate_pipeline_run_id(value=pipeline_run_id) if pipeline_run_id is not None else PipelineFactory.make_pipeline_run_id()
    if pipeline_run_id is not None and get_pipeline_manager().get_optional_pipeline(user_id=user_id, pipeline_run_id=run_id) is not None:
        msg = f"Pipeline {run_id} already exists"
        raise PipelineManagerAlreadyExistsError(msg).with_params(pipeline_run_id=run_id)
    return PipeRunOrder(
        pipeline_run_id=run_id,
        pipe_code=pipe_code or None,
        inputs=inputs,
        output_name=output_name,
        output_multiplicity=output_multiplicity,
        dynamic_output_concept_ref=dynamic_output_concept_ref,
        pipe_run_mode=pipe_run_mode,
        user_id=user_id,
        storage_scope=validated.storage_scope,
        read_scope=validated.read_scope,
        extras=validated.extras,
        method_id=validated.method_id,
        method_address=method_address,
        capture_pipe_codes=capture_pipe_codes,
        max_declared_item_count=validated.max_declared_item_count,
        max_loop_turns=validated.max_loop_turns,
        template_bindings=validated.template_bindings,
        request_id=validate_request_id(value=request_id) if request_id is not None else None,
        validated_runtime_version=validated_runtime_version,
    )
