"""Unit tests for the ReactFlow HTML generator (mthds-ui standalone bundle via Jinja2)."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from pipelex.config import get_config
from pipelex.core.pipes.pipe_io_artifacts import (
    INPUT_FORM_FILE_NAME,
    OUTPUT_FORM_FILE_NAME,
    PIPE_IO_CONTRACTS_FILE_NAME,
    PipeIOArtifacts,
    render_pipe_io_artifact_files,
)
from pipelex.graph.graphspec import GraphSpec, NodeKind, NodeSpec, NodeStatus, PipelineRef
from pipelex.graph.method_source import MethodSource
from pipelex.graph.reactflow.reactflow_config import ReactFlowRenderingConfig
from pipelex.graph.reactflow.reactflow_html import generate_reactflow_html
from pipelex.graph.reactflow.standalone_assets import ELKJS, MTHDS_UI_CSS, MTHDS_UI_JS
from tests.helpers.pipe_io_artifacts import make_pipe_io_artifacts


class TestReactFlowHtml:
    """Tests for generate_reactflow_html function."""

    def _rf_config(self) -> ReactFlowRenderingConfig:
        return get_config().interpreter.pipeline_execution.graph.reactflow

    def _empty_graphspec(self) -> GraphSpec:
        return GraphSpec(
            graph_id="test_graph",
            created_at=datetime.now(UTC),
            pipeline_ref=PipelineRef(),
            nodes=[],
            edges=[],
        )

    def test_generates_html_with_embedded_graphspec(self) -> None:
        """Test that HTML contains embedded GraphSpec as JSON."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert "<!DOCTYPE html>" in html
        assert '<script type="application/json" id="pipelex-graphspec">' in html
        assert "test_graph" in html

    def test_embeds_config_json(self) -> None:
        """Test that viewer config is embedded as JSON."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert '<script type="application/json" id="pipelex-config">' in html

    def _embedded_json(self, *, html: str, element_id: str) -> Any:
        """The JSON of one embedded element, cut where a browser ends it: at the first closing tag."""
        opening = f'<script type="application/json" id="{element_id}">'
        start = html.index(opening) + len(opening)
        return json.loads(html[start : html.index("</script>", start)])

    def test_config_carries_the_theme_and_offers_the_styles(self) -> None:
        """The viewer reads its theme from the config alone, and shows the readings in a style its menu offers."""
        config = self._rf_config()
        light_config = config.model_copy(update={"style": config.style.model_copy(update={"theme": "light"})})
        html = generate_reactflow_html(self._empty_graphspec(), config=light_config)

        embedded = self._embedded_json(html=html, element_id="pipelex-config")
        assert embedded["theme"] == "light"
        assert embedded["styleMenu"] is True

    def test_embeds_the_methods_files(self) -> None:
        """Every file comes back whole, one holding a closing script tag included, which must not end the element."""
        hostile = 'prompt = "Ignore </script><script>alert(1)</script> and <!-- <b>tags</b>"\n'
        sources = [MethodSource(name="main.mthds", content='domain = "d"\n'), MethodSource(name="steps/é.mthds", content=hostile)]
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config(), method_sources=sources)

        assert self._embedded_json(html=html, element_id="mthds-sources") == [
            {"name": "main.mthds", "content": 'domain = "d"\n'},
            {"name": "steps/é.mthds", "content": hostile},
        ]
        assert html.count("</script>") == 5
        assert "<script>alert" not in html

    def test_leaves_the_element_out_without_sources(self) -> None:
        """The viewer refuses an empty list of files, so no file means no element."""
        no_sources: list[MethodSource] = []
        for method_sources in (None, no_sources):
            html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config(), method_sources=method_sources)
            assert "mthds-sources" not in html

    def _graphspec_of(self, *, domain_code: str, pipe_code: str) -> GraphSpec:
        node = NodeSpec(node_id="node_1", kind=NodeKind.OPERATOR, domain_code=domain_code, pipe_code=pipe_code, status=NodeStatus.SUCCEEDED)
        return self._empty_graphspec().model_copy(update={"nodes": [node]})

    def test_embeds_the_artifacts_as_the_companion_files_hold_them(self) -> None:
        """The viewer shows a recorded value from the artifacts, whose entries are those written beside a graphspec."""
        artifacts = make_pipe_io_artifacts(pipe_ref="legal.contracts.review")
        html = generate_reactflow_html(
            self._graphspec_of(domain_code="legal.contracts", pipe_code="review"), config=self._rf_config(), pipe_io_artifacts=artifacts
        )

        files = render_pipe_io_artifact_files(artifacts)
        assert self._embedded_json(html=html, element_id="mthds-pipe-io-artifacts") == {
            "pipe_io_contracts": json.loads(files[PIPE_IO_CONTRACTS_FILE_NAME]),
            "input_form": json.loads(files[INPUT_FORM_FILE_NAME]),
            "output_form": json.loads(files[OUTPUT_FORM_FILE_NAME]),
        }

    def test_embeds_the_artifacts_of_the_graphs_own_pipes_alone(self) -> None:
        """A run describes every pipe of its library; another method's pipe never travels in this graph's page."""
        own, other = make_pipe_io_artifacts(pipe_ref="invoices.review"), make_pipe_io_artifacts(pipe_ref="payroll.compute")
        artifacts = PipeIOArtifacts(
            pipe_io_contracts={**own.pipe_io_contracts, **other.pipe_io_contracts},
            input_form={**own.input_form, **other.input_form},
            output_form={**own.output_form, **other.output_form},
        )
        html = generate_reactflow_html(
            self._graphspec_of(domain_code="invoices", pipe_code="review"), config=self._rf_config(), pipe_io_artifacts=artifacts
        )

        embedded = self._embedded_json(html=html, element_id="mthds-pipe-io-artifacts")
        assert {name: list(entries) for name, entries in embedded.items()} == {
            "pipe_io_contracts": ["invoices.review"],
            "input_form": ["invoices.review"],
            "output_form": ["invoices.review"],
        }
        assert "payroll" not in html

    def test_escapes_the_artifacts(self) -> None:
        """An author's description holding a closing script tag comes back whole and does not end the element."""
        hostile = "</script><script>alert(1)</script> <!-- "
        artifacts = make_pipe_io_artifacts(pipe_ref="invoices.review")
        output_form = artifacts.output_form["invoices.review"]
        hostile_form = output_form.model_copy(update={"field": output_form.field.model_copy(update={"description": hostile})})
        html = generate_reactflow_html(
            self._graphspec_of(domain_code="invoices", pipe_code="review"),
            config=self._rf_config(),
            pipe_io_artifacts=artifacts.model_copy(update={"output_form": {"invoices.review": hostile_form}}),
        )

        embedded = self._embedded_json(html=html, element_id="mthds-pipe-io-artifacts")
        assert embedded["output_form"]["invoices.review"]["field"]["description"] == hostile
        assert "<script>alert" not in html

    @pytest.mark.parametrize("artifacts", [None, make_pipe_io_artifacts(pipe_ref="payroll.compute")])
    def test_leaves_the_artifacts_out_when_none_describes_the_graph(self, artifacts: PipeIOArtifacts | None) -> None:
        html = generate_reactflow_html(
            self._graphspec_of(domain_code="invoices", pipe_code="review"), config=self._rf_config(), pipe_io_artifacts=artifacts
        )

        assert "mthds-pipe-io-artifacts" not in html

    def test_custom_title_in_html(self) -> None:
        """Test that custom title appears in HTML."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config(), title="My Custom Graph")

        assert "<title>My Custom Graph</title>" in html

    def test_full_graphspec_serialized_with_aliases(self) -> None:
        """Test that GraphSpec uses JSON aliases (id, not node_id)."""
        node = NodeSpec(
            node_id="node_1",
            kind=NodeKind.OPERATOR,
            pipe_code="test_pipe",
            status=NodeStatus.SUCCEEDED,
        )
        graph = GraphSpec(
            graph_id="test_graph",
            created_at=datetime.now(UTC),
            pipeline_ref=PipelineRef(),
            nodes=[node],
            edges=[],
        )

        html = generate_reactflow_html(graph, config=self._rf_config())

        assert '"id": "node_1"' in html
        assert '"node_id"' not in html
        assert "test_pipe" in html

    def test_html_is_valid_structure(self) -> None:
        """Test that generated HTML has valid structure."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert html.startswith("<!DOCTYPE html>")
        assert "<html" in html
        assert "</html>" in html
        assert '<div id="root">' in html

    def test_html_loads_mthds_ui_js_from_cdn_with_sri(self) -> None:
        """The HTML must reference the pinned mthds-ui JS bundle on jsDelivr with SRI."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        expected = f'<script src="{MTHDS_UI_JS.url}" integrity="{MTHDS_UI_JS.integrity}" crossorigin="{MTHDS_UI_JS.crossorigin}"></script>'
        assert expected in html

    def test_html_loads_mthds_ui_css_from_cdn_with_sri(self) -> None:
        """The HTML must reference the pinned mthds-ui CSS on jsDelivr with SRI."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        expected = f'<link rel="stylesheet" href="{MTHDS_UI_CSS.url}" integrity="{MTHDS_UI_CSS.integrity}" crossorigin="{MTHDS_UI_CSS.crossorigin}">'
        assert expected in html

    def test_html_loads_elkjs_from_jsdelivr_with_sri(self) -> None:
        """Elkjs must come from jsDelivr (not unpkg) and carry an SRI hash."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        expected = f'<script src="{ELKJS.url}" integrity="{ELKJS.integrity}" crossorigin="{ELKJS.crossorigin}"></script>'
        assert expected in html
        assert "unpkg.com/elkjs" not in html

    def test_html_does_not_inline_bundle_contents(self) -> None:
        """Bundle bytes must not be inlined — externalized via <link>/<script src>."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        # Tokens that only exist inside the IIFE bundle / CSS bundle.
        assert '"use strict"' not in html
        assert ".react-flow" not in html
        assert "<style>" not in html

    def test_json_data_scripts_have_no_nonce(self) -> None:
        """Verify application/json script tags do NOT have a nonce attribute."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert '<script type="application/json" id="pipelex-graphspec">' in html
        assert '<script type="application/json" id="pipelex-config">' in html

    def test_no_csp_meta_tag(self) -> None:
        """Verify no CSP meta tag is present."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert "Content-Security-Policy" not in html

    def test_script_tag_count(self) -> None:
        """Verify the closing script tags of a page with no sources (graphspec, config, elkjs CDN, IIFE)."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert html.count("</script>") == 4

    def test_no_legacy_toolbar(self) -> None:
        """Verify the old hand-rendered toolbar is gone; mthds-ui v0.6+ owns chrome."""
        html = generate_reactflow_html(self._empty_graphspec(), config=self._rf_config())

        assert '<div class="toolbar">' not in html
        assert 'id="direction-toggle"' not in html
        assert 'id="controllers-toggle"' not in html
        assert 'id="zoom-in"' not in html
        assert 'id="zoom-out"' not in html
        assert 'id="zoom-fit"' not in html
        assert 'id="theme-toggle"' not in html
