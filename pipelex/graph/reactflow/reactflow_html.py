"""ReactFlow HTML generator for GraphSpec rendering.

Generates HTML files using the mthds-ui GraphViewer component, loaded from
jsDelivr with Subresource Integrity. The template uses Jinja2 for data
injection, consistent with mermaid rendering.
"""

import json

from pipelex.core.pipes.pipe_io_artifacts import PipeIOArtifacts, dump_pipe_io_artifacts
from pipelex.graph.graphspec import GraphSpec
from pipelex.graph.method_source import MethodSource
from pipelex.graph.reactflow.reactflow_config import ReactFlowRenderingConfig
from pipelex.graph.reactflow.standalone_assets import ELKJS, MTHDS_UI_CSS, MTHDS_UI_JS
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_async, render_jinja2_sync
from pipelex.tools.jinja2.jinja2_template_registry import TemplateRegistry
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.structured_text import indented_json_or_compact

_REACTFLOW_TEMPLATE_KEY = "reactflow/main.html.jinja2"


def _build_viewer_config(config: ReactFlowRenderingConfig) -> dict[str, object]:
    """Build the viewer config dict from the ReactFlow rendering config.

    `styleMenu` offers the viewer's drawing styles in its toolbar: the page opens in the detailed style, and a reader
    chooses the simple one, which shows the method's words and readings.
    """
    return {
        "direction": config.layout_direction.reactflow_code,
        "showControllers": config.show_batch_controller,
        "nodesep": config.nodesep,
        "ranksep": config.ranksep,
        "edgeType": config.edge_type,
        "initialZoom": config.initial_zoom,
        "panToTop": config.pan_to_top,
        "palette": config.style.palette,
        "theme": config.style.theme,
        "styleMenu": True,
    }


def _dump_graph_pipe_io_artifacts(*, graphspec: GraphSpec, pipe_io_artifacts: PipeIOArtifacts | None) -> dict[str, dict[str, object]] | None:
    """Dump the I/O artifacts of the graph's own pipes, what the viewer lays the recorded values out from.

    A run's artifacts describe every pipe of its library, while the viewer looks up only the pipes the graph names, so
    the others stay out of a page that may be shared. None when no pipe of the graph is described.
    """
    if pipe_io_artifacts is None:
        return None
    graph_pipe_refs = {f"{node.domain_code}.{node.pipe_code}" for node in graphspec.nodes if node.domain_code and node.pipe_code}
    dumped = {
        artifact_name: {pipe_ref: entry for pipe_ref, entry in entries.items() if pipe_ref in graph_pipe_refs}
        for artifact_name, entries in dump_pipe_io_artifacts(artifacts=pipe_io_artifacts).items()
    }
    return dumped if dumped["pipe_io_contracts"] else None


def _build_templating_context(
    graphspec: GraphSpec,
    *,
    config: ReactFlowRenderingConfig,
    title: str | None,
    method_sources: list[MethodSource] | None,
    pipe_io_artifacts: PipeIOArtifacts | None,
) -> dict[str, object]:
    artifacts_dump = _dump_graph_pipe_io_artifacts(graphspec=graphspec, pipe_io_artifacts=pipe_io_artifacts)
    return {
        "title": title or config.default_title,
        "graphspec_json": indented_json_or_compact(graphspec.model_dump(mode="json", by_alias=True), indent=2),
        "pipe_io_artifacts_json": json.dumps(artifacts_dump, indent=2) if artifacts_dump is not None else None,
        "method_sources_json": json.dumps([source.model_dump(mode="json") for source in method_sources], indent=2) if method_sources else None,
        "config_json": json.dumps(_build_viewer_config(config)),
        "theme": config.style.theme,
        "mthds_ui_js": MTHDS_UI_JS,
        "mthds_ui_css": MTHDS_UI_CSS,
        "elkjs": ELKJS,
    }


def generate_reactflow_html(
    graphspec: GraphSpec,
    *,
    config: ReactFlowRenderingConfig,
    title: str | None = None,
    method_sources: list[MethodSource] | None = None,
    pipe_io_artifacts: PipeIOArtifacts | None = None,
) -> str:
    """Generate HTML with embedded GraphSpec; viewer assets load from jsDelivr (SRI-pinned).

    Args:
        graphspec: The GraphSpec to embed and render.
        config: ReactFlow rendering configuration.
        title: Optional page title, overrides config.default_title.
        method_sources: The method's `.mthds` files the graph was built from, each under a name of its own. They are
            embedded whole, so whoever receives the page receives the method's source. None or empty leaves them out.
        pipe_io_artifacts: The I/O artifacts of the run that recorded the graph, of which the page embeds those of the
            graph's own pipes: without them the viewer shows no recorded value. None leaves them out.

    Returns:
        Complete HTML page as a string.
    """
    template_source = TemplateRegistry.get(_REACTFLOW_TEMPLATE_KEY)
    return render_jinja2_sync(
        template_source=template_source,
        template_category=TemplateCategory.HTML,
        templating_context=_build_templating_context(
            graphspec, config=config, title=title, method_sources=method_sources, pipe_io_artifacts=pipe_io_artifacts
        ),
    )


async def generate_reactflow_html_async(
    graphspec: GraphSpec,
    *,
    config: ReactFlowRenderingConfig,
    title: str | None = None,
    method_sources: list[MethodSource] | None = None,
    pipe_io_artifacts: PipeIOArtifacts | None = None,
) -> str:
    """Async variant of `generate_reactflow_html`."""
    template_source = TemplateRegistry.get(_REACTFLOW_TEMPLATE_KEY)
    return await render_jinja2_async(
        template_source=template_source,
        template_category=TemplateCategory.HTML,
        templating_context=_build_templating_context(
            graphspec, config=config, title=title, method_sources=method_sources, pipe_io_artifacts=pipe_io_artifacts
        ),
    )
