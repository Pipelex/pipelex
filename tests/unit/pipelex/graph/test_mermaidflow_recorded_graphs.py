"""The Mermaid diagram of graphs recorded from real runs, held to the text recorded beside each of them."""

from pathlib import Path

import pytest

from pipelex.graph.graphspec import GraphSpec
from pipelex.graph.mermaidflow.mermaidflow_factory import MermaidflowFactory

from .conftest import make_graph_config

RECORDED_GRAPHS_DIR = Path("tests/data/graphs")


class TestMermaidflowRecordedGraphs:
    @pytest.mark.parametrize(
        ("include_subgraphs", "diagram_suffix"),
        [
            (True, ""),
            (False, "_flat"),
        ],
    )
    @pytest.mark.parametrize("graph_name", ["article_briefing", "cv_batch", "cv_job_match"])
    def test_a_recorded_graph_draws_the_recorded_diagram(self, graph_name: str, include_subgraphs: bool, diagram_suffix: str) -> None:
        """Every line and their order: a batch's items sit beside the pipe that reads them, a stuff beside the pipe that makes it."""
        graph_spec = GraphSpec.model_validate_json((RECORDED_GRAPHS_DIR / f"{graph_name}.json").read_text(encoding="utf-8"))
        recorded_diagram = (RECORDED_GRAPHS_DIR / f"{graph_name}{diagram_suffix}.mmd").read_text(encoding="utf-8")

        mermaidflow = MermaidflowFactory.make_from_graphspec(graph_spec, graph_config=make_graph_config(), include_subgraphs=include_subgraphs)

        assert mermaidflow.mermaid_code + "\n" == recorded_diagram
