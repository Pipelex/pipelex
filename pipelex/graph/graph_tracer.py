"""GraphTracer implementation that builds GraphSpec during pipeline execution."""

from datetime import UTC, datetime
from typing import Any

from typing_extensions import override

from pipelex import log
from pipelex.errors.problem import PipelexProblem
from pipelex.graph.condition_output_merge import ConditionOutputMerge, apply_condition_output_merges
from pipelex.graph.graph_tracer_protocol import GraphTracerProtocol, invocation_path_of_start
from pipelex.graph.graphspec import (
    EdgeKind,
    EdgeSpec,
    GraphSpec,
    IOData,
    IOSpec,
    NodeIOSpec,
    NodeKind,
    NodeSpec,
    NodeStatus,
    PipelineRef,
    TimingSpec,
    index_reader_node_ids,
    is_list_with_gaps,
    lift_io_data,
    make_graphspec_meta,
    output_digest_is_optional,
)
from pipelex.graph.selected_outcome import derive_selected_outcome_edges
from pipelex.graph.stuff_io_spec import GraphValuesMeter
from pipelex.system.data_inclusion_config import DataInclusionConfig
from pipelex.system.exceptions import InvocationPathError
from pipelex.system.execution_chain import ExecutionAttempt
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.trace_context import TraceContext, make_trace_id_prefix
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, ReadableAudio
from pipelex.tools.document_conversion.readable_pdf import ReadablePdf
from pipelex.tracing.event_log_protocol import EventLogProtocol  # ruff: ignore[typing-only-first-party-import] - used in __init__ annotations
from pipelex.tracing.trace_events import (
    AudioConvertedEvent,
    BatchAggregateEvent,
    BatchFannedOutEvent,
    BatchItemEvent,
    ConditionOutputMergeEvent,
    ConditionResolvedEvent,
    ControllerOutputEvent,
    EdgeEvent,
    ExecutionDataEvent,
    FileConvertedEvent,
    ParallelCombineEvent,
    PipeEndErrorEvent,
    PipeEndSkippedEvent,
    PipeEndSuccessEvent,
    PipeStartEvent,
    TraceEvent,
)

INVOCATION_PATH_FAULT_MESSAGE = "A pipe was traced without its invocation path"
"""The error a tracer logs when it cannot derive an invocation's path; the test suite fails any test that logs it."""


def _derive_invocation_path(*, trace_context: TraceContext, pipe_ref: str | None, pipe_type: str, node_kind: NodeKind, node_id: str) -> str | None:
    """The invocation path of a node started under `trace_context`, or None when it has none.

    A binding step runs no pipe, so it has no path. Every invocation has one, given by the segment its controller hands
    it through `JobMetadata.for_child_at`; a controller that hands it none is a fault of the runtime, never of the
    method, and tracing never fails a run for it: the node is traced without a path, its children cannot be placed
    either, and the fault is logged as an error. The test suite fails any test that logs it (`tests/conftest.py`), which
    is where the invariant that every invocation has a path is enforced.
    """
    try:
        return invocation_path_of_start(trace_context=trace_context, pipe_ref=pipe_ref, node_kind=node_kind)
    except InvocationPathError:
        log.error(
            INVOCATION_PATH_FAULT_MESSAGE,
            fields={"pipe_ref": pipe_ref, "pipe_type": pipe_type, "node_id": node_id},
            include_exception=True,
        )
        return None


class _MutableNodeData:
    """Internal mutable data structure for building a node before finalization."""

    def __init__(
        self,
        node_id: str,
        path: str | None,
        pipe_code: str,
        pipe_ref: str | None,
        pipe_type: str,
        node_kind: NodeKind,
        started_at: datetime,
        parent_node_id: str | None,
        input_specs: list[IOSpec] | None = None,
        description: str | None = None,
        activity: str | None = None,
        action: str | None = None,
        domain_code: str | None = None,
    ) -> None:
        self.node_id = node_id
        self.path = path
        self.pipe_code = pipe_code
        self.pipe_ref = pipe_ref
        self.pipe_type = pipe_type
        self.node_kind = node_kind
        self.started_at = started_at
        self.parent_node_id = parent_node_id
        self.description = description
        self.activity = activity
        self.action = action
        self.domain_code = domain_code
        self.ended_at: datetime | None = None
        self.status: NodeStatus = NodeStatus.RUNNING
        self.skip_reason: str | None = None
        self.output_preview: str | None = None
        self.metrics: dict[str, float] = {}
        self.error: PipelexProblem | None = None
        self.error_stack: str | None = None
        self.input_specs: list[IOSpec] = input_specs or []
        self.output_specs: list[IOSpec] = []
        self.execution_data: dict[str, Any] = {}

    def to_node_spec(self) -> NodeSpec:
        """Convert to immutable NodeSpec."""
        assert self.started_at is not None
        assert self.ended_at is not None
        timing = TimingSpec(
            started_at=self.started_at,
            ended_at=self.ended_at,
        )

        # Build NodeIOSpec from captured input/output specs
        outputs = list(self.output_specs)

        node_io = NodeIOSpec(
            inputs=self.input_specs,
            outputs=outputs,
        )

        return NodeSpec(
            node_id=self.node_id,
            path=self.path,
            kind=self.node_kind,
            pipe_code=self.pipe_code,
            pipe_type=self.pipe_type,
            description=self.description,
            activity=self.activity,
            action=self.action,
            domain_code=self.domain_code,
            status=self.status,
            skip_reason=self.skip_reason,
            timing=timing,
            node_io=node_io,
            error=self.error,
            error_stack=self.error_stack,
            metrics=self.metrics,
            execution_data=self.execution_data,
        )


