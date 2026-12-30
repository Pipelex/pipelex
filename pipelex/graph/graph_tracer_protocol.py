from datetime import datetime
from typing import Any, Protocol

from typing_extensions import override

from pipelex.errors.problem import PipelexProblem
from pipelex.graph.condition_output_merge import ConditionOutputMerge
from pipelex.graph.graphspec import EdgeKind, GraphSpec, IOSpec, NodeKind
from pipelex.system.data_inclusion_config import DataInclusionConfig
from pipelex.system.exceptions import InvocationPathError
from pipelex.system.execution_chain import ExecutionAttempt
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.trace_context import TraceContext
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, ReadableAudio
from pipelex.tools.document_conversion.readable_pdf import ReadablePdf
from pipelex.tracing.event_log_protocol import EventLogProtocol  # ruff: ignore[typing-only-first-party-import] - used in setup signature


def invocation_path_of_start(*, trace_context: TraceContext, pipe_ref: str | None, node_kind: NodeKind) -> str | None:
    """The invocation path of a node started under `trace_context`, or None for a node that runs no pipe.

    Args:
        trace_context: The context the node starts under, carrying its parent's path and the segment its controller
            gave it.
        pipe_ref: The `domain.code` reference of the pipe the node runs, which names the run's entry pipe.
        node_kind: The node's kind: a binding step runs no pipe, so no invocation has its path.

    Raises:
        InvocationPathError: The node runs a pipe, and either no `pipe_ref` was given or the context cannot place it.
    """
    if not node_kind.is_invocation:
        return None
    if pipe_ref is None:
        msg = f"A {node_kind} node was started without the reference of the pipe it runs, so its invocation path cannot be derived."
        raise InvocationPathError(msg)
    return trace_context.invocation_path(pipe_ref=pipe_ref)


