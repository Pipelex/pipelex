"""Reconstructs a GraphSpec from a flat list of trace events.

This is the core algorithm for distributed tracing — equivalent to
GraphTracer.teardown() but working from serialized events instead of
in-memory state. Used after Temporal execution to assemble cross-worker
graphs from NDJSON event files. The graph's provenance mode is the run mode
its events state, never one the caller passes.

A run's record holds the events of every attempt of every workflow, and the
graph is built from the current ones alone: a higher attempt of a workflow
supersedes the earlier one and everything it dispatched
(`pipelex.system.execution_chain`), so a retried invocation is one node, the
one its latest attempt ran, and never a failed node beside a succeeded one.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from pipelex import log
from pipelex.graph.condition_output_merge import ConditionOutputMerge, apply_condition_output_merges
from pipelex.graph.graphspec import (
    EdgeKind,
    EdgeSpec,
    GraphSpec,
    GraphSpecMode,
    GraphUsageSpec,
    IOData,
    IOSpec,
    NodeIOSpec,
    NodeKind,
    NodeSpec,
    NodeStatus,
    NodeUsageSpec,
    PipelineRef,
    TimingSpec,
    index_reader_node_ids,
    keep_stuff_data,
    lift_io_data,
    make_graphspec_meta,
    output_digest_is_optional,
)
from pipelex.graph.selected_outcome import derive_selected_outcome_edges
from pipelex.system.execution_chain import current_chain_keys
from pipelex.tracing.exceptions import TraceEventModeError
from pipelex.tracing.trace_events import (
    IO_DATA_OMITTED_BYTES_KEY,
    UNATTRIBUTED_NODE_ID,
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
    StuffDataEvent,
    TraceEvent,
    UsageReportEvent,
)
from pipelex.tracing.usage_attribution import NodeUsages, attribute_usage, make_self_contained_spec

if TYPE_CHECKING:
    from pipelex.errors.problem import PipelexProblem


class _AssemblerNodeData:
    """Internal mutable data structure for building a node from events.

    Mirrors _MutableNodeData from graph_tracer.py.
    """

    def __init__(
        self,
        node_id: str,
        path: str | None,
        pipe_code: str,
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
        self.metrics: dict[str, float] = {}
        self.usage_spec: NodeUsageSpec | None = None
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

        node_io = NodeIOSpec(
            inputs=self.input_specs,
            outputs=list(self.output_specs),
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
            usage=self.usage_spec,
            execution_data=self.execution_data,
        )


class AssembledGraph(NamedTuple):
    """A graph assembled from a run's trace events, with what the assembly found missing from it.

    Attributes:
        graph_spec: The assembled graph.
        mode: Its provenance mode, the run mode its events state: a dry run's graph is ``DRY``.
        usages_by_never_started_node: The usage each node the trace never started reported, by node id; empty when the
            graph is complete. The usage of a superseded attempt and fallback usage (``UNATTRIBUTED_NODE_ID``) are not
            here, since neither names a node that went missing.
    """

    graph_spec: GraphSpec
    mode: GraphSpecMode
    usages_by_never_started_node: Mapping[str, NodeUsages]


class GraphSpecAssembler:
    """Reconstructs a GraphSpec from trace events.

    Two-pass algorithm:
    - Pass 1: Build nodes, producer map, per-node usage totals, and collect metadata
      from all events.
    - Pass 2: Generate DATA, BATCH_ITEM, BATCH_AGGREGATE, PARALLEL_COMBINE edges
      using the complete producer map, and SELECTED_OUTCOME edges from each live
      condition's resolution to the pipe it then started, whichever workflow wrote
      that start, then attribute usage — resolve each usage
      total against the now-complete node set, roll subtrees up the parentage chain,
      and compute the run total.

    Usage attribution deliberately waits for pass 2: a ``UsageReportEvent`` can be read
    before the ``PipeStartEvent`` of the node it names (they can come from different
    workers, and the stream is ordered by (chain, sequence)), so "is this node
    real?" is only answerable once every event has been seen.

    Only current events build the graph, and the earliest of them dates it: an event whose
    chain holds a superseded attempt is dropped, since a new attempt of a workflow replaces
    what its earlier attempt, and every workflow that attempt dispatched, did. Its usage was
    spent all the same, so a superseded usage report still counts in the run's total, as
    unattributed usage: the node it named belongs to an attempt the graph does not show.

    Usage named by a node the trace never started means a start event was lost and the graph is incomplete. Besides the
    warning logged for each such node, ``assemble_with_never_started_usage`` returns those nodes and their usage beside
    the graph, and the assembly reports nothing itself: whether the run's incomplete graph reaches the operator's error
    trackers is the run's own policy, which only its caller knows (``pipelex.pipe_run.tracing_assembly``).
    """

    @staticmethod
    def assemble(
        events: Sequence[TraceEvent],
        *,
        graph_id: str,
        pipeline_ref: PipelineRef | None = None,
    ) -> GraphSpec:
        """Assemble a GraphSpec from a flat list of trace events.

        The GraphSpec's provenance mode is the run mode every event states. Free of side effects other than its log
        lines: ``assemble_with_never_started_usage`` returns the same graph with what the assembly found missing from it.

        Args:
            events: Flat list of trace events, pre-sorted by (chain, sequence), the events of
                superseded attempts included.
            graph_id: The graph identifier for the assembled GraphSpec.
            pipeline_ref: Optional pipeline reference metadata.

        Returns:
            A complete GraphSpec with nodes and edges.

        Raises:
            TraceEventModeError: When the events mix modes, or there are none, and so state no single run mode.
        """
        return GraphSpecAssembler.assemble_with_never_started_usage(events=events, graph_id=graph_id, pipeline_ref=pipeline_ref).graph_spec

    @staticmethod
    def assemble_with_never_started_usage(
        *,
        events: Sequence[TraceEvent],
        graph_id: str,
        pipeline_ref: PipelineRef | None = None,
    ) -> AssembledGraph:
        """Assemble a GraphSpec from a flat list of trace events, with the usage of the nodes the trace never started.

        The GraphSpec's provenance mode is the run mode every event states. Nothing is reported from here: a caller that
        knows the run's reporting policy reports the never-started nodes when it should.

        Args:
            events: Flat list of trace events, pre-sorted by (chain, sequence), the events of
                superseded attempts included.
            graph_id: The graph identifier for the assembled GraphSpec.
            pipeline_ref: Optional pipeline reference metadata.

        Returns:
            The complete GraphSpec, its mode, and the usage each node the trace never started reported, by node id.

        Raises:
            TraceEventModeError: When the events mix modes, or there are none, and so state no single run mode.
        """
        mode = _graphspec_mode_of_events(events=events, graph_id=graph_id)
        assembler = _AssemblerState(
            graph_id=graph_id,
            pipeline_ref=pipeline_ref or PipelineRef(),
            mode=mode,
            current_chain_keys=current_chain_keys(chains=[event.chain for event in events]),
        )
        assembler.pass_one(events)
        assembler.pass_two()
        return AssembledGraph(
            graph_spec=assembler.build_graph_spec(),
            mode=mode,
            usages_by_never_started_node=assembler.usages_by_never_started_node,
        )


def _graphspec_mode_of_events(*, events: Sequence[TraceEvent], graph_id: str) -> GraphSpecMode:
    """The provenance mode of the graph built from `events`: the one run mode they all state.

    Raises:
        TraceEventModeError: When the events mix modes, or there are none.
    """
    run_modes = {event.mode for event in events}
    if not run_modes:
        msg = f"No trace events to assemble graph '{graph_id}' from, so no run mode to state as its provenance."
        raise TraceEventModeError(msg)
    if len(run_modes) > 1:
        modes_str = ", ".join(sorted(run_modes))
        msg = f"The trace events of graph '{graph_id}' mix run modes ({modes_str}), so they hold more than one run; no graph is built from them."
        raise TraceEventModeError(msg)
    return run_modes.pop().graphspec_mode


class _AssemblerState:
    """Mutable state for a single assembler invocation."""

    def __init__(self, graph_id: str, pipeline_ref: PipelineRef, mode: GraphSpecMode, current_chain_keys: set[str]) -> None:
        self._graph_id = graph_id
        self._pipeline_ref = pipeline_ref
        self._mode = mode
        # The chains no attempt of the run supersedes: only their events build the graph
        self._current_chain_keys = current_chain_keys
        self._earliest_timestamp: datetime | None = None

        # Pass 1 accumulation
        self._nodes: dict[str, _AssemblerNodeData] = {}
        self._explicit_edges: list[EdgeSpec] = []
        self._stuff_producer_map: dict[str, str] = {}
        self._batch_item_map: dict[str, tuple[str | None, list[tuple[str, int]]]] = {}
        self._batch_aggregate_map: dict[str, list[tuple[str, int, str | None]]] = {}
        self._parallel_combine_map: dict[str, tuple[str, list[tuple[str, str]]]] = {}
        self._condition_output_merges: list[ConditionOutputMerge] = []
        # The live conditions that have chosen their outcome, by condition node id, each with the outcome-map key it
        # matched (None for the default outcome): pass 2 derives the SELECTED_OUTCOME edges from them
        self._condition_resolutions: dict[str, str | None] = {}

        # Registries (accumulated from events, deduplicated)
        self._pipe_registry: dict[str, dict[str, Any]] = {}
        self._concept_registry: dict[str, dict[str, Any]] = {}
        # Each distinct value the events carried, once, by stuff digest: an io item's (`lift_io_data`), or one the store
        # wrote beside the event it was left out of (`StuffDataEvent`)
        self._stuff_data: dict[str, IOData] = {}
        # The size of each value the store left out of the last event that held it, by stuff digest
        self._omitted_data_bytes: dict[str, Any] = {}

        # Edge ID counter for assembler-generated edges
        self._edge_sequence: int = 0
        # Edges generated in Pass 2 (DATA, BATCH_ITEM, etc.)
        self._generated_edges: list[EdgeSpec] = []

        # Usage records, keyed by the node_id the event named — resolved against the
        # real node set in pass 2 (see the class docstring). Raw records, not totals:
        # the arithmetic is the cost engine's, applied once in usage_attribution.
        self._usage_by_reported_node: dict[str, NodeUsages] = {}
        self._graph_usage: GraphUsageSpec | None = None
        # The usage of the nodes the trace never started, by node id: the graph is incomplete when it holds any.
        self.usages_by_never_started_node: dict[str, NodeUsages] = {}

    def pass_one(self, events: Sequence[TraceEvent]) -> None:
        """Pass 1: Build nodes, producer map, and collect metadata."""
        for event in events:
            if event.chain_key not in self._current_chain_keys:
                # A superseded attempt's event: what it recorded was done again, or undone, by a later attempt, so it
                # neither builds the graph nor dates it. Its usage was spent all the same, so it counts in the run's
                # total, unattributed.
                if isinstance(event, UsageReportEvent):
                    self._usage_by_reported_node.setdefault(UNATTRIBUTED_NODE_ID, []).append(event.tokens_usage)
                continue

            self._track_earliest_timestamp(event)

            if isinstance(event, PipeStartEvent):
                self._handle_pipe_start(event)
            elif isinstance(event, PipeEndSuccessEvent):
                self._handle_pipe_end_success(event)
            elif isinstance(event, PipeEndErrorEvent):
                self._handle_pipe_end_error(event)
            elif isinstance(event, PipeEndSkippedEvent):
                self._handle_pipe_end_skipped(event)
            elif isinstance(event, EdgeEvent):
                self._handle_edge_event(event)
            elif isinstance(event, ControllerOutputEvent):
                self._handle_controller_output(event)
            elif isinstance(event, BatchItemEvent):
                self._handle_batch_item(event)
            elif isinstance(event, BatchAggregateEvent):
                self._handle_batch_aggregate(event)
            elif isinstance(event, ParallelCombineEvent):
                self._handle_parallel_combine(event)
            elif isinstance(event, ConditionOutputMergeEvent):
                self._handle_condition_output_merge(event)
            elif isinstance(event, ExecutionDataEvent):
                self._handle_execution_data(event)
            elif isinstance(event, UsageReportEvent):
                self._handle_usage_report(event)
            elif isinstance(event, ConditionResolvedEvent):
                self._handle_condition_resolved(event)
            elif isinstance(event, BatchFannedOutEvent):
                # A batch's width is for the readers following a run while it goes on: the graph already holds its
                # items, as the batch's children.
                pass
            elif isinstance(event, StuffDataEvent):
                for digest, data in event.stuff_data.items():
                    keep_stuff_data(digest=digest, data=data, stuff_data=self._stuff_data)
                    self._omitted_data_bytes.pop(digest, None)
            elif isinstance(event, FileConvertedEvent | AudioConvertedEvent):
                # A conversion is for the trace's readers, who explain a step's pages and bill with it: the graph does not
                # draw it yet.
                pass
            else:
                log.warning("A trace event of a type the assembler does not handle was dropped", fields={"trace_event_type": type(event).__name__})

        # Mark any still-running nodes as CANCELED
        self._mark_canceled_nodes()
        self._mark_omitted_data()

    def pass_two(self) -> None:
        """Pass 2: Generate edges using the complete producer map, then attribute usage."""
        self._generate_data_edges()
        self._generate_batch_item_edges()
        self._generate_batch_aggregate_edges()
        self._generate_parallel_combine_edges()
        self._generate_selected_outcome_edges()
        self._attribute_usage()

    def build_graph_spec(self) -> GraphSpec:
        """Build the final GraphSpec from accumulated state."""
        nodes = [node_data.to_node_spec() for node_data in self._nodes.values()]
        all_edges = self._explicit_edges + self._get_generated_edges()

        graph = GraphSpec(
            graph_id=self._graph_id,
            created_at=self._earliest_timestamp or datetime.now(UTC),
            pipeline_ref=self._pipeline_ref,
            nodes=nodes,
            edges=all_edges,
            usage=self._graph_usage,
            meta=make_graphspec_meta(mode=self._mode),
            pipe_registry=dict(self._pipe_registry),
            concept_registry=dict(self._concept_registry),
            stuff_data=dict(self._stuff_data),
        )
        # Mirrors GraphTracer.teardown(): the merges apply to the finished graph, through the same rewrite.
        return apply_condition_output_merges(graph=graph, merges=self._condition_output_merges)

    # ------------------------------------------------------------------
    # Pass 1 handlers
    # ------------------------------------------------------------------

    def _track_earliest_timestamp(self, event: TraceEvent) -> None:
        if self._earliest_timestamp is None or event.timestamp < self._earliest_timestamp:
            self._earliest_timestamp = event.timestamp

    def _record_io_spec(self, *, io_spec: IOSpec) -> IOSpec:
        """The io item as the graph's node keeps it: its value recorded once, or its size when the store left it out.

        A dry run's outcomes give one digest several values in turn, so the last event to hold a value decides whether
        the items naming the digest from there on state a size.
        """
        if io_spec.digest is not None:
            if IO_DATA_OMITTED_BYTES_KEY in io_spec.extra:
                self._omitted_data_bytes[io_spec.digest] = io_spec.extra[IO_DATA_OMITTED_BYTES_KEY]
            elif io_spec.data is not None:
                self._omitted_data_bytes.pop(io_spec.digest, None)
            elif io_spec.digest in self._omitted_data_bytes:
                io_spec = io_spec.model_copy(update={"extra": {**io_spec.extra, IO_DATA_OMITTED_BYTES_KEY: self._omitted_data_bytes[io_spec.digest]}})
        return lift_io_data(io_spec=io_spec, stuff_data=self._stuff_data)

    def _drop_event_of_unstarted_node(
        self, *, event: PipeEndSuccessEvent | PipeEndSkippedEvent | ControllerOutputEvent, output_spec: IOSpec | None
    ) -> None:
        """Drop an event naming a node whose start is not in the trace, and keep the value it carries.

        The steps that read the value afterwards name it by its digest alone, so this event may be the only one to hold it.
        """
        log.warning(
            "A trace event names a node the trace never started, and was dropped",
            fields={"trace_event_type": type(event).__name__, "node_id": event.node_id},
        )
        if output_spec is not None:
            self._record_io_spec(io_spec=output_spec)

    def _mark_omitted_data(self) -> None:
        """Settle which items state the size of a value the store left out, once every event is read.

        An item states it when no event carries its value, whichever node recorded the stuff first, and no longer does
        when a value was written after the event it was left out of: beside that event, or on a later one.
        """
        for node_data in self._nodes.values():
            node_data.input_specs = [self._with_omitted_data_mark(io_spec=io_spec) for io_spec in node_data.input_specs]
            node_data.output_specs = [self._with_omitted_data_mark(io_spec=io_spec) for io_spec in node_data.output_specs]

    def _with_omitted_data_mark(self, *, io_spec: IOSpec) -> IOSpec:
        if io_spec.digest is None:
            return io_spec
        is_marked = IO_DATA_OMITTED_BYTES_KEY in io_spec.extra
        is_left_out = io_spec.digest in self._omitted_data_bytes
        if is_marked and not is_left_out:
            return io_spec.model_copy(update={"extra": {key: value for key, value in io_spec.extra.items() if key != IO_DATA_OMITTED_BYTES_KEY}})
        if is_left_out and not is_marked and io_spec.digest not in self._stuff_data:
            return io_spec.model_copy(update={"extra": {**io_spec.extra, IO_DATA_OMITTED_BYTES_KEY: self._omitted_data_bytes[io_spec.digest]}})
        return io_spec

    def _handle_pipe_start(self, event: PipeStartEvent) -> None:
        node_data = _AssemblerNodeData(
            node_id=event.node_id,
            path=event.path,
            pipe_code=event.pipe_code,
            pipe_type=event.pipe_type,
            node_kind=event.node_kind,
            started_at=event.timestamp,
            parent_node_id=event.parent_node_id,
            input_specs=[self._record_io_spec(io_spec=input_spec) for input_spec in event.input_specs],
            description=event.description,
            activity=event.activity,
            action=event.action,
            domain_code=event.domain_code,
        )
        self._nodes[event.node_id] = node_data

        # Accumulate pipe and concept registry data (deduplicated)
        if event.pipe_data:
            pipe_ref = f"{event.pipe_data.get('domain_code', '')}.{event.pipe_data.get('code', '')}"
            if pipe_ref not in self._pipe_registry:
                self._pipe_registry[pipe_ref] = event.pipe_data
        for concept_item in event.concept_data:
            concept_ref = f"{concept_item.get('domain_code', '')}.{concept_item.get('code', '')}"
            if concept_ref not in self._concept_registry:
                self._concept_registry[concept_ref] = concept_item

    def _handle_pipe_end_success(self, event: PipeEndSuccessEvent) -> None:
        node_data = self._nodes.get(event.node_id)
        if node_data is None:
            self._drop_event_of_unstarted_node(event=event, output_spec=event.output_spec)
            return

        node_data.ended_at = event.ended_at
        node_data.status = NodeStatus.SUCCEEDED
        if event.metrics:
            node_data.metrics = event.metrics

        # Accumulate output concept data (deduplicated)
        if event.output_concept_data:
            concept_ref = f"{event.output_concept_data.get('domain_code', '')}.{event.output_concept_data.get('code', '')}"
            if concept_ref not in self._concept_registry:
                self._concept_registry[concept_ref] = event.output_concept_data

        # Pass-through detection (mirrors graph_tracer.py:476-488)
        if event.output_spec is not None:
            input_digests = {spec.digest for spec in node_data.input_specs if spec.digest is not None}
            if event.output_spec.digest in input_digests:
                # Pass-through: don't register as output or producer
                pass
            else:
                node_data.output_specs.append(self._record_io_spec(io_spec=event.output_spec))
                if event.output_spec.digest:
                    self._stuff_producer_map[event.output_spec.digest] = event.node_id

    def _handle_pipe_end_error(self, event: PipeEndErrorEvent) -> None:
        node_data = self._nodes.get(event.node_id)
        if node_data is None:
            log.warning(
                "A trace event names a node the trace never started, and was dropped",
                fields={"trace_event_type": type(event).__name__, "node_id": event.node_id},
            )
            return

        node_data.ended_at = event.ended_at
        node_data.status = NodeStatus.FAILED
        node_data.error = event.error
        node_data.error_stack = event.error_stack

    def _handle_pipe_end_skipped(self, event: PipeEndSkippedEvent) -> None:
        node_data = self._nodes.get(event.node_id)
        if node_data is None:
            self._drop_event_of_unstarted_node(event=event, output_spec=event.output_spec)
            return

        node_data.ended_at = event.ended_at
        node_data.status = NodeStatus.SKIPPED
        node_data.skip_reason = event.skip_reason

        # A lifted pipe with a PLURAL output still wrote a real empty-list Stuff (D4) — register
        # it so downstream DATA edges resolve (mirrors GraphTracer.on_pipe_end_skipped).
        if event.output_concept_data:
            concept_ref = f"{event.output_concept_data.get('domain_code', '')}.{event.output_concept_data.get('code', '')}"
            if concept_ref not in self._concept_registry:
                self._concept_registry[concept_ref] = event.output_concept_data
        if event.output_spec is not None:
            input_digests = {spec.digest for spec in node_data.input_specs if spec.digest is not None}
            if event.output_spec.digest not in input_digests:
                node_data.output_specs.append(self._record_io_spec(io_spec=event.output_spec))
                if event.output_spec.digest:
                    self._stuff_producer_map[event.output_spec.digest] = event.node_id

    def _handle_edge_event(self, event: EdgeEvent) -> None:
        # DATA, BATCH_ITEM, BATCH_AGGREGATE, PARALLEL_COMBINE and SELECTED_OUTCOME are regenerated
        # in pass 2 with full cross-worker visibility — skip to avoid duplicates.
        match event.edge_kind:
            case EdgeKind.CONTAINS | EdgeKind.CONTROL:
                edge = EdgeSpec(
                    edge_id=event.edge_id,
                    source=event.source_node_id,
                    target=event.target_node_id,
                    kind=event.edge_kind,
                    optional=event.optional,
                    label=event.label,
                    source_stuff_digest=event.source_stuff_digest,
                    target_stuff_digest=event.target_stuff_digest,
                )
                self._explicit_edges.append(edge)
            case EdgeKind.DATA | EdgeKind.BATCH_ITEM | EdgeKind.BATCH_AGGREGATE | EdgeKind.PARALLEL_COMBINE | EdgeKind.SELECTED_OUTCOME:
                pass  # Regenerated in pass 2

    def _handle_controller_output(self, event: ControllerOutputEvent) -> None:
        node_data = self._nodes.get(event.node_id)
        if node_data is None:
            self._drop_event_of_unstarted_node(event=event, output_spec=event.output_spec)
            return

        node_data.output_specs.append(self._record_io_spec(io_spec=event.output_spec))
        if event.output_spec.digest:
            self._stuff_producer_map[event.output_spec.digest] = event.node_id

    def _handle_usage_report(self, event: UsageReportEvent) -> None:
        """Fold one inference call into the total of the node it named.

        No node lookup here on purpose — see the class docstring: the node may not have
        started yet as far as this stream is concerned. Resolution happens in
        ``_attribute_usage``.
        """
        self._usage_by_reported_node.setdefault(event.node_id, []).append(event.tokens_usage)

    def _handle_execution_data(self, event: ExecutionDataEvent) -> None:
        node_data = self._nodes.get(event.node_id)
        if node_data is None:
            log.warning(
                "A trace event names a node the trace never started, and was dropped",
                fields={"trace_event_type": type(event).__name__, "node_id": event.node_id},
            )
            return
        node_data.execution_data.update(event.execution_data)

    def _handle_batch_item(self, event: BatchItemEvent) -> None:
        if event.list_stuff_code not in self._batch_item_map:
            self._batch_item_map[event.list_stuff_code] = (event.batch_controller_node_id, [])
        _existing_controller_id, item_list = self._batch_item_map[event.list_stuff_code]
        item_list.append((event.item_stuff_code, event.item_index))

    def _handle_batch_aggregate(self, event: BatchAggregateEvent) -> None:
        item_entries = self._batch_aggregate_map.setdefault(event.output_list_stuff_code, [])
        item_entries.append((event.item_stuff_code, event.item_index, event.batch_controller_node_id))

    def _handle_parallel_combine(self, event: ParallelCombineEvent) -> None:
        # branch_producer_node_ids already snapshotted at emit time
        self._parallel_combine_map[event.combined_stuff_code] = (
            event.parallel_controller_node_id,
            list(event.branch_producer_node_ids),
        )

    def _handle_condition_output_merge(self, event: ConditionOutputMergeEvent) -> None:
        self._condition_output_merges.append(event.merge)

    def _handle_condition_resolved(self, event: ConditionResolvedEvent) -> None:
        # No node lookup: the condition's start can come from another workflow, read later in the stream.
        self._condition_resolutions[event.node_id] = event.selected_outcome

    def _mark_canceled_nodes(self) -> None:
        """Mark any still-RUNNING nodes as CANCELED (mirrors graph_tracer.py:160-164)."""
        for node_data in self._nodes.values():
            if node_data.status == NodeStatus.RUNNING:
                node_data.status = NodeStatus.CANCELED
                node_data.ended_at = datetime.now(UTC)

    # ------------------------------------------------------------------
    # Pass 2 edge generation
    # ------------------------------------------------------------------

    def _make_edge_id(self) -> str:
        edge_id = f"{self._graph_id}:asm_edge_{self._edge_sequence}"
        self._edge_sequence += 1
        return edge_id

    def _get_generated_edges(self) -> list[EdgeSpec]:
        """Return all edges generated in Pass 2 (stored via _add_generated_edge)."""
        return self._generated_edges

    def _add_generated_edge(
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
        edge = EdgeSpec(
            edge_id=self._make_edge_id(),
            source=source_node_id,
            target=target_node_id,
            kind=edge_kind,
            optional=optional,
            label=label,
            source_stuff_digest=source_stuff_digest,
            target_stuff_digest=target_stuff_digest,
        )
        self._generated_edges.append(edge)

    def _is_optional_output_digest(self, *, producer_node_id: str, digest: str) -> bool:
        """Whether the producer registered this digest as a declared-optional (`?`) output.

        Node lookup here; the marker semantics live in the shared `output_digest_is_optional`.
        """
        producer_data = self._nodes.get(producer_node_id)
        if producer_data is None:
            return False
        return output_digest_is_optional(output_specs=producer_data.output_specs, digest=digest)

    def _generate_data_edges(self) -> None:
        """Generate DATA edges by correlating input digests with producer nodes.

        Mirrors GraphTracer._generate_data_edges() (graph_tracer.py:199-222).
        """
        for consumer_node_id, node_data in self._nodes.items():
            for input_spec in node_data.input_specs:
                if input_spec.digest is None:
                    continue
                producer_node_id = self._stuff_producer_map.get(input_spec.digest)
                if producer_node_id is None:
                    continue
                if producer_node_id == consumer_node_id:
                    continue
                self._add_generated_edge(
                    source_node_id=producer_node_id,
                    target_node_id=consumer_node_id,
                    edge_kind=EdgeKind.DATA,
                    label=input_spec.name,
                    optional=self._is_optional_output_digest(producer_node_id=producer_node_id, digest=input_spec.digest),
                )

    def _generate_batch_item_edges(self) -> None:
        """Generate BATCH_ITEM edges for batch fan-out.

        Mirrors GraphTracer._generate_batch_item_edges() (graph_tracer.py:224-267).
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
                    self._add_generated_edge(
                        source_node_id=source_node_id,
                        target_node_id=reader_node_id,
                        edge_kind=EdgeKind.BATCH_ITEM,
                        label=f"[{item_index}]",
                        source_stuff_digest=list_stuff_code,
                        target_stuff_digest=item_stuff_code,
                    )

    def _generate_batch_aggregate_edges(self) -> None:
        """Generate BATCH_AGGREGATE edges from item producers to output list.

        Mirrors GraphTracer._generate_batch_aggregate_edges() (graph_tracer.py:269-301).
        """
        for output_list_stuff_code, item_entries in self._batch_aggregate_map.items():
            for item_stuff_code, item_index, batch_controller_node_id in item_entries:
                target_node_id = batch_controller_node_id or self._stuff_producer_map.get(output_list_stuff_code)
                if not target_node_id:
                    continue

                item_producer_id = self._stuff_producer_map.get(item_stuff_code)
                if item_producer_id and item_producer_id != target_node_id:
                    self._add_generated_edge(
                        source_node_id=item_producer_id,
                        target_node_id=target_node_id,
                        edge_kind=EdgeKind.BATCH_AGGREGATE,
                        label=f"[{item_index}]",
                        source_stuff_digest=item_stuff_code,
                        target_stuff_digest=output_list_stuff_code,
                    )

    def _generate_parallel_combine_edges(self) -> None:
        """Generate PARALLEL_COMBINE edges from branch producers to controller.

        Mirrors GraphTracer._generate_parallel_combine_edges() (graph_tracer.py:303-321).
        """
        for combined_stuff_code, (parallel_controller_node_id, branch_entries) in self._parallel_combine_map.items():
            for branch_stuff_code, branch_producer_id in branch_entries:
                if branch_producer_id != parallel_controller_node_id:
                    self._add_generated_edge(
                        source_node_id=branch_producer_id,
                        target_node_id=parallel_controller_node_id,
                        edge_kind=EdgeKind.PARALLEL_COMBINE,
                        source_stuff_digest=branch_stuff_code,
                        target_stuff_digest=combined_stuff_code,
                    )

    def _generate_selected_outcome_edges(self) -> None:
        """Generate the SELECTED_OUTCOME edges from each resolved condition to the pipe it then started.

        Mirrors GraphTracer._generate_selected_outcome_edges(), through the same rule. The chosen pipe's start can come
        from a workflow other than the condition's, under a tracer that never saw the resolution, so the edge is derived
        here from both events rather than read from an edge event one tracer would have had to draw.
        """
        parent_by_node = {node_id: node_data.parent_node_id for node_id, node_data in self._nodes.items()}
        for edge in derive_selected_outcome_edges(resolutions=self._condition_resolutions, parent_by_node=parent_by_node):
            self._add_generated_edge(
                source_node_id=edge.condition_node_id,
                target_node_id=edge.outcome_node_id,
                edge_kind=EdgeKind.SELECTED_OUTCOME,
                label=edge.selected_outcome,
            )

    # ------------------------------------------------------------------
    # Pass 2 usage attribution
    # ------------------------------------------------------------------

    def _attribute_usage(self) -> None:
        """Resolve the accumulated usage against the node set, roll it up, and total it.

        Nothing is emitted at all when the stream reported no usage: every node keeps
        ``usage=None`` and so does the graph (``NodeUsageSpec`` invariant 1, the
        all-or-nothing half). As soon as one usage event was seen, EVERY node gets a
        spec — zeroed for controllers, PipeFunc, skipped and lifted pipes, which run no
        inference of their own and must not read as unmeasured.
        """
        if not self._usage_by_reported_node:
            return

        own_usages_by_node: dict[str, NodeUsages] = {node_id: [] for node_id in self._nodes}
        unattributed_usages: NodeUsages = []
        all_usages: NodeUsages = []
        for reported_node_id, usages in self._usage_by_reported_node.items():
            all_usages.extend(usages)
            own_usages = own_usages_by_node.get(reported_node_id)
            if own_usages is None:
                if reported_node_id != UNATTRIBUTED_NODE_ID:
                    log.warning("The usage of a node the trace never started was left unattributed", fields={"node_id": reported_node_id})
                    self.usages_by_never_started_node[reported_node_id] = usages
                unattributed_usages.extend(usages)
                continue
            own_usages.extend(usages)

        usage_specs = attribute_usage(
            own_usages_by_node=own_usages_by_node,
            parent_by_node={node_id: node_data.parent_node_id for node_id, node_data in self._nodes.items()},
        )
        for node_id, usage_spec in usage_specs.items():
            self._nodes[node_id].usage_spec = usage_spec

        # The run total counts every usage the stream reported, attributed or not — it is
        # what the cost report's own total must agree with.
        self._graph_usage = GraphUsageSpec(
            total=make_self_contained_spec(all_usages),
            unattributed=make_self_contained_spec(unattributed_usages),
        )