class GraphTracer(GraphTracerProtocol):
    """Builds a GraphSpec by accumulating nodes and edges during pipe execution.

    This tracer maintains an in-memory representation of the execution graph
    that can be finalized into a GraphSpec when the pipeline completes.

    Note: This implementation accumulates data in-memory, which works for
    single-process execution. For truly distributed scenarios, consider
    sending events to an external collector.
    """

    def __init__(self) -> None:
        self._is_active: bool = False
        self._graph_id: str | None = None
        self._pipeline_ref: PipelineRef | None = None
        self._created_at: datetime | None = None
        self._nodes: dict[str, _MutableNodeData] = {}
        self._edges: list[EdgeSpec] = []
        self._node_sequence: int = 0
        self._edge_sequence: int = 0
        # Maps stuff_code (digest) to the node_id that produced it
        self._stuff_producer_map: dict[str, str] = {}
        # Maps list_stuff_code -> (batch_controller_node_id, [(item_stuff_code, item_index), ...])
        # The batch_controller_node_id is tracked to ensure BATCH_ITEM edges can source from the correct node
        self._batch_item_map: dict[str, tuple[str | None, list[tuple[str, int]]]] = {}
        # Maps output_list_stuff_code -> [(item_stuff_code, item_index, batch_controller_node_id), ...]
        # The batch_controller_node_id is tracked to ensure BATCH_AGGREGATE edges target the correct node
        # (the PipeBatch), not a parent controller that may later register as producer of the same stuff.
        # It is tracked per item: the outcomes of a dry-run condition that is a batch's branch each make a list of one item under
        # the branch's one stuff code, and each list is another controller's
        self._batch_aggregate_map: dict[str, list[tuple[str, int, str | None]]] = {}
        # Maps combined_stuff_code -> (parallel_controller_node_id, [(branch_stuff_code, branch_producer_node_id)])
        # Used to create PARALLEL_COMBINE edges from branch outputs to combined output
        # The branch_producer_node_id is snapshotted at registration time, before register_controller_output
        # overrides _stuff_producer_map to point branch stuff codes to the controller node
        self._parallel_combine_map: dict[str, tuple[str, list[tuple[str, str]]]] = {}
        # Dry-run conditions whose outcome outputs merge onto the condition's output digest,
        # applied to the finished graph by the rewrite the event-replay assembler shares
        self._condition_output_merges: list[ConditionOutputMerge] = []
        # Whether this run emits graph (node/edge) events and assembles a GraphSpec on teardown.
        # In costs-only mode this is False: the tracer still mints node ids for the in-memory graph
        # (so usage-event node_id correlation stays valid) but teardown skips the discarded spec build.
        self._emit_graph_events: bool = True
        # Event log for distributed tracing (None = no event emission, direct mode)
        self._event_log: EventLogProtocol | None = None
        # "direct" for single-process mode, the workflow's id otherwise: it names the events' execution, the same in
        # each of its attempts
        self._workflow_id: str = "direct"
        # The attempt of that workflow its engine runs, and the attempts it was dispatched under (empty for the run's own)
        self._attempt: int = 1
        self._lineage: list[ExecutionAttempt] = []
        # The prefix of every node and edge id this attempt mints, which names the trace and the chain, so that no two
        # attempts of one execution, and no two executions dispatched under the same name by different attempts, share
        # an id (`make_trace_id_prefix`)
        self._id_prefix: str = ""
        # Pipeline run ID for event emission
        self._pipeline_run_id: str | None = None
        # Per-writer monotonic counter for event sequencing
        self._event_sequence: int = 0
        # Registries for pipe and concept data (keyed by pipe_ref and concept_ref)
        self._pipe_registry: dict[str, dict[str, Any]] = {}
        self._concept_registry: dict[str, dict[str, Any]] = {}
        # Each distinct value the run's io items carried, once, by stuff digest: the nodes keep their items without it
        # (`lift_io_data`), and the event of the first node to record a value carries it
        self._stuff_data: dict[str, IOData] = {}
        # The values the run's graph records, held together to the run's repetition limits as the recording sites
        # admit them, before they write each one out, once (`make_stuff_io_spec`)
        self._graph_values = GraphValuesMeter()
        self._run_mode: PipeRunMode = PipeRunMode.LIVE
        # The live conditions that have chosen their outcome, by condition node id, each with the outcome-map key it
        # matched (None for the default outcome): teardown derives the SELECTED_OUTCOME edges from them
        self._condition_resolutions: dict[str, str | None] = {}

    @property
    def graph_values(self) -> GraphValuesMeter:
        """The meter of the values this run's graph records, which every site recording a value admits it to first."""
        return self._graph_values

    @property
    def is_active(self) -> bool:
        """Whether tracing is currently active."""
        return self._is_active

    @property
    def _event_pipeline_run_id(self) -> str:
        """Pipeline run ID for event emission, falling back to graph_id."""
        return self._pipeline_run_id or self._graph_id or ""

    def _emit_event(self, event: TraceEvent) -> None:
        """Emit a trace event to the event log.

        Must only be called when self._event_log is not None.
        """
        assert self._event_log is not None
        self._event_log.emit(event)

    def _next_event_sequence(self) -> int:
        """Return the next monotonic sequence number for event emission.

        Delegates to the event log's shared counter so that all emitters
        (GraphTracer, ReportingManager) produce unique sequences.
        """
        if self._event_log is not None:
            return self._event_log.next_sequence()
        seq = self._event_sequence
        self._event_sequence += 1
        return seq

    def _event_writer_id(self) -> str:
        """Writer-id to stamp on every constructed TraceEvent.

        Must only be called when self._event_log is not None. Reading from
        the event log instance keeps the writer_id invariant local to the
        emit site and avoids drift between the log's writer_id and the
        events it stores.
        """
        assert self._event_log is not None
        return self._event_log.writer_id

    def _path_of(self, *, node_id: str | None) -> str | None:
        """The invocation path of a node this tracer started, or None for any other node and for one that runs no pipe."""
        if node_id is None:
            return None
        node_data = self._nodes.get(node_id)
        if node_data is None:
            return None
        return node_data.path

    def _record_io_spec(self, *, io_spec: IOSpec) -> IOSpec:
        """The io item as this tracer's node keeps it, its value, when it carries one, recorded once and noted as written."""
        if io_spec.data is not None and io_spec.digest is not None:
            self._graph_values.confirm_written(digest=io_spec.digest, has_gaps=is_list_with_gaps(data=io_spec.data))
        return lift_io_data(io_spec=io_spec, stuff_data=self._stuff_data)

    def _make_node_id(self) -> str:
        """Generate a node ID, unique to this attempt's chain: the prefix names the trace and the chain."""
        node_id = f"{self._id_prefix}:node_{self._node_sequence}"
        self._node_sequence += 1
        return node_id

    def _make_edge_id(self) -> str:
        """Generate an edge ID, unique to this attempt's chain: the prefix names the trace and the chain."""
        edge_id = f"{self._id_prefix}:edge_{self._edge_sequence}"
        self._edge_sequence += 1
        return edge_id

    @override
    def setup(
        self,
        *,
        graph_id: str,
        data_inclusion: DataInclusionConfig,
        pipeline_ref_domain: str | None = None,
        pipeline_ref_main_pipe: str | None = None,
        event_log: "EventLogProtocol | None" = None,
        workflow_id: str = "direct",
        attempt: int = 1,
        lineage: list[ExecutionAttempt] | None = None,
        pipeline_run_id: str | None = None,
        emit_graph_events: bool = True,
        emit_usage_events: bool = True,
        run_mode: PipeRunMode,
    ) -> TraceContext:
        """Initialize tracing for a new pipeline run.

        Args:
            graph_id: Unique identifier for this execution graph.
            data_inclusion: Configuration controlling which data formats to capture.
            pipeline_ref_domain: Optional domain name for the pipeline.
            pipeline_ref_main_pipe: Optional main pipe name.
            event_log: Optional event log for distributed tracing. When set,
                every tracing method emits a TraceEvent as a side effect.
            workflow_id: The id of the workflow whose code emits the events, the same in each of its attempts, or
                "direct" for single-process mode. It names the events' execution. Outside the direct mode's first
                attempt, node and edge IDs name the chain: the workflow, its attempt and a digest of its lineage
                (`make_trace_id_prefix`).
            attempt: The attempt of that workflow its engine runs, counting from 1, stamped on every event; 1 in
                single-process mode.
            lineage: The attempts the workflow was dispatched under, from the run's own down to the one that
                dispatched it, stamped on every event; None or empty for the run's own workflow.
            pipeline_run_id: Pipeline run ID for event emission. Required when event_log is set.
            emit_graph_events: Whether this run assembles a GraphSpec. When False (costs-only mode),
                teardown skips the discarded spec build; the returned TraceContext carries the flag.
            emit_usage_events: Whether this run emits usage (cost) events. Stamped onto the returned
                TraceContext so it is born with the correct flag.
            run_mode: Whether the run is live or a dry run: stamped on every trace event and on the returned
                TraceContext, and turned into the provenance mode of the generated GraphSpec.
        """
        self._is_active = True
        self._emit_graph_events = emit_graph_events
        self._graph_id = graph_id
        self._pipeline_ref = PipelineRef(
            domain=pipeline_ref_domain,
            main_pipe=pipeline_ref_main_pipe,
        )
        self._created_at = datetime.now(UTC)
        self._nodes = {}
        self._edges = []
        self._node_sequence = 0
        self._edge_sequence = 0
        self._stuff_producer_map = {}
        self._batch_item_map = {}
        self._batch_aggregate_map = {}
        self._parallel_combine_map = {}
        self._condition_output_merges = []
        self._event_log = event_log
        self._workflow_id = workflow_id
        self._attempt = attempt
        self._lineage = list(lineage or [])
        chain = [*self._lineage, ExecutionAttempt(execution=workflow_id, attempt=attempt)]
        self._id_prefix = make_trace_id_prefix(graph_id=graph_id, chain=chain)
        self._pipeline_run_id = pipeline_run_id
        self._event_sequence = 0
        self._pipe_registry = {}
        self._concept_registry = {}
        self._stuff_data = {}
        self._graph_values = GraphValuesMeter(run_mode=run_mode)
        self._run_mode = run_mode
        self._condition_resolutions = {}

        return TraceContext(
            graph_id=graph_id,
            parent_node_id=None,
            node_sequence=0,
            data_inclusion=data_inclusion,
            emit_graph_events=emit_graph_events,
            emit_usage_events=emit_usage_events,
            run_mode=run_mode,
            chain=chain,
        )

    @override
    def teardown(self) -> GraphSpec | None:
        """Finalize tracing and return the built GraphSpec.

        In costs-only mode (``emit_graph_events`` False) the GraphSpec is never consumed, so this
        skips the edge-correlation passes and node-spec construction entirely — close-as-cleanup — and
        returns None. The in-memory nodes accumulated during the run are simply discarded on reset.
        """
        if not self._is_active:
            return None

        graph: GraphSpec | None = None
        if self._emit_graph_events:
            # Mark any still-running nodes as canceled (shouldn't happen in normal flow)
            for node_data in self._nodes.values():
                if node_data.status == NodeStatus.RUNNING:
                    node_data.status = NodeStatus.CANCELED
                    node_data.ended_at = datetime.now(UTC)

            # Generate DATA edges by correlating input stuff_codes with producer nodes
            # (must happen before setting _is_active = False since add_edge checks it)
            self._generate_data_edges()
            self._generate_batch_item_edges()
            self._generate_batch_aggregate_edges()
            self._generate_parallel_combine_edges()
            self._generate_selected_outcome_edges()

            self._is_active = False

            # Build the final GraphSpec
            nodes = [node_data.to_node_spec() for node_data in self._nodes.values()]

            graph = GraphSpec(
                graph_id=self._graph_id or "unknown",
                created_at=self._created_at or datetime.now(UTC),
                pipeline_ref=self._pipeline_ref or PipelineRef(),
                nodes=nodes,
                edges=self._edges,
                meta=make_graphspec_meta(mode=self._run_mode.graphspec_mode),
                pipe_registry=dict(self._pipe_registry),
                concept_registry=dict(self._concept_registry),
                stuff_data=dict(self._stuff_data),
            )
            graph = apply_condition_output_merges(graph=graph, merges=self._condition_output_merges)

        self._is_active = False

        # Reset internal state
        self._graph_id = None
        self._pipeline_ref = None
        self._created_at = None
        self._nodes = {}
        self._edges = []
        self._stuff_producer_map = {}
        self._batch_item_map = {}
        self._batch_aggregate_map = {}
        self._parallel_combine_map = {}
        self._condition_output_merges = []
        if self._event_log is not None:
            self._event_log.close()
        self._event_log = None
        self._workflow_id = "direct"
        self._attempt = 1
        self._lineage = []
        self._id_prefix = ""
        self._pipeline_run_id = None
        self._event_sequence = 0
        self._pipe_registry = {}
        self._concept_registry = {}
        self._stuff_data = {}
        self._graph_values = GraphValuesMeter()
        self._run_mode = PipeRunMode.LIVE
        self._condition_resolutions = {}

        return graph

    def _generate_data_edges(self) -> None:
        """Generate DATA edges by correlating input stuff_codes with producer nodes.

        For each node's input with a digest (stuff_code), find the node that
        produced that stuff and create a DATA edge from producer to consumer.
        """
        for consumer_node_id, node_data in self._nodes.items():
            for input_spec in node_data.input_specs:
                if input_spec.digest is None:
                    continue
                producer_node_id = self._stuff_producer_map.get(input_spec.digest)
                if producer_node_id is None:
                    # No known producer (may be initial input to pipeline)
                    continue
                if producer_node_id == consumer_node_id:
                    # Don't create self-loops
                    continue
                # Create DATA edge: producer → consumer, labeled with the stuff name. The edge
                # carries the optional marker when the producer's output was declared `?` (the
                # value may be absent in other runs) — read off the producer's output spec.
                self.add_edge(
                    source_node_id=producer_node_id,
                    target_node_id=consumer_node_id,
                    edge_kind=EdgeKind.DATA,
                    label=input_spec.name,
                    optional=self._is_optional_output_digest(producer_node_id=producer_node_id, digest=input_spec.digest),
                )

    def _is_optional_output_digest(self, *, producer_node_id: str, digest: str) -> bool:
        """Whether the producer registered this digest as a declared-optional (`?`) output.

        Node lookup here; the marker semantics live in the shared `output_digest_is_optional`.
        """
        producer_data = self._nodes.get(producer_node_id)
        if producer_data is None:
            return False
        return output_digest_is_optional(output_specs=producer_data.output_specs, digest=digest)

    def _generate_batch_item_edges(self) -> None:
        """Generate BATCH_ITEM edges for batch fan-out.

        For each registered batch item extraction, create BATCH_ITEM edges.
        The edge connects:
        - Source: the batch controller node (if provided) or the list producer
        - Target: the branch pipe that consumes the extracted item

        The source/target stuff digests are preserved for the JS renderer to use
        when connecting stuff nodes directly in data-centric mode.
        """
        if not self._batch_item_map:
            return
        reader_node_ids = index_reader_node_ids(input_specs_by_node=((node_id, node_data.input_specs) for node_id, node_data in self._nodes.items()))
        for list_stuff_code, (batch_controller_node_id, item_entries) in self._batch_item_map.items():
            # Determine source node: prefer batch controller, fall back to list producer
            source_node_id = batch_controller_node_id or self._stuff_producer_map.get(list_stuff_code)
            if not source_node_id:
                # Legacy fallback: the first node reading the list
                source_node_id = next(iter(reader_node_ids.get(list_stuff_code, [])), None)
            if not source_node_id:
                continue

            for item_stuff_code, item_index in item_entries:
                # The nodes reading this item (the branch pipes)
                for reader_node_id in reader_node_ids.get(item_stuff_code, []):
                    if reader_node_id == source_node_id:
                        continue
                    self.add_edge(
                        source_node_id=source_node_id,
                        target_node_id=reader_node_id,
                        edge_kind=EdgeKind.BATCH_ITEM,
                        label=f"[{item_index}]",
                        source_stuff_digest=list_stuff_code,
                        target_stuff_digest=item_stuff_code,
                    )

    def _generate_batch_aggregate_edges(self) -> None:
        """Generate BATCH_AGGREGATE edges from item producers to output list producer.

        For each registered batch aggregation, create edges from the branch pipe
        outputs to the node that produces the aggregated list, a PipeBatch, or a
        PipeCondition or a PipeSequence making a list of one item.

        The target node is determined as follows:
        1. If batch_controller_node_id was provided during registration, use that
        2. Otherwise, fall back to looking up the producer from _stuff_producer_map

        The explicit batch_controller_node_id is preferred because the _stuff_producer_map
        may be overwritten when a parent controller (e.g., PipeSequence) finishes after
        the PipeBatch and registers the same output stuff as its own output.
        """
        for output_list_stuff_code, item_entries in self._batch_aggregate_map.items():
            for item_stuff_code, item_index, batch_controller_node_id in item_entries:
                # Determine the target node for the aggregate edge
                # Prefer the explicitly tracked batch controller node_id if available
                target_node_id = batch_controller_node_id or self._stuff_producer_map.get(output_list_stuff_code)
                if not target_node_id:
                    continue

                # Find the producer of this item (the branch pipe)
                item_producer_id = self._stuff_producer_map.get(item_stuff_code)
                if item_producer_id and item_producer_id != target_node_id:
                    self.add_edge(
                        source_node_id=item_producer_id,
                        target_node_id=target_node_id,
                        edge_kind=EdgeKind.BATCH_AGGREGATE,
                        label=f"[{item_index}]",
                        source_stuff_digest=item_stuff_code,
                        target_stuff_digest=output_list_stuff_code,
                    )

    def _generate_parallel_combine_edges(self) -> None:
        """Generate PARALLEL_COMBINE edges from branch output stuff nodes to the combined output stuff node.

        For each registered parallel combine, create edges from each branch output
        to the combined output, showing how individual branch results are merged.

        Uses snapshotted branch producer node IDs captured during register_parallel_combine,
        before register_controller_output overrides _stuff_producer_map.
        """
        for combined_stuff_code, (parallel_controller_node_id, branch_entries) in self._parallel_combine_map.items():
            for branch_stuff_code, branch_producer_id in branch_entries:
                if branch_producer_id != parallel_controller_node_id:
                    self.add_edge(
                        source_node_id=branch_producer_id,
                        target_node_id=parallel_controller_node_id,
                        edge_kind=EdgeKind.PARALLEL_COMBINE,
                        source_stuff_digest=branch_stuff_code,
                        target_stuff_digest=combined_stuff_code,
                    )

    def _generate_selected_outcome_edges(self) -> None:
        """Generate the SELECTED_OUTCOME edges from each resolved condition to the pipe it then started.

        The rule is the one the event-replay assembler applies (`derive_selected_outcome_edges`), so both graphs of a run
        carry the same edges.
        """
        parent_by_node = {node_id: node_data.parent_node_id for node_id, node_data in self._nodes.items()}
        for edge in derive_selected_outcome_edges(resolutions=self._condition_resolutions, parent_by_node=parent_by_node):
            self.add_selected_outcome_edge(
                condition_node_id=edge.condition_node_id,
                outcome_node_id=edge.outcome_node_id,
                selected_outcome=edge.selected_outcome,
            )

    @override
    def register_batch_item_extraction(
        self,
        *,
        list_stuff_code: str,
        item_stuff_code: str,
        item_index: int,
        batch_controller_node_id: str | None = None,
    ) -> None:
        """Register that a list stuff produced an item stuff during batch iteration.

        Args:
            list_stuff_code: The stuff_code of the input list.
            item_stuff_code: The stuff_code of the extracted item.
            item_index: The index of the item in the list.
            batch_controller_node_id: The node_id of the PipeBatch controller performing the fan-out.
                If provided, this will be used as the source node for BATCH_ITEM edges in controller-centric mode.
        """
        if not self._is_active:
            return
        if list_stuff_code not in self._batch_item_map:
            self._batch_item_map[list_stuff_code] = (batch_controller_node_id, [])
        # Unpack tuple to append to the item list (tuples are immutable, but the contained list is mutable)
        _existing_controller_id, item_list = self._batch_item_map[list_stuff_code]
        item_list.append((item_stuff_code, item_index))
        # Note: We keep the first batch_controller_node_id registered for this list
        # (all items for the same input list should come from the same batch controller)

        # Emit BatchItemEvent
        if self._event_log is not None:
            self._emit_event(
                BatchItemEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=batch_controller_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    list_stuff_code=list_stuff_code,
                    item_stuff_code=item_stuff_code,
                    item_index=item_index,
                    batch_controller_node_id=batch_controller_node_id or "",
                )
            )

    @override
    def register_batch_aggregation(
        self,
        *,
        output_list_stuff_code: str,
        item_stuff_code: str,
        item_index: int,
        batch_controller_node_id: str | None = None,
    ) -> None:
        """Register that an item stuff will be aggregated into an output list.

        Args:
            output_list_stuff_code: The stuff_code of the output list.
            item_stuff_code: The stuff_code of the branch's result, a list the output list joins included.
            item_index: The place, counted from 0, of the item that the branch ran for in the batched list.
            batch_controller_node_id: The node_id of the controller that will produce the output list: a PipeBatch, or a
                PipeCondition or a PipeSequence making a list of one item. If provided, this will be used as the target node for
                the item's BATCH_AGGREGATE edge.
        """
        if not self._is_active:
            return
        item_entries = self._batch_aggregate_map.setdefault(output_list_stuff_code, [])
        item_entries.append((item_stuff_code, item_index, batch_controller_node_id))

        # Emit BatchAggregateEvent
        if self._event_log is not None:
            self._emit_event(
                BatchAggregateEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=batch_controller_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    output_list_stuff_code=output_list_stuff_code,
                    item_stuff_code=item_stuff_code,
                    item_index=item_index,
                    batch_controller_node_id=batch_controller_node_id or "",
                )
            )

    @override
    def register_parallel_combine(
        self,
        *,
        combined_stuff_code: str,
        branch_stuff_codes: list[str],
        parallel_controller_node_id: str,
    ) -> None:
        """Register that branch outputs are combined into a single output in PipeParallel.

        Args:
            combined_stuff_code: The stuff_code of the combined output.
            branch_stuff_codes: The stuff_codes of the individual branch outputs.
            parallel_controller_node_id: The node_id of the PipeParallel controller.
        """
        if not self._is_active:
            return
        # Snapshot the current branch producers from _stuff_producer_map before
        # register_controller_output overrides them to point to the controller node.
        # This must be called BEFORE _register_branch_outputs_with_graph_tracer.
        branch_entries: list[tuple[str, str]] = []
        for branch_code in branch_stuff_codes:
            producer_id = self._stuff_producer_map.get(branch_code)
            if producer_id:
                branch_entries.append((branch_code, producer_id))
        self._parallel_combine_map[combined_stuff_code] = (parallel_controller_node_id, branch_entries)

        # Emit ParallelCombineEvent with snapshotted producer IDs
        if self._event_log is not None:
            self._emit_event(
                ParallelCombineEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=parallel_controller_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    combined_stuff_code=combined_stuff_code,
                    branch_stuff_codes=branch_stuff_codes,
                    parallel_controller_node_id=parallel_controller_node_id,
                    branch_producer_node_ids=branch_entries,
                )
            )

    @override
    def register_condition_output_merge(
        self,
        *,
        merge: ConditionOutputMerge,
    ) -> None:
        """Register that a dry-run condition's outcomes all produce the condition's output stuff.

        Args:
            merge: The condition node, its output digest and the outcome digests merged onto it.
        """
        if not self._is_active:
            return
        self._condition_output_merges.append(merge)

        # Emit ConditionOutputMergeEvent
        if self._event_log is not None:
            self._emit_event(
                ConditionOutputMergeEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=merge.condition_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    merge=merge,
                )
            )

    @override
    def register_batch_fan_out(
        self,
        *,
        batch_node_id: str,
        item_count: int,
        branch_pipe_code: str,
        branch_pipe_ref: str,
        branch_pipe_type: str,
    ) -> None:
        """Record that a PipeBatch knows how many items it runs, before it starts any of them.

        Nothing of the graph depends on it: the event is for whoever reads the trace while the run goes on. It is a graph
        event, recorded on a node of this tracer's graph: a run that emits no graph events (costs-only) records none, and
        neither does a tracer that never started the batch's node.

        Args:
            batch_node_id: The PipeBatch's node ID.
            item_count: The number of items the batch runs.
            branch_pipe_code: The bare code of the pipe each item runs.
            branch_pipe_ref: The `domain.code` reference of the pipe each item runs.
            branch_pipe_type: The type of the pipe each item runs.
        """
        if not self._is_active or not self._emit_graph_events:
            return
        if batch_node_id not in self._nodes:
            return
        if self._event_log is not None:
            self._emit_event(
                BatchFannedOutEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=batch_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    node_id=batch_node_id,
                    item_count=item_count,
                    branch_pipe_code=branch_pipe_code,
                    branch_pipe_ref=branch_pipe_ref,
                    branch_pipe_type=branch_pipe_type,
                )
            )

    @override
    def register_condition_resolution(
        self,
        *,
        condition_node_id: str,
        rendered_value: str,
        selected_outcome: str | None,
    ) -> None:
        """Record that a live PipeCondition has chosen its outcome, before the chosen pipe starts.

        The graph's SELECTED_OUTCOME edge runs from the condition to the pipe it then starts under its node, derived at
        teardown, as the event-replay assembler derives it from this resolution's event and that pipe's start, whichever
        tracer wrote the start. An outcome mapped to `continue` or `fail` starts no pipe, and so draws no edge. A run that
        emits no graph events (costs-only) records no resolution, and neither does a tracer that never started the
        condition's node, which would otherwise write an event the assembler could draw an edge from a node absent from
        the graph with.

        Args:
            condition_node_id: The PipeCondition's node ID.
            rendered_value: The value the condition's expression rendered.
            selected_outcome: The outcome-map key the value matched, or None when the default outcome was taken.
        """
        if not self._is_active or not self._emit_graph_events:
            return
        if condition_node_id not in self._nodes:
            return
        self._condition_resolutions[condition_node_id] = selected_outcome
        if self._event_log is not None:
            self._emit_event(
                ConditionResolvedEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=condition_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    node_id=condition_node_id,
                    rendered_value=rendered_value,
                    selected_outcome=selected_outcome,
                )
            )

    @override
    def on_pipe_start(
        self,
        trace_context: TraceContext,
        *,
        pipe_code: str,
        pipe_ref: str | None,
        pipe_type: str,
        node_kind: NodeKind,
        started_at: datetime,
        input_specs: list[IOSpec] | None = None,
        pipe_data: dict[str, Any] | None = None,
        concept_data: list[dict[str, Any]] | None = None,
        description: str | None = None,
        activity: str | None = None,
        action: str | None = None,
        domain_code: str | None = None,
        step_count: int | None = None,
        branch_count: int | None = None,
    ) -> tuple[str, TraceContext]:
        """Record the start of a pipe execution.

        The node's invocation path is derived here, from the path of the invocation it runs under and the segment its
        controller gave it, or from its own `pipe_ref` for the run's entry pipe; the pipes it runs continue it. Tracing
        never fails a run: an inactive tracer records nothing and derives no path, and a node whose path cannot be
        derived is traced without one (see `_derive_invocation_path`).
        """
        if not self._is_active:
            # Return dummy values when not active
            node_id = trace_context.make_node_id()
            child_context = trace_context.copy_for_child(node_id, next_sequence=trace_context.node_sequence + 1, invocation_path=None)
            return node_id, child_context

        # Generate node ID (names the chain outside the direct mode's first attempt)
        node_id = self._make_node_id()
        invocation_path = _derive_invocation_path(
            trace_context=trace_context, pipe_ref=pipe_ref, pipe_type=pipe_type, node_kind=node_kind, node_id=node_id
        )

        # Create mutable node data
        node_data = _MutableNodeData(
            node_id=node_id,
            path=invocation_path,
            pipe_code=pipe_code,
            pipe_ref=pipe_ref,
            pipe_type=pipe_type,
            node_kind=node_kind,
            started_at=started_at,
            parent_node_id=trace_context.parent_node_id,
            input_specs=[self._record_io_spec(io_spec=input_spec) for input_spec in input_specs or []],
            description=description,
            activity=activity,
            action=action,
            domain_code=domain_code,
        )
        self._nodes[node_id] = node_data

        # Accumulate pipe and concept registry data (deduplicated)
        if trace_context.data_inclusion.pipe_and_concept_registry:
            if pipe_data is not None:
                pipe_ref = f"{pipe_data.get('domain_code', '')}.{pipe_data.get('code', '')}"
                if pipe_ref not in self._pipe_registry:
                    self._pipe_registry[pipe_ref] = pipe_data
            if concept_data is not None:
                for concept_item in concept_data:
                    concept_ref = f"{concept_item.get('domain_code', '')}.{concept_item.get('code', '')}"
                    if concept_ref not in self._concept_registry:
                        self._concept_registry[concept_ref] = concept_item

        # Emit PipeStartEvent (after registry accumulation so fields are populated)
        if self._event_log is not None:
            self._emit_event(
                PipeStartEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=started_at,
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    parent_node_id=trace_context.parent_node_id,
                    pipe_code=pipe_code,
                    pipe_ref=pipe_ref,
                    pipe_type=pipe_type,
                    node_kind=node_kind,
                    description=description,
                    activity=activity,
                    action=action,
                    domain_code=domain_code,
                    input_specs=input_specs or [],
                    pipe_data=pipe_data or {},
                    concept_data=concept_data or [],
                    step_count=step_count,
                    branch_count=branch_count,
                )
            )

        # Add containment edge from parent if this is a child pipe
        if trace_context.parent_node_id is not None:
            self.add_edge(
                source_node_id=trace_context.parent_node_id,
                target_node_id=node_id,
                edge_kind=EdgeKind.CONTAINS,
            )

        # Create child context - use copy_for_child to preserve include_full_data
        child_context = trace_context.copy_for_child(
            child_node_id=node_id,
            next_sequence=self._node_sequence,
            invocation_path=invocation_path,
        )

        return node_id, child_context

    @override
    def register_execution_data(
        self,
        *,
        node_id: str,
        execution_data: dict[str, Any],
    ) -> None:
        """Register execution metadata for a node."""
        if not self._is_active:
            return
        node_data = self._nodes.get(node_id)
        if node_data is None:
            return
        node_data.execution_data.update(execution_data)

        # Emit ExecutionDataEvent
        if self._event_log is not None:
            self._emit_event(
                ExecutionDataEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    execution_data=execution_data,
                )
            )

    @override
    def register_file_conversion(
        self,
        *,
        node_id: str,
        input_name: str | None,
        format_key: str,
        readable_pdf: ReadablePdf,
    ) -> None:
        """Record that a step reads an Office file as its PDF, as a `file_converted` event on the step's node.

        Nothing of the graph depends on it: the event is for the trace's readers, the page count explaining what the
        step is billed on. Like the execution data of a node, it is recorded only on a node this tracer started.
        """
        if not self._is_active:
            return
        node_data = self._nodes.get(node_id)
        if node_data is None:
            return
        if self._event_log is not None:
            self._emit_event(
                FileConvertedEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    input_name=input_name,
                    format_key=format_key,
                    origin=readable_pdf.origin,
                    converter_name=readable_pdf.converter_name,
                    converter_version=readable_pdf.converter_version,
                    page_count=readable_pdf.page_count,
                    conversion_seconds=readable_pdf.conversion_seconds,
                )
            )

    @override
    def register_audio_conversion(
        self,
        *,
        node_id: str,
        input_name: str | None,
        purpose: AudioConversionPurpose,
        readable_audio: ReadableAudio,
    ) -> None:
        """Record that a step reads or delivers a converted recording, as an `audio_converted` event on the step's node.

        Nothing of the graph depends on it: the event is for the trace's readers. Like a file conversion, it is recorded
        only on a node this tracer started, and only for a conversion, never for a measurement alone.
        """
        if not self._is_active or not readable_audio.origin.is_conversion or readable_audio.target_label is None:
            return
        node_data = self._nodes.get(node_id)
        if node_data is None:
            return
        if self._event_log is not None:
            self._emit_event(
                AudioConvertedEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    input_name=input_name,
                    purpose=purpose,
                    source_format=readable_audio.source_format,
                    target_label=readable_audio.target_label,
                    origin=readable_audio.origin,
                    converter_name=readable_audio.converter_name,
                    converter_version=readable_audio.converter_version,
                    duration_seconds=readable_audio.audio.duration_seconds,
                    conversion_seconds=readable_audio.conversion_seconds,
                )
            )

    @override
    def on_pipe_end_success(
        self,
        node_id: str,
        *,
        ended_at: datetime,
        output_preview: str | None = None,
        metrics: dict[str, float] | None = None,
        output_spec: IOSpec | None = None,
        output_concept_data: dict[str, Any] | None = None,
    ) -> None:
        """Record successful completion of a pipe execution."""
        if not self._is_active:
            return

        node_data = self._nodes.get(node_id)
        if node_data is None:
            return

        node_data.ended_at = ended_at
        node_data.status = NodeStatus.SUCCEEDED
        node_data.output_preview = output_preview
        if metrics:
            node_data.metrics = metrics

        # Accumulate output concept data (deduplicated)
        if output_concept_data is not None:
            concept_ref = f"{output_concept_data.get('domain_code', '')}.{output_concept_data.get('code', '')}"
            if concept_ref not in self._concept_registry:
                self._concept_registry[concept_ref] = output_concept_data

        # Store output spec and register in producer map for data flow tracking
        if output_spec is not None:
            # Skip pass-through outputs: if the output digest matches one of the node's
            # input digests, the output is just the unchanged input flowing through
            # (e.g., PipeParallel with add_each_output where main_stuff is the original input)
            input_digests = {spec.digest for spec in node_data.input_specs if spec.digest is not None}
            if output_spec.digest in input_digests:
                # Pass-through: don't register as output or producer
                pass
            else:
                node_data.output_specs.append(self._record_io_spec(io_spec=output_spec))
                # Register this node as the producer of this stuff_code (digest)
                if output_spec.digest:
                    self._stuff_producer_map[output_spec.digest] = node_id

        # Emit PipeEndSuccessEvent
        if self._event_log is not None:
            self._emit_event(
                PipeEndSuccessEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=ended_at,
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    pipe_code=node_data.pipe_code,
                    pipe_ref=node_data.pipe_ref,
                    pipe_type=node_data.pipe_type,
                    ended_at=ended_at,
                    output_spec=output_spec,
                    metrics=metrics or {},
                    output_concept_data=output_concept_data or {},
                )
            )

    @override
    def register_controller_output(
        self,
        *,
        node_id: str,
        output_spec: IOSpec,
    ) -> None:
        """Register an additional output for a controller node.

        This allows controllers like PipeParallel to explicitly register their
        branch outputs, overriding sub-pipe registrations in _stuff_producer_map
        so that DATA edges flow from the controller to downstream consumers.

        Args:
            node_id: The controller node ID.
            output_spec: The IOSpec describing the output.
        """
        if not self._is_active:
            return

        node_data = self._nodes.get(node_id)
        if node_data is None:
            return

        node_data.output_specs.append(self._record_io_spec(io_spec=output_spec))
        if output_spec.digest:
            self._stuff_producer_map[output_spec.digest] = node_id

        # Emit ControllerOutputEvent
        if self._event_log is not None:
            self._emit_event(
                ControllerOutputEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    output_spec=output_spec,
                )
            )

    @override
    def on_pipe_end_error(
        self,
        node_id: str,
        *,
        ended_at: datetime,
        problem: PipelexProblem,
        error_stack: str | None = None,
    ) -> None:
        """Record failed completion of a pipe execution."""
        if not self._is_active:
            return

        node_data = self._nodes.get(node_id)
        if node_data is None:
            return

        node_data.ended_at = ended_at
        node_data.status = NodeStatus.FAILED
        node_data.error = problem
        node_data.error_stack = error_stack

        # Emit PipeEndErrorEvent
        if self._event_log is not None:
            self._emit_event(
                PipeEndErrorEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=ended_at,
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    pipe_code=node_data.pipe_code,
                    pipe_ref=node_data.pipe_ref,
                    pipe_type=node_data.pipe_type,
                    ended_at=ended_at,
                    error=problem,
                    error_stack=error_stack,
                )
            )

    @override
    def on_pipe_end_skipped(
        self,
        node_id: str,
        *,
        ended_at: datetime,
        skip_reason: str,
        output_spec: IOSpec | None = None,
        output_concept_data: dict[str, Any] | None = None,
    ) -> None:
        """Record that a pipe was lifted (skipped): its own node state, with the reason.

        A lifted pipe with a PLURAL output still writes a real empty-list Stuff (D4) that
        downstream pipes consume — its spec registers in the producer map exactly like a
        success output, so the DATA edge to those consumers resolves.
        """
        if not self._is_active:
            return

        node_data = self._nodes.get(node_id)
        if node_data is None:
            return

        node_data.ended_at = ended_at
        node_data.status = NodeStatus.SKIPPED
        node_data.skip_reason = skip_reason

        # Accumulate output concept data (deduplicated) — mirrors on_pipe_end_success
        if output_concept_data is not None:
            concept_ref = f"{output_concept_data.get('domain_code', '')}.{output_concept_data.get('code', '')}"
            if concept_ref not in self._concept_registry:
                self._concept_registry[concept_ref] = output_concept_data

        # Store output spec and register in producer map — mirrors on_pipe_end_success
        # (including the pass-through check, vacuous here since the empty list is fresh)
        if output_spec is not None:
            input_digests = {spec.digest for spec in node_data.input_specs if spec.digest is not None}
            if output_spec.digest not in input_digests:
                node_data.output_specs.append(self._record_io_spec(io_spec=output_spec))
                if output_spec.digest:
                    self._stuff_producer_map[output_spec.digest] = node_id

        # Emit PipeEndSkippedEvent
        if self._event_log is not None:
            self._emit_event(
                PipeEndSkippedEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=node_data.path,
                    mode=self._run_mode,
                    timestamp=ended_at,
                    sequence=self._next_event_sequence(),
                    node_id=node_id,
                    pipe_code=node_data.pipe_code,
                    pipe_ref=node_data.pipe_ref,
                    pipe_type=node_data.pipe_type,
                    ended_at=ended_at,
                    skip_reason=skip_reason,
                    output_spec=output_spec,
                    output_concept_data=output_concept_data or {},
                )
            )

    @override
    def add_edge(
        self,
        *,
        source_node_id: str,
        target_node_id: str,
        edge_kind: EdgeKind,
        label: str | None = None,
        source_stuff_digest: str | None = None,
        target_stuff_digest: str | None = None,
        optional: bool = False,
    ) -> None:
        """Add an edge between two nodes."""
        if not self._is_active:
            return

        edge_id = self._make_edge_id()

        edge = EdgeSpec(
            edge_id=edge_id,
            source=source_node_id,
            target=target_node_id,
            kind=edge_kind,
            optional=optional,
            label=label,
            source_stuff_digest=source_stuff_digest,
            target_stuff_digest=target_stuff_digest,
        )
        self._edges.append(edge)

        # Emit EdgeEvent
        if self._event_log is not None:
            self._emit_event(
                EdgeEvent(
                    pipeline_run_id=self._event_pipeline_run_id,
                    writer_id=self._event_writer_id(),
                    workflow_id=self._workflow_id,
                    attempt=self._attempt,
                    lineage=list(self._lineage),
                    path=self._path_of(node_id=target_node_id),
                    mode=self._run_mode,
                    timestamp=datetime.now(UTC),
                    sequence=self._next_event_sequence(),
                    edge_id=edge_id,
                    source_node_id=source_node_id,
                    target_node_id=target_node_id,
                    edge_kind=edge_kind,
                    optional=optional,
                    label=label,
                    source_stuff_digest=source_stuff_digest,
                    target_stuff_digest=target_stuff_digest,
                )
            )

    def add_selected_outcome_edge(
        self,
        *,
        condition_node_id: str,
        outcome_node_id: str,
        selected_outcome: str | None,
    ) -> None:
        """Add an edge from a condition to the pipe of the outcome it chose.

        Args:
            condition_node_id: The condition pipe's node ID.
            outcome_node_id: The node ID of the pipe the chosen outcome runs.
            selected_outcome: The outcome-map key the condition matched, which labels the edge, or None when it took
                its default outcome, which leaves the edge unlabelled.
        """
        self.add_edge(
            source_node_id=condition_node_id,
            target_node_id=outcome_node_id,
            edge_kind=EdgeKind.SELECTED_OUTCOME,
            label=selected_outcome,
        )