class GraphTracerProtocol(Protocol):
    """Protocol for building GraphSpec during pipe execution.

    Similar to PipelineTrackerProtocol but focused on execution tracing
    rather than data flow tracking.
    """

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
            data_inclusion: Configuration controlling which data formats to capture in IOSpec fields.
            pipeline_ref_domain: Optional domain name for the pipeline.
            pipeline_ref_main_pipe: Optional main pipe name.
            event_log: Optional event log for distributed tracing.
            workflow_id: The id of the workflow whose code emits the events, the same in each of its attempts, or
                "direct" for single-process mode. It names the events' execution.
            attempt: The attempt of that workflow its engine runs, counting from 1; 1 in single-process mode.
            lineage: The attempts the workflow was dispatched under, from the run's own down to the one that
                dispatched it; None or empty for the run's own workflow.
            pipeline_run_id: Pipeline run ID for event emission.
            emit_graph_events: Whether graph (node/edge) trace events should be emitted for this run.
                Stamped onto the returned TraceContext so it is born with the correct flag.
            emit_usage_events: Whether usage (cost) trace events should be emitted for this run.
                Stamped onto the returned TraceContext so it is born with the correct flag.
            run_mode: Whether the run is live or a dry run: stamped on every trace event and on the returned
                TraceContext, and turned into the provenance mode of the generated GraphSpec.

        Returns:
            Initial TraceContext to pass through JobMetadata.
        """
        ...

    def teardown(self) -> GraphSpec | None:
        """Finalize tracing and return the built GraphSpec.

        Returns:
            The completed GraphSpec, or None if tracing was disabled.
        """
        ...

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

        Args:
            trace_context: Current trace context from JobMetadata.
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
            Tuple of (node_id for this pipe, updated TraceContext for children).

        Tracing never fails a run, so a tracer raises nothing when it cannot derive the pipe's invocation path: it
        traces the pipe without one and logs the fault.
        """
        ...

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
        """Record successful completion of a pipe execution.

        Args:
            node_id: The node ID returned from on_pipe_start.
            ended_at: When the pipe finished executing.
            output_preview: Optional truncated preview of the output.
            metrics: Optional metrics (e.g., token counts).
            output_spec: Optional IOSpec describing the output produced.
            output_concept_data: Optional serialized concept dict for the actual output concept.
        """
        ...

    def on_pipe_end_error(
        self,
        node_id: str,
        *,
        ended_at: datetime,
        problem: PipelexProblem,
        error_stack: str | None = None,
    ) -> None:
        """Record failed completion of a pipe execution.

        Args:
            node_id: The node ID returned from on_pipe_start.
            ended_at: When the pipe failed.
            problem: The problem that ended the node, in the caller's view, located at the node's pipe.
            error_stack: Optional stack trace.
        """
        ...

    def on_pipe_end_skipped(
        self,
        node_id: str,
        *,
        ended_at: datetime,
        skip_reason: str,
        output_spec: IOSpec | None = None,
        output_concept_data: dict[str, Any] | None = None,
    ) -> None:
        """Record that a pipe was lifted (skipped) because a plain input resolved absent (D3).

        A skip is a successful outcome (the run continues; the pipe's output is a recorded
        absence), rendered as its own node state so "why did my workflow produce nothing?"
        is answerable from the graph.

        Args:
            node_id: The node ID returned from on_pipe_start.
            ended_at: When the skip was decided.
            skip_reason: Human-readable reason (names the absent input).
            output_spec: The real output a lifted pipe still wrote, when there is one — a
                PLURAL output normalizes to an empty list (D4) that downstream pipes consume,
                so it must register in the producer map for DATA edges. None for a singular
                output (a recorded absence has no payload).
            output_concept_data: Optional serialized concept dict for that output's concept.
        """
        ...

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
        """Add an edge between two nodes.

        Args:
            source_node_id: The source node ID.
            target_node_id: The target node ID.
            edge_kind: The type of edge.
            label: Optional label for the edge.
            source_stuff_digest: Optional stuff digest for the source (for batch edges).
            target_stuff_digest: Optional stuff digest for the target (for batch edges).
            optional: Marker for a data edge fed by a declared-optional (`?`) output.
        """
        ...

    def register_controller_output(
        self,
        *,
        node_id: str,
        output_spec: IOSpec,
    ) -> None:
        """Register an additional output for a controller node.

        This allows controllers like PipeParallel to explicitly register their
        branch outputs so that DATA edges flow from the controller to downstream consumers.

        Args:
            node_id: The controller node ID.
            output_spec: The IOSpec describing the output.
        """
        ...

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
            item_index: The place, counted from 0, of the item among those the batch reads, which leave out the gaps of a list
                read as `X[]`.
            batch_controller_node_id: The node_id of the PipeBatch controller performing the fan-out.
                If provided, this will be used as the source node for BATCH_ITEM edges in controller-centric mode.
        """
        ...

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
            item_index: The place, counted from 0, of the item that the branch ran for in the batched list. It is the index in the
                output list too, unless the batch joins the lists its branches give.
            batch_controller_node_id: The node_id of the controller that will produce the output list: a PipeBatch, or a
                PipeCondition or a PipeSequence making a list of one item. If provided, this will be used as the target node for
                the item's BATCH_AGGREGATE edge.
        """
        ...

    def register_parallel_combine(
        self,
        *,
        combined_stuff_code: str,
        branch_stuff_codes: list[str],
        parallel_controller_node_id: str,
    ) -> None:
        """Register that branch outputs are combined into a single output in PipeParallel.

        Creates PARALLEL_COMBINE edges from each branch output stuff node
        to the combined output stuff node.

        Args:
            combined_stuff_code: The stuff_code of the combined output.
            branch_stuff_codes: The stuff_codes of the individual branch outputs.
            parallel_controller_node_id: The node_id of the PipeParallel controller.
        """
        ...

    def register_condition_output_merge(
        self,
        *,
        merge: ConditionOutputMerge,
    ) -> None:
        """Register that a dry-run condition's outcomes all produce the condition's output stuff.

        The merge is applied once the graph is built: every merged digest moves onto the shared
        digest, so the condition's result is one stuff with a producer per outcome.

        Args:
            merge: The condition node, its output digest and the outcome digests merged onto it.
        """
        ...

    def register_batch_fan_out(
        self,
        *,
        batch_node_id: str,
        item_count: int,
        branch_pipe_code: str,
        branch_pipe_ref: str,
        branch_pipe_type: str,
    ) -> None:
        """Register that a PipeBatch knows how many items it runs, before it starts any of them.

        Args:
            batch_node_id: The PipeBatch's node ID.
            item_count: The number of items the batch runs.
            branch_pipe_code: The bare code of the pipe each item runs.
            branch_pipe_ref: The `domain.code` reference of the pipe each item runs.
            branch_pipe_type: The type of the pipe each item runs.
        """
        ...

    def register_condition_resolution(
        self,
        *,
        condition_node_id: str,
        rendered_value: str,
        selected_outcome: str | None,
    ) -> None:
        """Register that a live PipeCondition has chosen its outcome, before the chosen pipe starts.

        A graph builder derives the SELECTED_OUTCOME edge from this resolution and the start of the pipe it then runs
        under the condition's node (see `pipelex.graph.selected_outcome`).

        Args:
            condition_node_id: The PipeCondition's node ID.
            rendered_value: The value the condition's expression rendered.
            selected_outcome: The outcome-map key the value matched, or None when the default outcome was taken.
        """
        ...

    def register_execution_data(
        self,
        *,
        node_id: str,
        execution_data: dict[str, Any],
    ) -> None:
        """Register execution metadata for a node.

        Args:
            node_id: The node ID to attach execution data to.
            execution_data: Dictionary of execution metadata (rendered prompts, resolved models, etc.).
        """
        ...

    def register_file_conversion(
        self,
        *,
        node_id: str,
        input_name: str | None,
        format_key: str,
        readable_pdf: ReadablePdf,
    ) -> None:
        """Register that a step reads an Office file as its PDF, kept or made, before its model is called.

        Args:
            node_id: The node of the step that reads the document.
            input_name: The document's input path or prompt variable, None for a document no input names.
            format_key: The original's format, such as `docx`.
            readable_pdf: The PDF the step reads, and what made it.
        """
        ...

    def register_audio_conversion(
        self,
        *,
        node_id: str,
        input_name: str | None,
        purpose: AudioConversionPurpose,
        readable_audio: ReadableAudio,
    ) -> None:
        """Register that a step reads or delivers a recording converted into another format, kept or made.

        Args:
            node_id: The node of the step that reads or delivers the recording.
            input_name: The recording's input, None for a speech step's output.
            purpose: Whether the recording was converted for the model that reads it, or is the speech the step delivers.
            readable_audio: The converted recording, and what made it.
        """
        ...


