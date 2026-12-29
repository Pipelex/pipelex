"""In-process, in-memory graph-producing dry run against an already-open library.

`dry_run_pipe_in_process` is the in-process twin of `dry_run_pipeline`
(`pipelex.pipeline.dry_run_pipeline`): it dry-runs ONE pipe against a library the caller
already opened, never dispatches (even under a Temporal-enabled hub), and traces the graph
into an in-memory event log. It lives in its own module — not in `dry_run_pipeline` —
because `dry_run_pipeline` imports `PipelexMTHDSProtocol` from `pipelex.pipeline.runner`,
and the protocol's `validate` graph arm calls this function: sharing a module would close
an import cycle through `runner`.
"""

from collections.abc import Generator
from contextlib import contextmanager

from polyfactory.exceptions import FactoryException

from pipelex import log
from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.config import get_config
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.graph.graphspec import GraphSpec
from pipelex.interpreter_hub import get_library_manager, scoped_pipe_router
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.observer.observer_protocol import ObserverNoOp
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.dry_run_read_stand_ins import standing_in_for_reads
from pipelex.pipe_run.exceptions import DryRunGraphNotProducedError
from pipelex.pipe_run.located_failure import find_foreign_fault
from pipelex.pipe_run.pipe_router import PipeRouter
from pipelex.pipe_run.pipe_run import PipeRun
from pipelex.pipeline.execution_seams import prepare_pipe_job
from pipelex.pipeline.pipeline_factory import PipelineFactory
from pipelex.runtime_hub import scoped_content_generator, scoped_event_log
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.configuration.configs import PipelineExecutionConfig
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.storage_scope import DRY_RUN_STORAGE_SCOPE, DRY_RUN_USER_ID
from pipelex.system.trace_context import TraceContext
from pipelex.tools.log.error_fields import error_fields
from pipelex.tracing.in_memory_event_log import InMemoryEventLog


async def best_effort_graph_spec(
    *, pipe_ref: str | None, library_id: str | None, log_context: str, read_scope: str | None = None
) -> GraphSpec | None:
    """Best-effort graph arm of the validate surfaces: dry-run ``pipe_ref`` for its graph, or degrade to None.

    The ONE implementation of the validate graph-arm contract, shared by every backend
    (`PipelexMTHDSProtocol.validate` and the Temporal validate activity) so they answer
    identically for the same bundle: no target or no library means no graph; pipe
    resolution targets the EXPLICIT ``library_id`` (never the ambient current-library
    contextvar — the caller captured the validation library once and the graph must come
    from that same library) and sits INSIDE the catch on purpose (an unknown ``pipe_ref``
    degrades like any other graph-arm domain failure); an expected dry-run domain
    failure — ``PipelexError``, polyfactory ``FactoryException``, or any ``ValueError``
    (covers pydantic ``ValidationError`` and the ValueError-family domain errors such as
    ``ConceptValueError``, all reachable from the mock-input mint and schema resolution) —
    degrades to ``None`` with a warning. Only non-Pipelex programming bugs propagate.

    Args:
        pipe_ref: The namespaced ref of the pipe to dry-run, or ``None`` for no graph.
        library_id: The id of the already-open library to run against, or ``None`` for no graph.
        log_context: Caller tag the degrade warning carries in its ``caller`` field (e.g. ``"act_dry_validate"``).
        read_scope: The read scope the host gave the validation, ``None`` when it gave none.

    Returns:
        The assembled GraphSpec, or ``None`` when skipped or degraded.
    """
    if not pipe_ref or not library_id:
        return None
    pipe: PipeAbstract | None = None
    try:
        # Entry-shaped: `pipe_ref` is either a caller-supplied graph target (a protocol request
        # field) or an already-qualified default, a method tree's entry pipe or a bundle's main_pipe_ref.
        # All are pipes someone pointed at, not in-body references, so a bare code must still resolve.
        pipe_library = get_library_manager().get_library(library_id=library_id).pipe_library
        pipe = pipe_library.get_optional_entry_pipe(pipe_code=pipe_ref)
        if pipe is None:
            # Off the event loop: a ref that names no pipe is compared with every pipe of the library, to offer the nearest ones.
            pipe = await run_method_derivation(pipe_library.get_required_entry_pipe, pipe_code=pipe_ref)
        return await dry_run_pipe_in_process(pipe=pipe, library_id=library_id, read_scope=read_scope)
    except (PipelexError, FactoryException, ValueError) as graph_error:
        # A foreign exception a pipe raised reaches here located as a PipelexError by the router:
        # it is a programming bug, not a dry-run domain failure, so it propagates.
        foreign_fault = find_foreign_fault(error=graph_error)
        if foreign_fault is not None and not isinstance(foreign_fault, (FactoryException, ValueError)):
            raise
        log.warning(
            "The graph dry run produced no graph",
            fields={"caller": log_context, **_graph_target_fields(pipe=pipe, target=pipe_ref), **error_fields(exc=graph_error)},
        )
        return None


