"""Pipeline-level dry run with graph generation.

Provides a single entrypoint to dry-run an entire pipeline from MTHDS content,
producing a GraphSpec. Used by the CLI graph commands.

It lives at the pipeline altitude — it instantiates the protocol runner
(`PipelexMTHDSProtocol`) and runs a whole bundle — unlike its in-process twin
`dry_run_pipe_in_process` (`pipelex.pipe_run.dry_run_in_process`), which dry-runs ONE pipe
against an already-open library without dispatching. The twin's callers (the protocol
`validate` graph arm among them) cannot share a module with the runner import without a
cycle, which is why the two entrypoints are separate modules at separate altitudes.
"""

from typing import NamedTuple

from mthds.protocol.problem.registry import CoreCode

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.config import get_config
from pipelex.core.pipes.pipe_io_artifacts import PipeIOArtifacts
from pipelex.graph.graphspec import GraphSpec
from pipelex.graph.method_source import MethodSource
from pipelex.interpreter_hub import scoped_pipe_router
from pipelex.libraries.pipe.pipe_suggestions import declared_pipe_refs
from pipelex.mthds_parsing.exceptions import MthdsParserError
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.observer.observer_protocol import ObserverNoOp
from pipelex.pipe_run.dry_run_read_stand_ins import standing_in_for_reads
from pipelex.pipe_run.exceptions import DryRunGraphNotProducedError
from pipelex.pipe_run.pipe_router import PipeRouter
from pipelex.pipe_run.pipe_run import PipeRun
from pipelex.pipeline.blueprint_selection import select_primary_blueprint
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import scoped_content_generator, scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.storage_scope import DRY_RUN_STORAGE_SCOPE
from pipelex.tracing.in_memory_event_log import InMemoryEventLog


class DryRunPipelineResult(NamedTuple):
    """What a dry run of a whole method leaves: its graph, the pipe it drew and the files it was drawn from."""

    graph_spec: GraphSpec
    pipe_ref: str
    """The domain-qualified ref of the pipe the graph draws."""
    method_sources: list[MethodSource] | None
    """The method's `.mthds` files the graph was built from, for a page drawn from it (`PipeOutput.method_sources`)."""
    pipe_io_artifacts: PipeIOArtifacts | None
    """What describes the graph's data, for a page that shows its values (`PipeOutput.pipe_io_artifacts`)."""


async def dry_run_pipeline(
    mthds_contents: list[str] | None = None,
    *,
    bundle_uris: list[str] | None = None,
    library_dirs: list[str] | None = None,
    pipe_code: str | None = None,
) -> DryRunPipelineResult:
    """Dry-run a full pipeline from MTHDS content, producing a GraphSpec.

    Parses the content, identifies the requested or main pipe, and executes the
    pipeline in dry-run mode with graph tracing enabled and mock inputs. It runs in this process
    and stores nothing. A step reading the text at an address that a value of the method names gets
    the mock a declared input gets (`pipelex.system.read_stand_ins`), as in a validation's sweep.

    All contents are parsed into blueprints and loaded together; the main_pipe
    is found from the first blueprint that declares one.

    Args:
        mthds_contents: List of MTHDS bundle contents as strings.
        bundle_uris: Optional list of URIs for the bundles (used by runner for dedup).
        library_dirs: Optional library directories for pipe resolution.
        pipe_code: Optional explicit pipe target. When omitted, the first selected
            `main_pipe` remains the default. Bare and qualified refs are accepted
            according to the loaded pipe library's normal resolution rules.

    Returns:
        The graph spec, the domain-qualified ref of the pipe it draws, the method's files it was drawn from, and the
        artifacts describing its data.

    Raises:
        MthdsParserError: If content parsing fails or main_pipe is missing.
        DryRunGraphNotProducedError: If pipeline execution does not produce a graph spec.
        PipelineExecutionError: If dry-run execution fails.
    """
    if not mthds_contents:
        # Every caller passes the contents it validated, so none is a bug of ours.
        msg = "mthds_contents must be provided"
        raise PipelexUnexpectedError(msg)

    # Pre-parse contents to extract the default main pipe's domain-qualified ref via the one
    # shared selection rule. Note: pipeline_run_setup will re-parse these contents. The
    # double-parse is accepted because the runner interface requires the pipe ref upfront
    # and does not expose the internally-resolved pipe ref in its response.
    blueprints = [MthdsParser.make_pipelex_bundle_blueprint(mthds_content=content) for content in mthds_contents]
    if pipe_code is not None and not pipe_code.strip():
        msg = "pipe_code must not be blank when provided"
        raise MthdsParserError(msg).with_error_code(CoreCode.REQUEST_INVALID)
    pipe_ref = pipe_code if pipe_code is not None else select_primary_blueprint(blueprints).main_pipe_ref

    if not pipe_ref:
        msg = "Bundle does not declare a main_pipe, cannot generate graph"
        # With no entry pipe to start from, the request may select any pipe the bundles declare.
        candidates = declared_pipe_refs(blueprints=blueprints)
        raise MthdsParserError(msg).with_error_code(CoreCode.REQUEST_PIPE_UNSPECIFIED).with_params(candidates=candidates)

    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=True,
        mock_inputs=True,
    )

    # A caller may draw a page from the graph whatever the configured outputs are, so the run builds what the page
    # shows the graph's values from.
    graphs_inclusion = execution_config.graph.graphs_inclusion.model_copy(update={"reactflow_html": True})
    execution_config = execution_config.model_copy(update={"graph": execution_config.graph.model_copy(update={"graphs_inclusion": graphs_inclusion})})

    # Local, direct execution primitives, as `dry_run_pipe_in_process` builds them, so the dry run works in this process,
    # on the stand-ins opened below.
    pipe_router = PipeRouter(observer=ObserverNoOp())
    runner = PipelexMTHDSProtocol(
        bundle_uris=bundle_uris,
        pipe_run_mode=PipeRunMode.DRY,
        execution_config=execution_config,
        library_dirs=library_dirs or [],
        storage_scope=DRY_RUN_STORAGE_SCOPE,
        pipe_run=PipeRun(pipe_router=pipe_router),
    )
    # This function's whole purpose is the graph, so it owns the graph transport: the scoped
    # in-memory event log is the run's emit AND assemble channel (see hub.scoped_event_log, D1),
    # making graph generation independent of the host's tracing_config — a host with tracing
    # disabled (e.g. pipelex-api's /validate in direct mode) still gets its graph, and a host
    # with a configured backend doesn't get trace files written as a side effect of validation.
    with (
        scoped_event_log(InMemoryEventLog()),
        scoped_pipe_router(pipe_router),
        scoped_content_generator(ContentGenerator.make_inline()),
        standing_in_for_reads(),
    ):
        response = await runner.execute(
            pipe_code=pipe_ref,
            mthds_contents=mthds_contents,
        )
    pipe_output = response.pipe_output

    if not pipe_output.graph_spec:
        msg = "Pipeline execution did not produce a graph spec"
        raise DryRunGraphNotProducedError(msg)

    resolved_pipe_ref = pipe_ref
    pipeline_ref = pipe_output.graph_spec.pipeline_ref
    if pipeline_ref.domain and pipeline_ref.main_pipe:
        resolved_pipe_ref = f"{pipeline_ref.domain}.{pipeline_ref.main_pipe}"

    return DryRunPipelineResult(
        graph_spec=pipe_output.graph_spec,
        pipe_ref=resolved_pipe_ref,
        method_sources=pipe_output.method_sources,
        pipe_io_artifacts=pipe_output.pipe_io_artifacts,
    )