class GraphTracerNoOp(GraphTracerProtocol):
    """No-operation implementation of GraphTracerProtocol.

    Use this when graph tracing is disabled.
    """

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
        return TraceContext(
            graph_id=graph_id,
            data_inclusion=data_inclusion,
            emit_graph_events=emit_graph_events,
            emit_usage_events=emit_usage_events,
            run_mode=run_mode,
            chain=[*(lineage or []), ExecutionAttempt(execution=workflow_id, attempt=attempt)],
        )

    @override
    def teardown(self) -> None:
        return None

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
        # The no-op tracer records nothing, so it derives no invocation path either: tracing never fails a run.
        node_id = trace_context.make_node_id()
        child_context = trace_context.copy_for_child(node_id, next_sequence=trace_context.node_sequence + 1, invocation_path=None)
        return node_id, child_context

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
        pass

    @override
    def register_execution_data(
        self,
        *,
        node_id: str,
        execution_data: dict[str, Any],
    ) -> None:
        pass

    @override
    def register_file_conversion(
        self,
        *,
        node_id: str,
        input_name: str | None,
        format_key: str,
        readable_pdf: ReadablePdf,
    ) -> None:
        pass

    @override
    def register_audio_conversion(
        self,
        *,
        node_id: str,
        input_name: str | None,
        purpose: AudioConversionPurpose,
        readable_audio: ReadableAudio,
    ) -> None:
        pass

    @override
    def on_pipe_end_error(
        self,
        node_id: str,
        *,
        ended_at: datetime,
        problem: PipelexProblem,
        error_stack: str | None = None,
    ) -> None:
        pass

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
        pass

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
        pass

    @override
    def register_controller_output(
        self,
        *,
        node_id: str,
        output_spec: IOSpec,
    ) -> None:
        pass

    @override
    def register_batch_item_extraction(
        self,
        *,
        list_stuff_code: str,
        item_stuff_code: str,
        item_index: int,
        batch_controller_node_id: str | None = None,
    ) -> None:
        pass

    @override
    def register_batch_aggregation(
        self,
        *,
        output_list_stuff_code: str,
        item_stuff_code: str,
        item_index: int,
        batch_controller_node_id: str | None = None,
    ) -> None:
        pass

    @override
    def register_parallel_combine(
        self,
        *,
        combined_stuff_code: str,
        branch_stuff_codes: list[str],
        parallel_controller_node_id: str,
    ) -> None:
        pass

    @override
    def register_condition_output_merge(
        self,
        *,
        merge: ConditionOutputMerge,
    ) -> None:
        pass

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
        pass

    @override
    def register_condition_resolution(
        self,
        *,
        condition_node_id: str,
        rendered_value: str,
        selected_outcome: str | None,
    ) -> None:
        pass
