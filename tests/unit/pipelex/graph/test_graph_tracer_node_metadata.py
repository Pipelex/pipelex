"""Unit tests for GraphTracer wiring of node-level pipe metadata."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import NodeKind
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.unit.pipelex.graph.conftest import make_defaulted_data_inclusion_config


class TestGraphTracerNodeMetadata:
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
    def test_on_pipe_start_persists_the_metadata_it_is_given(
        self, metadata: dict[str, Any], expected_description: str | None, expected_domain_code: str | None
    ) -> None:
        tracer = GraphTracer()
        context = tracer.setup(graph_id="meta-test", data_inclusion=make_defaulted_data_inclusion_config(), run_mode=PipeRunMode.LIVE)

        started_at = datetime.now(UTC)
        node_id, _child = tracer.on_pipe_start(
            pipe_ref="tests.summarize",
            trace_context=context,
            pipe_code="summarize",
            pipe_type="PipeLLM",
            node_kind=NodeKind.OPERATOR,
            started_at=started_at,
            **metadata,
        )

        tracer.on_pipe_end_success(
            node_id=node_id,
            ended_at=started_at + timedelta(milliseconds=10),
        )

        graph_spec = tracer.teardown()

        assert graph_spec is not None
        assert len(graph_spec.nodes) == 1
        node = graph_spec.nodes[0]
        assert node.description == expected_description
        assert node.domain_code == expected_domain_code
