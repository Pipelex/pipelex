"""Unit tests for the values a run's graph records: each one once, in `GraphSpec.stuff_data`, referred to by digest."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from pipelex.config import get_config
from pipelex.graph.condition_output_merge import ConditionOutputMerge, apply_condition_output_merges
from pipelex.graph.graph_analysis import GraphAnalysis
from pipelex.graph.graph_factory import generate_graph_outputs
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import GraphSpec, IOData, IOSpec, NodeIOSpec, NodeKind, NodeSpec, NodeStatus, lift_io_data
from pipelex.graph.mermaidflow.mermaidflow_utils import make_stuff_id
from pipelex.graph.mermaidflow.stuff_collector import collect_stuff_data
from pipelex.graph.reactflow.reactflow_html import generate_reactflow_html
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from tests.helpers.recording_work_policy import recording_work_policy
from tests.unit.pipelex.graph.conftest import make_defaulted_data_inclusion_config

_CREATED_AT = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
_REPORT: dict[str, Any] = {"title": "A report", "sections": ["one", "two", "three"]}


def _node(*, node_id: str, inputs: list[IOSpec] | None = None, outputs: list[IOSpec] | None = None) -> NodeSpec:
    return NodeSpec(
        node_id=node_id,
        kind=NodeKind.OPERATOR,
        pipe_code=node_id,
        status=NodeStatus.SUCCEEDED,
        node_io=NodeIOSpec(inputs=inputs or [], outputs=outputs or []),
    )


def _graph(*, nodes: list[NodeSpec], stuff_data: dict[str, IOData] | None = None) -> GraphSpec:
    return GraphSpec(graph_id="values_test", created_at=_CREATED_AT, nodes=nodes, stuff_data=stuff_data or {})


class TestGraphValues:
    PAGE_GRAPH_START: ClassVar[str] = '<script type="application/json" id="pipelex-graphspec">'

    def test_moves_a_new_value_into_the_table(self) -> None:
        stuff_data: dict[str, IOData] = {}
        lifted = lift_io_data(io_spec=IOSpec(name="report", digest="d_report", data=_REPORT), stuff_data=stuff_data)

        assert lifted.data is None
        assert lifted.digest == "d_report"
        assert stuff_data == {"d_report": _REPORT}

    def test_keeps_the_last_value_written_to_a_digest(self) -> None:
        """A dry-run condition's outcomes write its one stuff in turn, and the condition's own output comes last."""
        stuff_data: dict[str, IOData] = {"d_report": _REPORT}
        lifted = lift_io_data(io_spec=IOSpec(name="report", digest="d_report", data={"title": "the returned value"}), stuff_data=stuff_data)

        assert lifted.data is None
        assert stuff_data == {"d_report": {"title": "the returned value"}}

    @pytest.mark.parametrize("is_recorded_with_gaps_first", [True, False])
    def test_keeps_the_list_with_its_gaps_whichever_copy_came_last(self, *, is_recorded_with_gaps_first: bool) -> None:
        """A pipe reading a list as `X[]` is handed the items that exist, under the digest of the list it was made from."""
        gap = {"_absent": True, "variable_name": "pages", "kind": "declared_absent", "reason": "Nothing to keep."}
        with_gaps: dict[str, Any] = {"items": [{"text": "one"}, gap]}
        without_gaps: dict[str, Any] = {"items": [{"text": "one"}]}
        stuff_data: dict[str, IOData] = {}

        for data in [with_gaps, without_gaps] if is_recorded_with_gaps_first else [without_gaps, with_gaps]:
            lift_io_data(io_spec=IOSpec(name="pages", digest="d_pages", data=data), stuff_data=stuff_data)

        assert stuff_data == {"d_pages": with_gaps}

    def test_keeps_the_last_list_when_it_is_another_one(self) -> None:
        """A dry run writes a condition's list from each of its outcomes in turn, and the condition returns the last."""
        gap = {"_absent": True, "variable_name": "pages", "kind": "declared_absent", "reason": "Nothing to keep."}
        returned: dict[str, Any] = {"items": [{"text": "two"}, {"text": "three"}]}
        stuff_data: dict[str, IOData] = {}

        for data in [{"items": [{"text": "one"}, gap]}, returned]:
            lift_io_data(io_spec=IOSpec(name="pages", digest="d_pages", data=data), stuff_data=stuff_data)

        assert stuff_data == {"d_pages": returned}

    def test_returns_an_item_without_data_unchanged(self) -> None:
        stuff_data: dict[str, IOData] = {}
        item = IOSpec(name="report", digest="d_report")

        assert lift_io_data(io_spec=item, stuff_data=stuff_data) is item
        assert stuff_data == {}

    def test_drops_the_data_of_an_item_with_no_digest(self) -> None:
        stuff_data: dict[str, IOData] = {}
        lifted = lift_io_data(io_spec=IOSpec(name="report", data="text"), stuff_data=stuff_data)

        assert lifted.data is None
        assert stuff_data == {}

    def test_refuses_a_node_item_carrying_its_own_data(self) -> None:
        with pytest.raises(ValidationError, match="records each value once"):
            _graph(nodes=[_node(node_id="write", outputs=[IOSpec(name="report", digest="d_report", data=_REPORT)])])

    def test_round_trips_the_values_through_json(self) -> None:
        graph = _graph(nodes=[_node(node_id="write", outputs=[IOSpec(name="report", digest="d_report")])], stuff_data={"d_report": _REPORT})

        assert GraphSpec.model_validate_json(graph.to_json()).stuff_data == {"d_report": _REPORT}

    @pytest.mark.asyncio
    async def test_the_graph_files_ask_the_work_policy_about_their_indentation(self) -> None:
        """A refused length leaves the same graph without indentation; one that passes leaves the file as it is without a policy."""
        survey: IOData = {"title": "Relevé du port", "sections": [["north", "south"]]}
        graph = _graph(nodes=[_node(node_id="write", outputs=[IOSpec(name="report", digest="d_report")])], stuff_data={"d_report": survey})
        graph_config = get_config().interpreter.pipeline_execution.graph

        for limits, is_indented in (({}, True), ({WorkPlace.STRUCTURED_TEXT: 1}, False)):
            with recording_work_policy(limits=limits) as policy:
                outputs = await generate_graph_outputs(graph, graph_config=graph_config)
            assert len(policy.amounts_at(place=WorkPlace.STRUCTURED_TEXT, measure=WorkMeasure.CHARACTERS)) == 2
            assert outputs.graphspec_json is not None
            assert outputs.reactflow_html is not None
            page_graph = outputs.reactflow_html.split(self.PAGE_GRAPH_START, 1)[1].split("</script>", 1)[0]
            assert (outputs.graphspec_json == graph.to_json()) is is_indented
            for written in (outputs.graphspec_json, page_graph):
                assert ("\n" in written) is is_indented
                assert GraphSpec.model_validate_json(written) == graph

    def test_tracer_records_a_value_once_whatever_the_number_of_readers(self) -> None:
        tracer = GraphTracer()
        context = tracer.setup(graph_id="values_test", data_inclusion=make_defaulted_data_inclusion_config(), run_mode=PipeRunMode.LIVE)
        reader_count = 5
        for index_reader in range(reader_count):
            node_id, _ = tracer.on_pipe_start(
                pipe_ref=f"tests.read_{index_reader}",
                trace_context=context,
                pipe_code=f"read_{index_reader}",
                pipe_type="PipeCompose",
                node_kind=NodeKind.OPERATOR,
                started_at=_CREATED_AT + timedelta(seconds=index_reader),
                input_specs=[IOSpec(name="report", digest="d_report", data=dict(_REPORT))],
            )
            tracer.on_pipe_end_success(
                node_id=node_id,
                ended_at=_CREATED_AT + timedelta(seconds=index_reader + 1),
                output_spec=IOSpec(name="echo", digest=f"d_echo_{index_reader}", data=dict(_REPORT)),
            )
        graph = tracer.teardown()

        assert graph is not None
        assert graph.stuff_data == {"d_report": _REPORT, **{f"d_echo_{index_reader}": _REPORT for index_reader in range(reader_count)}}
        assert [item.digest for node in graph.nodes for item in node.node_io.inputs] == ["d_report"] * reader_count
        assert all(item.data is None for node in graph.nodes for item in [*node.node_io.inputs, *node.node_io.outputs])

    def test_analysis_and_mermaid_read_the_value_by_digest(self) -> None:
        graph = _graph(
            nodes=[
                _node(node_id="write", inputs=[IOSpec(name="brief", digest="d_brief")], outputs=[IOSpec(name="report", digest="d_report")]),
                _node(node_id="read", inputs=[IOSpec(name="report", digest="d_report")]),
            ],
            stuff_data={"d_brief": "the brief", "d_report": _REPORT},
        )

        stuff_registry = GraphAnalysis.from_graphspec(graph).stuff_registry
        assert stuff_registry["d_report"].data == _REPORT
        assert stuff_registry["d_brief"].data == "the brief"
        assert collect_stuff_data(graph) == {make_stuff_id("d_report"): _REPORT, make_stuff_id("d_brief"): "the brief"}

    def test_merged_digests_values_follow_the_rename(self) -> None:
        graph = _graph(
            nodes=[
                _node(node_id="write_questions", outputs=[IOSpec(name="follow_up", digest="d_questions")]),
                _node(node_id="write_rejection", outputs=[IOSpec(name="follow_up", digest="d_rejection")]),
                _node(node_id="write_note", outputs=[IOSpec(name="note", digest="d_note")]),
            ],
            stuff_data={"d_questions": ["q1", "q2"], "d_rejection": "rejected", "d_note": "note"},
        )
        merges = [ConditionOutputMerge(condition_node_id="route", shared_digest="d_rejection", merged_digests=["d_questions"])]

        merged = apply_condition_output_merges(graph=graph, merges=merges)

        assert merged.stuff_data == {"d_rejection": "rejected", "d_note": "note"}

    def test_a_merged_value_fills_a_shared_digest_holding_none(self) -> None:
        graph = _graph(
            nodes=[
                _node(node_id="write_questions", outputs=[IOSpec(name="follow_up", digest="d_questions")]),
                _node(node_id="write_rejection", outputs=[IOSpec(name="follow_up", digest="d_rejection")]),
            ],
            stuff_data={"d_questions": ["q1", "q2"]},
        )
        merges = [ConditionOutputMerge(condition_node_id="route", shared_digest="d_rejection", merged_digests=["d_questions"])]

        assert apply_condition_output_merges(graph=graph, merges=merges).stuff_data == {"d_rejection": ["q1", "q2"]}

    def _embedded_graph(self, *, graph: GraphSpec) -> dict[str, Any]:
        html = generate_reactflow_html(graph, config=get_config().interpreter.pipeline_execution.graph.reactflow)
        start = html.index(self.PAGE_GRAPH_START) + len(self.PAGE_GRAPH_START)
        end = html.index("</script>", start)
        embedded: dict[str, Any] = json.loads(html[start:end])
        return embedded

    def test_the_page_embeds_each_value_once_in_the_table(self) -> None:
        """The viewer reads a value from `stuff_data` by digest, so the page embeds the spec as it is."""
        graph = _graph(
            nodes=[
                _node(node_id="read_1", inputs=[IOSpec(name="brief", digest="d_brief")], outputs=[IOSpec(name="report", digest="d_report")]),
                _node(node_id="read_2", inputs=[IOSpec(name="brief", digest="d_brief"), IOSpec(name="report", digest="d_report")]),
            ],
            stuff_data={"d_brief": "the brief", "d_report": _REPORT},
        )

        embedded = self._embedded_graph(graph=graph)

        assert embedded["stuff_data"] == {"d_brief": "the brief", "d_report": _REPORT}
        items = [item for node in embedded["nodes"] for direction in ("inputs", "outputs") for item in node["io"][direction]]
        assert all(item.get("data") is None for item in items)
