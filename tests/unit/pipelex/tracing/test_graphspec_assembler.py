"""Tests for GraphSpecAssembler."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pipelex.graph.graphspec import EdgeKind, IOSpec, NodeKind, NodeStatus
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tracing.exceptions import TraceEventModeError
from pipelex.tracing.graphspec_assembler import GraphSpecAssembler
from pipelex.tracing.trace_events import (
    ConditionResolvedEvent,
    EdgeEvent,
    ParallelCombineEvent,
    PipeEndSkippedEvent,
    PipeEndSuccessEvent,
    PipeStartEvent,
    StuffDataEvent,
    TraceEvent,
)

# ---------------------------------------------------------------------------
# Shared test constants and helpers
# ---------------------------------------------------------------------------

_GRAPH_ID = "test_graph"
_PIPELINE_RUN_ID = "run_001"
_WF_A = "wf_a"
_WF_B = "wf_b"
_T0 = datetime(2025, 6, 15, 10, 0, 0, tzinfo=UTC)


def _time_at(seconds: int) -> datetime:
    """Create a timestamp offset from T0."""
    return _T0 + timedelta(seconds=seconds)


def _node_id(workflow_id: str, index: int) -> str:
    return f"{_GRAPH_ID}:{workflow_id}:node_{index}"


def _edge_id(workflow_id: str, index: int) -> str:
    return f"{_GRAPH_ID}:{workflow_id}:edge_{index}"


def _base(workflow_id: str, sequence: int, timestamp_offset: int = 0, run_mode: PipeRunMode = PipeRunMode.LIVE) -> dict[str, Any]:
    """Base fields for event construction."""
    return {
        "pipeline_run_id": _PIPELINE_RUN_ID,
        "workflow_id": workflow_id,
        "attempt": 1,
        "lineage": [],
        "path": None,
        "timestamp": _time_at(timestamp_offset or sequence),
        "sequence": sequence,
        "mode": run_mode,
    }


def _io_spec(name: str, digest: str) -> IOSpec:
    return IOSpec(name=name, digest=digest)


def _child_events(*, index: int, parent: str, input_digest: str | None, output_digest: str) -> list[TraceEvent]:
    """The step of number `index`: its start, the edge from its parent, and its end."""
    node_id = _node_id(_WF_A, index)
    return [
        PipeStartEvent(
            pipe_ref=None,
            **_base(_WF_A, 3 * index),
            node_id=node_id,
            parent_node_id=parent,
            pipe_code=f"step_{index}",
            pipe_type="PipeLLM",
            node_kind=NodeKind.OPERATOR,
            input_specs=[_io_spec("input_text", input_digest)] if input_digest else [],
        ),
        EdgeEvent(
            **_base(_WF_A, 3 * index + 1),
            edge_id=_edge_id(_WF_A, index),
            source_node_id=parent,
            target_node_id=node_id,
            edge_kind=EdgeKind.CONTAINS,
        ),
        PipeEndSuccessEvent(
            pipe_code=f"step_{index}",
            pipe_ref=None,
            pipe_type="PipeLLM",
            **_base(_WF_A, 3 * index + 2),
            node_id=node_id,
            ended_at=_time_at(3 * index + 2),
            output_spec=_io_spec("output_text", output_digest),
        ),
    ]


def _controller_start(*, pipe_type: str) -> PipeStartEvent:
    return PipeStartEvent(
        pipe_ref=None, **_base(_WF_A, 0), node_id=_node_id(_WF_A, 0), pipe_code="controller", pipe_type=pipe_type, node_kind=NodeKind.CONTROLLER
    )


def _controller_end(*, pipe_type: str) -> PipeEndSuccessEvent:
    return PipeEndSuccessEvent(
        pipe_code="controller", pipe_ref=None, pipe_type=pipe_type, **_base(_WF_A, 20), node_id=_node_id(_WF_A, 0), ended_at=_time_at(20)
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGraphSpecAssembler:
    """Tests for GraphSpecAssembler.assemble()."""

    @pytest.mark.parametrize(
        ("run_modes", "expected_message"),
        [
            ([], "No trace events to assemble graph 'test_graph' from"),
            ([PipeRunMode.LIVE, PipeRunMode.DRY], "The trace events of graph 'test_graph' mix run modes (dry, live)"),
        ],
        ids=["no_events", "mixed_modes"],
    )
    def test_events_stating_no_single_mode_are_refused(self, run_modes: list[PipeRunMode], expected_message: str) -> None:
        """A set of events that mixes modes holds more than one run, and an empty one states no mode: neither gets a graph."""
        events = [
            PipeStartEvent(
                pipe_ref=None,
                **_base(_WF_A, index_event, run_mode=run_mode),
                node_id=_node_id(_WF_A, index_event),
                pipe_code=f"pipe_{index_event}",
                pipe_type="PipeLLM",
                node_kind=NodeKind.OPERATOR,
            )
            for index_event, run_mode in enumerate(run_modes)
        ]
        with pytest.raises(TraceEventModeError) as exc_info:
            GraphSpecAssembler.assemble(events=events, graph_id=_GRAPH_ID)
        assert str(exc_info.value).startswith(expected_message)

    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    def test_the_graph_names_its_format_and_the_mode_its_events_state(self, run_mode: PipeRunMode) -> None:
        start_event = _controller_start(pipe_type="PipeSequence").model_copy(update={"mode": run_mode})

        result = GraphSpecAssembler.assemble(events=[start_event], graph_id=_GRAPH_ID)

        assert result.meta == {"format": "mthds", "mode": run_mode.value}

    def test_a_sequence_holds_its_steps_and_links_each_to_the_next(self) -> None:
        parent, *steps = [_node_id(_WF_A, index) for index in range(4)]

        result = GraphSpecAssembler.assemble(
            events=[
                _controller_start(pipe_type="PipeSequence"),
                *_child_events(index=1, parent=parent, input_digest=None, output_digest="digest_a"),
                *_child_events(index=2, parent=parent, input_digest="digest_a", output_digest="digest_b"),
                *_child_events(index=3, parent=parent, input_digest="digest_b", output_digest="digest_c"),
                _controller_end(pipe_type="PipeSequence"),
            ],
            graph_id=_GRAPH_ID,
        )

        assert {node.node_id: node.status for node in result.nodes} == dict.fromkeys([parent, *steps], NodeStatus.SUCCEEDED)
        assert sorted((edge.kind, edge.source, edge.target) for edge in result.edges) == sorted(
            [*((EdgeKind.CONTAINS, parent, step) for step in steps), (EdgeKind.DATA, steps[0], steps[1]), (EdgeKind.DATA, steps[1], steps[2])]
        )

    def test_each_branch_of_a_parallel_is_linked_to_its_controller(self) -> None:
        controller, *branches = [_node_id(_WF_A, index) for index in range(3)]
        digests = ["digest_branch_1", "digest_branch_2"]

        result = GraphSpecAssembler.assemble(
            events=[
                _controller_start(pipe_type="PipeParallel"),
                *_child_events(index=1, parent=controller, input_digest=None, output_digest=digests[0]),
                *_child_events(index=2, parent=controller, input_digest=None, output_digest=digests[1]),
                ParallelCombineEvent(
                    **_base(_WF_A, 9),
                    combined_stuff_code="digest_combined",
                    branch_stuff_codes=digests,
                    parallel_controller_node_id=controller,
                    branch_producer_node_ids=list(zip(digests, branches, strict=True)),
                ),
                _controller_end(pipe_type="PipeParallel"),
            ],
            graph_id=_GRAPH_ID,
        )

        combine_edges = [edge for edge in result.edges if edge.kind == EdgeKind.PARALLEL_COMBINE]
        assert sorted((edge.source, edge.target) for edge in combine_edges) == [(branch, controller) for branch in branches]

    def test_registry_source_payloads_survive_assembly(self) -> None:
        """PipeStartEvent and PipeEndSuccessEvent registry payloads are copied unchanged."""
        pipe_source = "/fake/sourceful_pipe.mthds"
        input_concept_source = "/fake/input_concepts.mthds"
        output_concept_source = "/fake/output_concepts.mthds"
        node_id = _node_id(_WF_A, 0)

        result = GraphSpecAssembler.assemble(
            events=[
                PipeStartEvent(
                    pipe_ref=None,
                    **_base(_WF_A, 0),
                    node_id=node_id,
                    pipe_code="sourceful_pipe",
                    pipe_type="PipeLLM",
                    node_kind=NodeKind.OPERATOR,
                    domain_code="sourceful",
                    pipe_data={
                        "code": "sourceful_pipe",
                        "domain_code": "sourceful",
                        "type": "PipeLLM",
                        "source": pipe_source,
                    },
                    concept_data=[
                        {
                            "code": "InputConcept",
                            "domain_code": "sourceful",
                            "source": input_concept_source,
                        }
                    ],
                ),
                PipeEndSuccessEvent(
                    pipe_code="test_pipe",
                    pipe_ref=None,
                    pipe_type="PipeFunc",
                    **_base(_WF_A, 1),
                    node_id=node_id,
                    ended_at=_time_at(1),
                    output_concept_data={
                        "code": "OutputConcept",
                        "domain_code": "sourceful",
                        "source": output_concept_source,
                    },
                ),
            ],
            graph_id=_GRAPH_ID,
        )

        assert result.pipe_registry["sourceful.sourceful_pipe"]["source"] == pipe_source
        assert result.concept_registry["sourceful.InputConcept"]["source"] == input_concept_source
        assert result.concept_registry["sourceful.OutputConcept"]["source"] == output_concept_source

    def test_an_output_value_is_kept_when_the_start_of_its_node_is_missing(self) -> None:
        """The steps reading the value name it by its digest, so the event that carries it counts even without its node."""
        consumer_node = _node_id(_WF_A, 1)
        output_data = {"text": "a report"}
        end_event = PipeEndSuccessEvent(
            pipe_code="producer",
            pipe_ref=None,
            pipe_type="PipeLLM",
            **_base(_WF_A, 1),
            node_id=_node_id(_WF_A, 0),
            ended_at=_time_at(1),
            output_spec=IOSpec(name="report", digest="stuff-report", data=output_data),
        )
        consumer_start_event = PipeStartEvent(
            pipe_ref=None,
            **_base(_WF_A, 2),
            node_id=consumer_node,
            pipe_code="consumer",
            pipe_type="PipeLLM",
            node_kind=NodeKind.OPERATOR,
            input_specs=[_io_spec("report", "stuff-report")],
        )

        graph_spec = GraphSpecAssembler.assemble(events=[end_event, consumer_start_event], graph_id=_GRAPH_ID)

        assert [node.node_id for node in graph_spec.nodes] == [consumer_node]
        assert graph_spec.stuff_data == {"stuff-report": output_data}

    def test_skipped_plural_output_still_produces_data_edge(self) -> None:
        """A PipeEndSkippedEvent carrying the lifted pipe's real empty-list output spec (D4)
        registers the digest in the producer map, so the downstream DATA edge resolves —
        mirroring GraphTracer.on_pipe_end_skipped.
        """
        producer_node = _node_id(_WF_A, 0)
        consumer_node = _node_id(_WF_A, 1)

        result = GraphSpecAssembler.assemble(
            events=[
                PipeStartEvent(
                    pipe_ref=None,
                    **_base(_WF_A, 0),
                    node_id=producer_node,
                    pipe_code="lifted_plural_pipe",
                    pipe_type="PipeFunc",
                    node_kind=NodeKind.OPERATOR,
                ),
                PipeEndSkippedEvent(
                    pipe_code="test_pipe",
                    pipe_ref=None,
                    pipe_type="PipeFunc",
                    **_base(_WF_A, 1),
                    node_id=producer_node,
                    ended_at=_time_at(1),
                    skip_reason="skipped because input 'source' is absent",
                    output_spec=_io_spec("items", "stuff-empty-list"),
                ),
                PipeStartEvent(
                    pipe_ref=None,
                    **_base(_WF_A, 2),
                    node_id=consumer_node,
                    pipe_code="items_consumer",
                    pipe_type="PipeFunc",
                    node_kind=NodeKind.OPERATOR,
                    input_specs=[_io_spec("items", "stuff-empty-list")],
                ),
                PipeEndSuccessEvent(
                    pipe_code="test_pipe",
                    pipe_ref=None,
                    pipe_type="PipeFunc",
                    **_base(_WF_A, 3),
                    node_id=consumer_node,
                    ended_at=_time_at(3),
                ),
            ],
            graph_id=_GRAPH_ID,
        )

        skipped_node = next(node for node in result.nodes if node.node_id == producer_node)
        assert skipped_node.status == NodeStatus.SKIPPED
        assert skipped_node.skip_reason == "skipped because input 'source' is absent"
        assert [output.digest for output in skipped_node.node_io.outputs] == ["stuff-empty-list"]
        data_edges = [edge for edge in result.edges if edge.kind == EdgeKind.DATA]
        assert len(data_edges) == 1
        assert data_edges[0].source == producer_node
        assert data_edges[0].target == consumer_node

    def test_condition_selected_outcome(self) -> None:
        """The SELECTED_OUTCOME edge is derived from the condition's resolution and the start of the pipe it chose.

        The chosen pipe starts in another workflow than the condition, whose events sort first, as a dispatched sub-pipe
        does in a distributed run; an edge event of the same kind a tracer drew is regenerated, never duplicated.
        """
        condition = _node_id(_WF_B, 0)
        outcome = _node_id(_WF_A, 0)

        events = [
            PipeStartEvent(
                pipe_ref=None,
                **_base(_WF_A, 0),
                node_id=outcome,
                parent_node_id=condition,
                pipe_code="branch_true",
                pipe_type="PipeLLM",
                node_kind=NodeKind.OPERATOR,
            ),
            EdgeEvent(
                **_base(_WF_A, 1),
                edge_id=_edge_id(_WF_A, 0),
                source_node_id=condition,
                target_node_id=outcome,
                edge_kind=EdgeKind.CONTAINS,
            ),
            PipeEndSuccessEvent(
                pipe_code="test_pipe",
                pipe_ref=None,
                pipe_type="PipeFunc",
                **_base(_WF_A, 2),
                node_id=outcome,
                ended_at=_time_at(4),
            ),
            PipeStartEvent(
                pipe_ref=None,
                **_base(_WF_B, 0),
                node_id=condition,
                pipe_code="check",
                pipe_type="PipeCondition",
                node_kind=NodeKind.CONTROLLER,
            ),
            ConditionResolvedEvent(
                **_base(_WF_B, 1),
                node_id=condition,
                rendered_value="true",
                selected_outcome="true",
            ),
            EdgeEvent(
                **_base(_WF_B, 2),
                edge_id=_edge_id(_WF_B, 0),
                source_node_id=condition,
                target_node_id=outcome,
                edge_kind=EdgeKind.SELECTED_OUTCOME,
                label="true",
            ),
            PipeEndSuccessEvent(
                pipe_code="test_pipe",
                pipe_ref=None,
                pipe_type="PipeFunc",
                **_base(_WF_B, 3),
                node_id=condition,
                ended_at=_time_at(5),
            ),
        ]

        result = GraphSpecAssembler.assemble(events=events, graph_id=_GRAPH_ID)

        selected_edges = [edge for edge in result.edges if edge.kind == EdgeKind.SELECTED_OUTCOME]
        assert [(edge.source, edge.target, edge.label) for edge in selected_edges] == [(condition, outcome, "true")]

    def test_a_resolution_of_a_condition_absent_from_the_graph_draws_no_edge(self) -> None:
        """A resolution whose condition node no event started draws no SELECTED_OUTCOME edge from a node the graph lacks."""
        absent_condition = _node_id(_WF_B, 0)
        outcome = _node_id(_WF_A, 0)

        events = [
            PipeStartEvent(
                pipe_ref=None,
                **_base(_WF_A, 0),
                node_id=outcome,
                parent_node_id=absent_condition,
                pipe_code="branch_true",
                pipe_type="PipeLLM",
                node_kind=NodeKind.OPERATOR,
            ),
            PipeEndSuccessEvent(
                pipe_code="test_pipe",
                pipe_ref=None,
                pipe_type="PipeFunc",
                **_base(_WF_A, 1),
                node_id=outcome,
                ended_at=_time_at(4),
            ),
            ConditionResolvedEvent(
                **_base(_WF_B, 0),
                node_id=absent_condition,
                rendered_value="true",
                selected_outcome="true",
            ),
        ]

        result = GraphSpecAssembler.assemble(events=events, graph_id=_GRAPH_ID)

        assert [node.node_id for node in result.nodes] == [outcome]
        assert [edge for edge in result.edges if edge.kind == EdgeKind.SELECTED_OUTCOME] == []

    @pytest.mark.parametrize(
        ("producer_workflow", "consumer_workflow"),
        [pytest.param(_WF_B, _WF_A, id="consumer_read_first"), pytest.param(_WF_A, _WF_B, id="producer_read_first")],
    )
    def test_cross_workflow_producer_map(self, producer_workflow: str, consumer_workflow: str) -> None:
        """A value produced in one workflow and read in another is one DATA edge, whichever workflow's events come first.

        The events are read workflow by workflow, in alphabetical order. The producer map is complete after pass 1, so a
        consumer read before its producer still gets its edge in pass 2.
        """
        consumer = _node_id(consumer_workflow, 0)
        producer = _node_id(producer_workflow, 0)

        consumer_events: list[TraceEvent] = [
            PipeStartEvent(
                pipe_ref=None,
                **_base(consumer_workflow, 0),
                node_id=consumer,
                pipe_code="consumer_pipe",
                pipe_type="PipeLLM",
                node_kind=NodeKind.OPERATOR,
                input_specs=[_io_spec("input", "digest_x")],
            ),
            PipeEndSuccessEvent(
                pipe_code="test_pipe",
                pipe_ref=None,
                pipe_type="PipeFunc",
                **_base(consumer_workflow, 1),
                node_id=consumer,
                ended_at=_time_at(5),
            ),
        ]
        producer_events: list[TraceEvent] = [
            PipeStartEvent(
                pipe_ref=None,
                **_base(producer_workflow, 0),
                node_id=producer,
                pipe_code="producer_pipe",
                pipe_type="PipeLLM",
                node_kind=NodeKind.OPERATOR,
            ),
            PipeEndSuccessEvent(
                pipe_code="test_pipe",
                pipe_ref=None,
                pipe_type="PipeFunc",
                **_base(producer_workflow, 1),
                node_id=producer,
                ended_at=_time_at(3),
                output_spec=_io_spec("output", "digest_x"),
            ),
        ]
        events = sorted([*consumer_events, *producer_events], key=lambda event: (event.workflow_id, event.sequence))

        result = GraphSpecAssembler.assemble(events=events, graph_id=_GRAPH_ID)

        assert len(result.nodes) == 2
        data_edges = [edge for edge in result.edges if edge.kind == EdgeKind.DATA]
        assert len(data_edges) == 1
        assert data_edges[0].source == producer
        assert data_edges[0].target == consumer

    @pytest.mark.parametrize(
        ("metadata", "expected_description", "expected_domain_code"),
        [
            pytest.param(
                {"description": "Summarize the input document.", "domain_code": "summarization"},
                "Summarize the input document.",
                "summarization",
                id="given",
            ),
            pytest.param({}, None, None, id="omitted"),
        ],
    )
    def test_pipe_start_description_and_domain_code_propagate_to_node_spec(
        self, metadata: dict[str, Any], expected_description: str | None, expected_domain_code: str | None
    ) -> None:
        node = _node_id(_WF_A, 0)
        events = [
            PipeStartEvent(
                pipe_ref=None,
                **_base(_WF_A, 0),
                node_id=node,
                pipe_code="summarize",
                pipe_type="PipeLLM",
                node_kind=NodeKind.OPERATOR,
                **metadata,
            ),
            PipeEndSuccessEvent(
                pipe_code="test_pipe",
                pipe_ref=None,
                pipe_type="PipeFunc",
                **_base(_WF_A, 1),
                node_id=node,
                ended_at=_time_at(1),
            ),
        ]

        result = GraphSpecAssembler.assemble(events=events, graph_id=_GRAPH_ID)

        assert len(result.nodes) == 1
        assembled_node = result.nodes[0]
        assert assembled_node.description == expected_description
        assert assembled_node.domain_code == expected_domain_code

    @pytest.mark.parametrize("is_stored_with_gaps", [True, False])
    def test_a_list_keeps_its_gaps_whichever_copy_was_stored_beside_its_event(self, is_stored_with_gaps: bool) -> None:
        """A pipe reading a list as `X[]` records the items that exist, under the digest of the list with its gaps."""
        gap = {"_absent": True, "variable_name": "pages", "kind": "declared_absent", "reason": "Nothing to keep."}
        with_gaps: dict[str, Any] = {"items": [{"text": "one"}, gap]}
        without_gaps: dict[str, Any] = {"items": [{"text": "one"}]}
        in_event, beside_event = (without_gaps, with_gaps) if is_stored_with_gaps else (with_gaps, without_gaps)
        start_event = PipeStartEvent(
            pipe_ref=None,
            **_base(_WF_A, 0),
            node_id=_node_id(_WF_A, 0),
            pipe_code="read_pages",
            pipe_type="PipeFunc",
            node_kind=NodeKind.OPERATOR,
            input_specs=[IOSpec(name="pages", digest="d_pages", data=in_event)],
        )

        graph = GraphSpecAssembler.assemble(
            events=[start_event, StuffDataEvent.make_beside(event=start_event, rank=0, stuff_data={"d_pages": beside_event})], graph_id=_GRAPH_ID
        )

        assert graph.stuff_data == {"d_pages": with_gaps}