def _graph_target_fields(*, pipe: PipeAbstract | None, target: str) -> dict[str, str]:
    """The fields naming the pipe a graph dry run was for, as the pipe-run lines name it.

    A resolved pipe is named by its bare code under `pipe_code`, the value `Pipe run starts` carries, and by its qualified
    reference under `pipe_ref`. A target that resolved to no pipe is carried as it was named: under `pipe_ref` when a
    domain qualifies it, under `pipe_code` when it is a bare code.
    """
    if pipe is not None:
        return {"pipe_code": pipe.code, "pipe_ref": pipe.pipe_ref}
    if "." in target:
        return {"pipe_ref": target}
    return {"pipe_code": target}


def graph_dry_run_execution_config() -> PipelineExecutionConfig:
    """The execution config of a dry run that traces its graph: mock inputs, and the graph generated."""
    return get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=True,
        mock_inputs=True,
    )


@contextmanager
def tracing_graph_in_memory(
    *, pipe: PipeAbstract, pipeline_run_id: str, execution_config: PipelineExecutionConfig
) -> Generator[TraceContext, None, None]:
    """Open a graph tracer for a dry run of ``pipe`` that traces into an in-memory event log, and close it on the way out.

    The tracer is opened at ``graph_id=pipeline_run_id`` and the scope installs its in-memory event log, so emit and
    assemble share one transport: the run's ``PipeRun.run`` closes the tracer by ``pipeline_run_id`` and assembles the
    ``GraphSpec`` onto its output, and this scope closes it again on the way out, a no-op after a completed run, as a
    safety net for a failure before the run owns it (``prepare_pipe_job`` raising): an entry in the process-wide
    ``GraphTracerManager`` must never outlive the dry run. Usage events are not emitted: a dry run is not billed.

    Args:
        pipe: The pipe the dry run starts at, which the graph is drawn from.
        pipeline_run_id: The run id of the dry run, which keys its tracer.
        execution_config: The dry run's execution config (:func:`graph_dry_run_execution_config`).

    Yields:
        The trace context to put on the dry run's job.
    """
    event_log = InMemoryEventLog()
    graph_tracer_manager = GraphTracerManager.get_or_create_instance()
    trace_context = graph_tracer_manager.open_tracer(
        graph_id=pipeline_run_id,
        data_inclusion=execution_config.graph.data_inclusion,
        pipeline_ref_domain=pipe.domain_code,
        pipeline_ref_main_pipe=pipe.code,
        event_log=event_log,
        workflow_id="direct",
        pipeline_run_id=pipeline_run_id,
        emit_graph_events=True,
        emit_usage_events=False,
        # Validate builds the I/O artifacts once, for its report; this dry run keeps only the graph.
        describe_pipe_io=False,
        run_mode=PipeRunMode.DRY,
    )
    try:
        with scoped_event_log(event_log):
            yield trace_context
    finally:
        graph_tracer_manager.close_tracer(pipeline_run_id)


