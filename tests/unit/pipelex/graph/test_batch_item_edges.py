"""The BATCH_ITEM edges of a graph, drawn from a batch to every node reading one of its items, in both graph builders."""

from datetime import UTC, datetime

from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import EdgeKind, GraphSpec, IOSpec, NodeKind
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.trace_context import TraceContext
from pipelex.tracing.graphspec_assembler import GraphSpecAssembler
from pipelex.tracing.in_memory_event_log import InMemoryEventLog

from .conftest import make_defaulted_data_inclusion_config

GRAPH_ID = "batch-item-edges"
RUN_ID = "run-batch-item-edges"
STARTED_AT = datetime(2026, 1, 15, 10, 30, 0, tzinfo=UTC)


def _start(
    tracer: GraphTracer, *, context: TraceContext, segment: str | None, pipe_code: str, node_kind: NodeKind, input_digests: list[str]
) -> tuple[str, TraceContext]:
    return tracer.on_pipe_start(
        trace_context=context if segment is None else context.with_child_segment(segment=segment),
        pipe_code=pipe_code,
        pipe_ref=f"tests.{pipe_code}",
        pipe_type="PipeBatch" if node_kind is NodeKind.CONTROLLER else "PipeCompose",
        node_kind=node_kind,
        started_at=STARTED_AT,
        input_specs=[IOSpec(name=f"input_{index}", concept="Text", digest=digest) for index, digest in enumerate(input_digests)],
    )


def _batch_item_edges(graph_spec: GraphSpec) -> list[tuple[str, str, str | None, str | None, str | None]]:
    return [
        (edge.source, edge.target, edge.label, edge.source_stuff_digest, edge.target_stuff_digest)
        for edge in graph_spec.edges
        if edge.kind is EdgeKind.BATCH_ITEM
    ]


class TestBatchItemEdges:
    def test_each_item_is_linked_to_its_readers_in_node_order(self) -> None:
        """An item read by a branch and by the branch's own step has an edge to each, one read twice by a node has one
        edge to it, one nobody reads has none, and the batch has none to itself.
        """
        event_log = InMemoryEventLog()
        tracer = GraphTracer()
        root_context = tracer.setup(
            graph_id=GRAPH_ID,
            data_inclusion=make_defaulted_data_inclusion_config(),
            event_log=event_log,
            workflow_id="wf_batch",
            pipeline_run_id=RUN_ID,
            run_mode=PipeRunMode.LIVE,
        )
        # The batch reads its list and, as another input, the value its third item holds.
        batch_id, batch_context = _start(
            tracer,
            context=root_context,
            segment=None,
            pipe_code="read_all",
            node_kind=NodeKind.CONTROLLER,
            input_digests=["pages", "pages-branch-2"],
        )
        for item_index in range(4):
            tracer.register_batch_item_extraction(
                list_stuff_code="pages", item_stuff_code=f"pages-branch-{item_index}", item_index=item_index, batch_controller_node_id=batch_id
            )
        branch_ids: list[str] = []
        step_ids: list[str] = []
        # The branches start in another order than their items', and the last item starts none.
        for item_index in (1, 0, 2):
            item_digest = f"pages-branch-{item_index}"
            branch_id, branch_context = _start(
                tracer,
                context=batch_context,
                segment=f"item_{item_index + 1}",
                pipe_code="read_one",
                node_kind=NodeKind.CONTROLLER,
                input_digests=[item_digest],
            )
            step_id, _ = _start(
                tracer,
                context=branch_context,
                segment="step_1",
                pipe_code="compare",
                node_kind=NodeKind.OPERATOR,
                input_digests=["question", item_digest, item_digest],
            )
            tracer.on_pipe_end_success(node_id=step_id, ended_at=STARTED_AT, output_spec=IOSpec(name="note", digest=f"note-{item_index}"))
            tracer.on_pipe_end_success(node_id=branch_id, ended_at=STARTED_AT, output_spec=IOSpec(name="note", digest=f"note-{item_index}"))
            branch_ids.append(branch_id)
            step_ids.append(step_id)
        # A step after the batch reads its second item again.
        reader_id, _ = _start(
            tracer, context=root_context, segment=None, pipe_code="read_again", node_kind=NodeKind.OPERATOR, input_digests=["pages-branch-1"]
        )
        traced_graph = tracer.teardown()
        assembled_graph = GraphSpecAssembler.assemble(events=event_log.read_events(RUN_ID), graph_id=GRAPH_ID)

        expected_edges = [
            (batch_id, target_id, f"[{item_index}]", "pages", f"pages-branch-{item_index}")
            for item_index, target_ids in enumerate(
                [
                    [branch_ids[1], step_ids[1]],
                    [branch_ids[0], step_ids[0], reader_id],
                    [branch_ids[2], step_ids[2]],
                ]
            )
            for target_id in target_ids
        ]
        assert traced_graph is not None
        assert _batch_item_edges(traced_graph) == expected_edges
        assert _batch_item_edges(assembled_graph) == expected_edges

    def test_a_batch_naming_no_controller_is_linked_from_the_first_reader_of_its_list(self) -> None:
        event_log = InMemoryEventLog()
        tracer = GraphTracer()
        context = tracer.setup(
            graph_id=GRAPH_ID,
            data_inclusion=make_defaulted_data_inclusion_config(),
            event_log=event_log,
            workflow_id="wf_batch",
            pipeline_run_id=RUN_ID,
            run_mode=PipeRunMode.LIVE,
        )
        first_reader_id, _ = _start(
            tracer, context=context, segment=None, pipe_code="read_all", node_kind=NodeKind.OPERATOR, input_digests=["question", "pages"]
        )
        _start(tracer, context=context, segment=None, pipe_code="count_all", node_kind=NodeKind.OPERATOR, input_digests=["pages"])
        item_reader_id, _ = _start(
            tracer, context=context, segment=None, pipe_code="read_one", node_kind=NodeKind.OPERATOR, input_digests=["pages-branch-0"]
        )
        tracer.register_batch_item_extraction(list_stuff_code="pages", item_stuff_code="pages-branch-0", item_index=0)
        # A list no node reads has no edge source, so its item is linked to nothing.
        tracer.register_batch_item_extraction(list_stuff_code="unread", item_stuff_code="pages-branch-0", item_index=0)

        traced_graph = tracer.teardown()
        assembled_graph = GraphSpecAssembler.assemble(events=event_log.read_events(RUN_ID), graph_id=GRAPH_ID)

        expected_edges = [(first_reader_id, item_reader_id, "[0]", "pages", "pages-branch-0")]
        assert traced_graph is not None
        assert _batch_item_edges(traced_graph) == expected_edges
        assert _batch_item_edges(assembled_graph) == expected_edges
