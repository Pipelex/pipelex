"""Unit tests for the TraceContext emit-stream flags (D4).

Pins that ``emit_graph_events`` / ``emit_usage_events`` default to True (backward-compatible
"context present means emit both") and that ``copy_for_child`` propagates whatever the parent
carried — so a costs-only or graph-only run keeps its gating as nested pipes spawn children.
"""

import pytest

from pipelex.system.data_inclusion_config import DataInclusionConfig
from pipelex.system.execution_chain import make_direct_chain
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.trace_context import TraceContext

DATA_INCLUSION_OFF = DataInclusionConfig(
    pipe_and_concept_registry=False,
    stuff_json_content=False,
    error_stack_traces=False,
)


class TestTraceContextEmitFlags:
    def test_defaults_emit_both_streams(self) -> None:
        """A TraceContext built without explicit flags emits both streams (legacy behavior)."""
        context = TraceContext(graph_id="run_1", data_inclusion=DATA_INCLUSION_OFF, run_mode=PipeRunMode.LIVE, chain=make_direct_chain())
        assert context.emit_graph_events is True
        assert context.emit_usage_events is True
        assert context.describe_pipe_io is True

    @pytest.mark.parametrize(
        ("emit_graph_events", "emit_usage_events"),
        [
            pytest.param(False, True, id="costs_only"),
            pytest.param(True, False, id="graph_only"),
        ],
    )
    def test_copy_for_child_preserves_the_emit_flags(self, emit_graph_events: bool, emit_usage_events: bool) -> None:
        """The flags of a run that emits one stream alone survive into a child context."""
        parent = TraceContext(
            graph_id="run_1",
            data_inclusion=DATA_INCLUSION_OFF,
            emit_graph_events=emit_graph_events,
            emit_usage_events=emit_usage_events,
            run_mode=PipeRunMode.LIVE,
            chain=make_direct_chain(),
        )
        child = parent.copy_for_child(child_node_id="run_1:node_0", next_sequence=1, invocation_path="tests.ctx_pipe")
        assert child.parent_node_id == "run_1:node_0"
        assert child.node_sequence == 1
        assert child.emit_graph_events is emit_graph_events
        assert child.emit_usage_events is emit_usage_events

    def test_copy_for_child_preserves_describe_pipe_io_off(self) -> None:
        """A run that will write no graphspec keeps its I/O description off in every child context."""
        parent = TraceContext(
            graph_id="run_1", data_inclusion=DATA_INCLUSION_OFF, describe_pipe_io=False, run_mode=PipeRunMode.LIVE, chain=make_direct_chain()
        )
        child = parent.copy_for_child(child_node_id="run_1:node_0", next_sequence=1, invocation_path="tests.ctx_pipe")
        assert child.describe_pipe_io is False
