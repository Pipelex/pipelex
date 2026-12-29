"""Graph tracer manager with singleton pattern for access from PipeAbstract without hub imports."""

from datetime import datetime
from typing import TYPE_CHECKING, Any

from pipelex import log
from pipelex.errors.problem import PipelexProblem
from pipelex.graph.condition_output_merge import ConditionOutputMerge
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graph_tracer_protocol import GraphTracerProtocol
from pipelex.graph.graphspec import GraphSpec, IOSpec, NodeKind
from pipelex.graph.stuff_io_spec import GraphValuesMeter
from pipelex.system.data_inclusion_config import DataInclusionConfig
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.singleton import ABCSingletonMeta, MetaSingleton
from pipelex.system.trace_context import TraceContext
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, ReadableAudio
from pipelex.tools.document_conversion.readable_pdf import ReadablePdf
from pipelex.tools.log.error_fields import error_fields
from pipelex.tracing.event_log_protocol import EventLogProtocol  # ruff: ignore[typing-only-first-party-import] - used in open_tracer signature

if TYPE_CHECKING:
    from pipelex.system.execution_chain import ExecutionAttempt


class GraphTracerManager(metaclass=ABCSingletonMeta):
    """Singleton manager for graph tracing supporting multiple concurrent pipeline runs.

    This provides a way to access graph tracers without importing from hub,
    avoiding circular dependency issues. Each pipeline run gets its own tracer
    indexed by graph_id (pipeline_run_id).
    """

    def __init__(self) -> None:
        self._tracers: dict[str, GraphTracer] = {}

    ############################################################
    # Singleton access
    ############################################################

    @classmethod
    def clear_instance(cls) -> None:
        """Clear the singleton instance from MetaSingleton registry."""
        MetaSingleton.clear_subclass_instances(GraphTracerManager)

    @classmethod
    def get_instance(cls) -> "GraphTracerManager | None":
        """Get the singleton instance from MetaSingleton registry.

        This provides a way to access the graph tracer manager without importing from hub,
        avoiding circular dependency issues.
        """
        return MetaSingleton.get_subclass_instance(GraphTracerManager)  # type: ignore[type-abstract]

    @classmethod
    def get_or_create_instance(cls) -> "GraphTracerManager":
        """Get the singleton instance, creating it if it doesn't exist.

        Returns:
            The singleton GraphTracerManager instance.
        """
        instance = cls.get_instance()
        if instance is None:
            instance = cls()
        return instance

    @classmethod
    def get_instance_tracer(cls, lookup_key: str) -> GraphTracerProtocol | None:
        """Get the graph tracer for a specific lookup key from the singleton instance.

        This provides a way to access the tracer without importing from hub,
        avoiding circular dependency issues.

        Args:
            lookup_key: The tracer lookup key (graph_id or tracer_key).

        Returns:
            The tracer for the given key, or None if not found.
        """
        instance = cls.get_instance()
        if instance is None:
            return None
        return instance.get_tracer(lookup_key)

    ############################################################
    # Private helpers
    ############################################################

    def _get_tracer(self, graph_id: str) -> GraphTracer | None:
        """Get the tracer for a specific graph_id.

        Args:
            graph_id: The graph/pipeline run identifier.

        Returns:
            The tracer if found, None otherwise.
        """
        return self._tracers.get(graph_id)

    ############################################################
    # Tracer lifecycle (per-run)
    ############################################################

    def open_tracer(
        self,
        graph_id: str,
        *,
        data_inclusion: DataInclusionConfig,
        pipeline_ref_domain: str | None = None,
        pipeline_ref_main_pipe: str | None = None,
        event_log: "EventLogProtocol | None" = None,
        workflow_id: str = "direct",
        attempt: int = 1,
        received_context: TraceContext | None = None,
        pipeline_run_id: str | None = None,
        tracer_key: str | None = None,
        store_writer_id: str | None = None,
        emit_graph_events: bool = True,
        emit_usage_events: bool = True,
        describe_pipe_io: bool = True,
        run_mode: PipeRunMode,
    ) -> TraceContext:
        """Create and initialize a new tracer for a pipeline run.

        Args:
            graph_id: Unique identifier for this pipeline run (used in node ID generation).
            data_inclusion: Configuration controlling which data formats to capture in IOSpec fields.
            pipeline_ref_domain: Optional domain name for the pipeline.
            pipeline_ref_main_pipe: Optional main pipe name.
            event_log: Optional event log for distributed tracing. When set,
                the tracer emits trace events as a side effect alongside in-memory accumulation.
            workflow_id: The id of the workflow whose code emits the events, the same in each of its attempts, or
                "direct" for single-process mode. It names the events' execution, so it must never be an id the
                engine changes from one attempt to the next.
            attempt: The attempt of that workflow its engine runs, counting from 1; 1 in single-process mode.
            received_context: The trace context a workflow received with its input, when it runs part of a run that
                another workflow dispatched to it, such as a batch item. The returned context continues it: the
                parent node, so that CONTAINS edges link back to the dispatching workflow's node, the parent path and
                the segment the dispatcher gave, so that every path the workflow stamps continues the one it was handed,
                and, when the dispatcher named the workflow's place, the received chain as the workflow's lineage.
                A received context naming no place, as the run's own workflow receives, leaves the lineage empty.
            pipeline_run_id: Pipeline run ID for event emission.
            tracer_key: Lookup key for the tracer in the manager's dict. Defaults to graph_id.
                In Temporal mode, use the workflow_id to avoid collisions when multiple
                workflows share the same graph_id on the same process.
            store_writer_id: The writer the run's events carry in the configured store, when the caller built that store
                with a writer of its own, so that the run reads back its own events by it (``TraceContext.store_writer_id``).
            emit_graph_events: Whether this run assembles a GraphSpec / emits graph events.
                Threaded into setup so the returned TraceContext is born with the correct flag
                (no post-hoc model_copy needed at the call site).
            emit_usage_events: Whether this run emits usage (cost) events. Threaded into setup
                so the returned TraceContext is born with the correct flag.
            describe_pipe_io: Whether the run builds the I/O artifacts describing its graphspec's
                data. Read by the run, never by the tracer, so it is stamped on the context here
                rather than threaded into setup.
            run_mode: Whether the run is live or a dry run: stamped on every trace event and on the returned
                TraceContext, and turned into the provenance mode of the generated GraphSpec. A workflow that opens
                a tracer of its own for part of a run passes the mode of the context it received.

        Returns:
            Initial TraceContext to pass through JobMetadata.
        """
        key = tracer_key or graph_id
        # Collision-proof pop-and-replace: a stale tracer under this key can only be the
        # leftover of a prior interrupted execution (e.g. a Temporal workflow evicted before
        # its finally-block close_tracer ran). Raising would let worker-local leak state
        # decide whether tracing setup succeeds — a replay-determinism breach (audit
        # finding M1). Delegate the eviction to close_tracer (the single teardown path).
        # The warning is gated on key membership, not on close_tracer's return value: that
        # value is ambiguous (None both when no tracer existed and when a costs-only tracer
        # legitimately tears down without a GraphSpec).
        if key in self._tracers:
            log.warning("A graph tracer left over by an interrupted execution was replaced", fields={"tracer_key": key})
            try:
                self.close_tracer(key)
            except Exception as stale_teardown_exc:  # ruff: ignore[blind-except]
                # Best-effort: the stale tracer's teardown runs graph assembly over arbitrary
                # half-built state from the interrupted execution — its failure must never
                # fail the fresh run's setup (that would be the M1 class again: worker-local
                # leak state deciding setup success). close_tracer pops before tearing down,
                # so the key is free either way.
                log.warning(
                    "The teardown of a stale graph tracer failed, and the tracer was replaced",
                    fields={"tracer_key": key, **error_fields(exc=stale_teardown_exc)},
                )

        tracer = GraphTracer()

        # The dispatching attempt hands a dispatched workflow its own chain beside the path prefix: that chain is the
        # lineage of every event the dispatched workflow writes. The run's own workflow was handed no place, and has none.
        lineage: list[ExecutionAttempt] = []
        if received_context is not None and received_context.child_segment is not None:
            lineage = list(received_context.chain)

        trace_context = tracer.setup(
            graph_id=graph_id,
            data_inclusion=data_inclusion,
            pipeline_ref_domain=pipeline_ref_domain,
            pipeline_ref_main_pipe=pipeline_ref_main_pipe,
            event_log=event_log,
            workflow_id=workflow_id,
            attempt=attempt,
            lineage=lineage,
            pipeline_run_id=pipeline_run_id,
            emit_graph_events=emit_graph_events,
            emit_usage_events=emit_usage_events,
            run_mode=run_mode,
        )
        # Set the tracer_key on the TraceContext so downstream lookups use the same key
        if tracer_key is not None:
            trace_context = trace_context.model_copy(update={"tracer_key": tracer_key})
        if store_writer_id is not None:
            trace_context = trace_context.model_copy(update={"store_writer_id": store_writer_id})
        if not describe_pipe_io:
            trace_context = trace_context.model_copy(update={"describe_pipe_io": False})
        if received_context is not None:
            trace_context = trace_context.model_copy(
                update={
                    "parent_node_id": received_context.parent_node_id,
                    "parent_path": received_context.parent_path,
                    "child_segment": received_context.child_segment,
                }
            )

        # Register only once setup has fully succeeded: a failure above must not leave
        # an unusable tracer entry in the process-wide manager.
        self._tracers[key] = tracer
        return trace_context

    def close_tracer(self, tracer_key: str) -> GraphSpec | None:
        """Finalize tracing for a specific pipeline run and return its GraphSpec.

        Args:
            tracer_key: The tracer lookup key (graph_id or workflow_id).

        Returns:
            The completed GraphSpec, or None if no tracer found for this key.
        """
        tracer = self._tracers.pop(tracer_key, None)
        if tracer is None:
            return None
        return tracer.teardown()

    def get_tracer(self, graph_id: str) -> GraphTracer | None:
        """Get the tracer for a specific graph_id.

        Args:
            graph_id: The graph/pipeline run identifier.

        Returns:
            The tracer if found, None otherwise.
        """
        return self._get_tracer(graph_id)

    def graph_values_of(self, *, lookup_key: str) -> GraphValuesMeter | None:
        """The meter of the values the run's graph records, or None when no tracer is open under `lookup_key`.

        Every site that records a value on a node passes it to `make_stuff_io_spec`, which admits the value to it before
        writing it out, so the graph's values are held together to the run's repetition limits as they are recorded.

        Args:
            lookup_key: The tracer lookup key, the trace context's `lookup_key`.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return None
        return tracer.graph_values

    @classmethod
    def graph_values_recorded_under(cls, *, trace_context: TraceContext | None) -> GraphValuesMeter | None:
        """The meter of the run's graph values when a node traced under `trace_context` writes its values out, else None.

        Values are written out when the run emits graph events and its graph includes the values (`stuff_json_content`).

        Args:
            trace_context: The trace context of the node recording values, None when the run is not traced.
        """
        if trace_context is None or not trace_context.emit_graph_events or not trace_context.data_inclusion.stuff_json_content:
            return None
        instance = cls.get_instance()
        if instance is None:
            return None
        return instance.graph_values_of(lookup_key=trace_context.lookup_key)

    ############################################################
    # Manager lifecycle
    ############################################################

    def setup(self) -> None:
        """Initialize the manager, clearing all existing tracers."""
        self._tracers.clear()

    def teardown(self) -> None:
        """Teardown all tracers and clear internal state."""
        # Teardown each active tracer
        for tracer in self._tracers.values():
            tracer.teardown()
        self._tracers.clear()

    ############################################################
    # Tracing events (routed to appropriate tracer)
    ############################################################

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
    ) -> tuple[str | None, TraceContext | None]:
        """Record the start of a pipe execution.

        Args:
            trace_context: Current trace context containing graph_id.
            pipe_code: The pipe code being executed.
            pipe_ref: The `domain.code` reference of the pipe, which names the run's entry pipe in every invocation
                path; None for a node that runs no pipe, such as a binding step.
            pipe_type: The pipe type (e.g., "PipeLLM", "PipeSequence").
            node_kind: The kind of node (controller, operator, etc.).
            started_at: When the pipe started executing.
            input_specs: Optional list of IOSpec describing the inputs consumed.
            pipe_data: Optional serialized pipe instance for the pipe registry.
            concept_data: Optional list of serialized concept dicts for the concept registry.
            description: Optional human-readable pipe description (mirrored onto NodeSpec).
            activity: The pipe's `activity`, the words a run view shows for it in place of its description (mirrored onto NodeSpec).
            action: The pipe's `action`, its task in the imperative, which a drawing of the method titles it with (mirrored onto NodeSpec).
            domain_code: Optional domain code of the pipe (mirrored onto NodeSpec).
            step_count: On a PipeSequence, the number of steps its author wrote.
            branch_count: On a PipeParallel, the number of its branches.

        Returns:
            Tuple of (node_id, child_trace_context) if tracing is active, (None, None) otherwise.
        """
        tracer = self._get_tracer(trace_context.lookup_key)
        if tracer is None:
            return None, None

        return tracer.on_pipe_start(
            trace_context=trace_context,
            pipe_code=pipe_code,
            pipe_ref=pipe_ref,
            pipe_type=pipe_type,
            node_kind=node_kind,
            started_at=started_at,
            input_specs=input_specs,
            pipe_data=pipe_data,
            concept_data=concept_data,
            description=description,
            activity=activity,
            action=action,
            domain_code=domain_code,
            step_count=step_count,
            branch_count=branch_count,
        )

    def on_pipe_end_success(
        self,
        *,
        lookup_key: str,
        node_id: str | None,
        ended_at: datetime,
        output_preview: str | None = None,
        metrics: dict[str, float] | None = None,
        output_spec: IOSpec | None = None,
        output_concept_data: dict[str, Any] | None = None,
    ) -> None:
        """Record successful completion of a pipe execution.

        Args:
            lookup_key: The tracer lookup key.
            node_id: The node ID returned from on_pipe_start.
            ended_at: When the pipe finished executing.
            output_preview: Optional truncated preview of the output.
            metrics: Optional metrics (e.g., token counts).
            output_spec: Optional IOSpec describing the output produced.
            output_concept_data: Optional serialized concept dict for the actual output concept.
        """
        if node_id is None:
            return

        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return

        tracer.on_pipe_end_success(
            node_id=node_id,
            ended_at=ended_at,
            output_preview=output_preview,
            metrics=metrics,
            output_spec=output_spec,
            output_concept_data=output_concept_data,
        )

    def register_execution_data(
        self,
        *,
        lookup_key: str,
        node_id: str | None,
        execution_data: dict[str, Any],
    ) -> None:
        """Register execution metadata for a node.

        Args:
            lookup_key: The tracer lookup key (graph_id or workflow_id).
            node_id: The node ID to attach execution data to.
            execution_data: Dictionary of execution metadata.
        """
        if node_id is None:
            return
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_execution_data(node_id=node_id, execution_data=execution_data)

    def register_file_conversion(
        self,
        *,
        lookup_key: str,
        node_id: str,
        input_name: str | None,
        format_key: str,
        readable_pdf: ReadablePdf,
    ) -> None:
        """Register that a step reads an Office file as its PDF, kept or made.

        Args:
            lookup_key: The tracer lookup key (graph_id or workflow_id).
            node_id: The node of the step that reads the document.
            input_name: The document's input path or prompt variable, None for a document no input names.
            format_key: The original's format, such as `docx`.
            readable_pdf: The PDF the step reads, and what made it.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_file_conversion(node_id=node_id, input_name=input_name, format_key=format_key, readable_pdf=readable_pdf)

    def register_audio_conversion(
        self,
        *,
        lookup_key: str,
        node_id: str,
        input_name: str | None,
        purpose: AudioConversionPurpose,
        readable_audio: ReadableAudio,
    ) -> None:
        """Register that a step reads or delivers a recording converted into another format, kept or made.

        Args:
            lookup_key: The tracer lookup key (graph_id or workflow_id).
            node_id: The node of the step that reads or delivers the recording.
            input_name: The recording's input, None for a speech step's output.
            purpose: Whether the recording was converted for the model that reads it, or is the speech the step delivers.
            readable_audio: The converted recording, and what made it.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_audio_conversion(node_id=node_id, input_name=input_name, purpose=purpose, readable_audio=readable_audio)

    def on_pipe_end_skipped(
        self,
        *,
        lookup_key: str,
        node_id: str | None,
        ended_at: datetime,
        skip_reason: str,
        output_spec: IOSpec | None = None,
        output_concept_data: dict[str, Any] | None = None,
    ) -> None:
        """Record that a pipe was lifted (skipped) because a plain input resolved absent.

        Args:
            lookup_key: The tracer lookup key.
            node_id: The node ID returned from on_pipe_start.
            ended_at: When the skip was decided.
            skip_reason: Human-readable reason (names the absent input).
            output_spec: The real output a lifted pipe still wrote (PLURAL outputs normalize
                to an empty list, D4) — registered in the producer map for DATA edges.
            output_concept_data: Optional serialized concept dict for that output's concept.
        """
        if node_id is None:
            return

        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return

        tracer.on_pipe_end_skipped(
            node_id=node_id,
            ended_at=ended_at,
            skip_reason=skip_reason,
            output_spec=output_spec,
            output_concept_data=output_concept_data,
        )

    def on_pipe_end_error(
        self,
        *,
        lookup_key: str,
        node_id: str | None,
        ended_at: datetime,
        problem: PipelexProblem,
        error_stack: str | None = None,
    ) -> None:
        """Record failed completion of a pipe execution.

        Args:
            lookup_key: The tracer lookup key.
            node_id: The node ID returned from on_pipe_start.
            ended_at: When the pipe failed.
            problem: The problem that ended the node, in the caller's view, located at the node's pipe.
            error_stack: Optional stack trace.
        """
        if node_id is None:
            return

        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return

        tracer.on_pipe_end_error(
            node_id=node_id,
            ended_at=ended_at,
            problem=problem,
            error_stack=error_stack,
        )

    def register_controller_output(
        self,
        *,
        lookup_key: str,
        node_id: str,
        output_spec: IOSpec,
    ) -> None:
        """Register an additional output for a controller node.

        Args:
            lookup_key: The tracer lookup key.
            node_id: The controller node ID.
            output_spec: The IOSpec describing the output.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_controller_output(
            node_id=node_id,
            output_spec=output_spec,
        )

    def register_batch_item_extraction(
        self,
        *,
        lookup_key: str,
        list_stuff_code: str,
        item_stuff_code: str,
        item_index: int,
        batch_controller_node_id: str | None = None,
    ) -> None:
        """Register that a list stuff produced an item stuff during batch iteration.

        Args:
            lookup_key: The tracer lookup key.
            list_stuff_code: The stuff_code of the input list.
            item_stuff_code: The stuff_code of the extracted item.
            item_index: The index of the item in the list.
            batch_controller_node_id: The node_id of the PipeBatch controller performing the fan-out.
                If provided, this will be used as the source node for BATCH_ITEM edges in controller-centric mode.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_batch_item_extraction(
            list_stuff_code=list_stuff_code,
            item_stuff_code=item_stuff_code,
            item_index=item_index,
            batch_controller_node_id=batch_controller_node_id,
        )

    def register_batch_aggregation(
        self,
        *,
        lookup_key: str,
        output_list_stuff_code: str,
        item_stuff_code: str,
        item_index: int,
        batch_controller_node_id: str | None = None,
    ) -> None:
        """Register that an item stuff will be aggregated into an output list.

        Args:
            lookup_key: The tracer lookup key.
            output_list_stuff_code: The stuff_code of the output list.
            item_stuff_code: The stuff_code of the branch's result, a list the output list joins included.
            item_index: The place, counted from 0, of the item that the branch ran for in the batched list.
            batch_controller_node_id: The node_id of the controller that will produce the output list: a PipeBatch, or a
                PipeCondition or a PipeSequence making a list of one item. If provided, this will be used as the target node for
                the item's BATCH_AGGREGATE edge.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_batch_aggregation(
            output_list_stuff_code=output_list_stuff_code,
            item_stuff_code=item_stuff_code,
            item_index=item_index,
            batch_controller_node_id=batch_controller_node_id,
        )

    def register_parallel_combine(
        self,
        *,
        lookup_key: str,
        combined_stuff_code: str,
        branch_stuff_codes: list[str],
        parallel_controller_node_id: str,
    ) -> None:
        """Register that branch outputs are combined into a single output in PipeParallel.

        Args:
            lookup_key: The tracer lookup key.
            combined_stuff_code: The stuff_code of the combined output.
            branch_stuff_codes: The stuff_codes of the individual branch outputs.
            parallel_controller_node_id: The node_id of the PipeParallel controller.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_parallel_combine(
            combined_stuff_code=combined_stuff_code,
            branch_stuff_codes=branch_stuff_codes,
            parallel_controller_node_id=parallel_controller_node_id,
        )

    def register_condition_output_merge(
        self,
        *,
        lookup_key: str,
        merge: ConditionOutputMerge,
    ) -> None:
        """Register that a dry-run condition's outcomes all produce the condition's output stuff.

        Args:
            lookup_key: The tracer lookup key.
            merge: The condition node, its output digest and the outcome digests merged onto it.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_condition_output_merge(merge=merge)

    def register_batch_fan_out(
        self,
        *,
        lookup_key: str,
        batch_node_id: str,
        item_count: int,
        branch_pipe_code: str,
        branch_pipe_ref: str,
        branch_pipe_type: str,
    ) -> None:
        """Register that a PipeBatch knows how many items it runs, before it starts any of them.

        Args:
            lookup_key: The tracer lookup key.
            batch_node_id: The PipeBatch's node ID.
            item_count: The number of items the batch runs.
            branch_pipe_code: The bare code of the pipe each item runs.
            branch_pipe_ref: The `domain.code` reference of the pipe each item runs.
            branch_pipe_type: The type of the pipe each item runs.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_batch_fan_out(
            batch_node_id=batch_node_id,
            item_count=item_count,
            branch_pipe_code=branch_pipe_code,
            branch_pipe_ref=branch_pipe_ref,
            branch_pipe_type=branch_pipe_type,
        )

    def register_condition_resolution(
        self,
        *,
        lookup_key: str,
        condition_node_id: str,
        rendered_value: str,
        selected_outcome: str | None,
    ) -> None:
        """Register that a live PipeCondition has chosen its outcome, before the chosen pipe starts.

        Args:
            lookup_key: The tracer lookup key.
            condition_node_id: The PipeCondition's node ID.
            rendered_value: The value the condition's expression rendered.
            selected_outcome: The outcome-map key the value matched, or None when the default outcome was taken.
        """
        tracer = self._get_tracer(lookup_key)
        if tracer is None:
            return
        tracer.register_condition_resolution(
            condition_node_id=condition_node_id,
            rendered_value=rendered_value,
            selected_outcome=selected_outcome,
        )