async def dry_run_pipe_in_process(
    pipe: PipeAbstract, *, library_id: str, caller_identity: CallerIdentity | None = None, read_scope: str | None = None
) -> GraphSpec:
    """Dry-run ``pipe`` against an already-open library fully in-process, tracing the graph in memory.

    The in-process twin of :func:`pipelex.pipeline.dry_run_pipeline.dry_run_pipeline` for hosts
    where the hub is Temporal-enabled but the run must NOT dispatch anything — e.g. the body of
    the dry-run/validation Temporal activity, or the protocol `validate` graph arm. Three
    contextvar scopes pin the whole run (root pipe + nested controller sub-pipes + inference
    leaves) to in-process execution:

    - ``scoped_event_log(InMemoryEventLog())`` — emit and assemble share one in-memory transport
      (no NDJSON file, no DynamoDB round-trip); the ``GraphSpec`` rides back on ``PipeOutput``.
    - ``scoped_pipe_router(local PipeRouter)`` — nested controller sub-pipes resolve the local
      router instead of the hub's ``TemporalPipeRouter`` (mirrors ``BundleValidator``).
    - ``scoped_content_generator(inline ContentGenerator)`` — inference leaves resolve an inline
      generator instead of the hub's ``ContentGeneratorInWorkflow``, so nothing dispatches; the
      DRY mock lives at the cogt leaf (Part B), which also skips all storage IO.

    The tracer is opened at ``graph_id=pipeline_run_id`` and closed by ``pipeline_run_id`` (in
    ``PipeRun.run``'s ``finally``) — emit and assemble keys are aligned by construction (D-C7).
    Usage/cost events are not emitted (``emit_usage_events=False``): this is a validation-side
    dry-run, not a billed run.

    The caller owns the library lifecycle: ``library_id`` must be open and current, and is left
    untouched (mirrors ``BundleValidator.validate_pipes``).

    Args:
        pipe: The pipe to dry-run (resolved against the open library).
        library_id: The id of the already-open library to run against.
        caller_identity: Who the dry run is done for, when a host knows it. ``None`` inherits
            the caller already in scope — the validate surfaces open one around their whole
            pass — and with none the job states ``DRY_RUN_USER_ID``.
        read_scope: The read scope the host gave the validation, ``None`` when it gave none, which the job carries.

    Returns:
        The assembled GraphSpec.

    Raises:
        DryRunGraphNotProducedError: If the dry-run completes without producing a graph spec.
    """
    execution_config = graph_dry_run_execution_config()
    pipeline_run_id = f"dry_run_graph_{PipelineFactory.make_pipeline_run_id()}"

    # Local, direct execution primitives — NOT get_pipe_run() (a Temporal hub would spawn a
    # workflow). Keep the router instance: the scope installs it for nested sub-pipes.
    # Constructed BEFORE the tracer opens so nothing can raise between open_tracer and the
    # try/finally that guarantees its close — an entry in the process-wide GraphTracerManager
    # must never outlive this call.
    pipe_router = PipeRouter(observer=ObserverNoOp())
    pipe_run = PipeRun(pipe_router=pipe_router, reports_usage_stats=False, reports_errors=False)
    content_generator = ContentGenerator.make_inline()

    with (
        scoped_caller_identity(caller_identity=caller_identity) as effective_caller_identity,
        tracing_graph_in_memory(pipe=pipe, pipeline_run_id=pipeline_run_id, execution_config=execution_config) as trace_context,
        scoped_pipe_router(pipe_router),
        scoped_content_generator(content_generator),
        standing_in_for_reads(),
    ):
        pipe_job = await prepare_pipe_job(
            pipe=pipe,
            library_id=library_id,
            execution_config=execution_config,
            pipe_run_mode=PipeRunMode.DRY,
            pipeline_run_id=pipeline_run_id,
            # The caller the dry run is done for, so its pipe runs are attributed to
            # them; `DRY_RUN_USER_ID` says there is none.
            user_id=effective_caller_identity.user_id if effective_caller_identity is not None else DRY_RUN_USER_ID,
            extras=effective_caller_identity.extras if effective_caller_identity is not None else None,
            # A dry run provably stores nothing, but `storage_scope` is
            # required — so it says so, loudly and greppably, instead of
            # inheriting a default. A silent default on this field is
            # exactly how the shared `anonymous/` namespace grew: a
            # placeholder never meant to reach storage became the key
            # prefix for every run. If `dry-run-no-storage` ever appears as
            # an S3 prefix, a dry run stored something and that is the bug.
            storage_scope=DRY_RUN_STORAGE_SCOPE,
            read_scope=read_scope,
            trace_context=trace_context,
        )
        # PipeRun.run's finally closes the tracer by pipeline_run_id and assembles the
        # GraphSpec from the scoped in-memory log onto pipe_output.
        pipe_output = await pipe_run.run(pipe_job)

    if not pipe_output.graph_spec:
        msg = f"In-process dry-run of pipe '{pipe.pipe_ref}' did not produce a graph spec"
        raise DryRunGraphNotProducedError(msg)

    return pipe_output.graph_spec
