"""Producing a run graph for a *bundle*, by dry-running it.

Interpreter-layer counterpart of ``pipelex.graph.graph_rendering``: these helpers take a bundle path,
load and dry-run the method to obtain a :class:`GraphSpec`, then hand it to the kernel-layer renderer.
The split is along "do I need a loaded method?", which is the hub layering boundary's own question —
see ``docs/contribute/hub-layering.md``.
"""

from pathlib import Path
from typing import Any, Protocol

from pipelex.config import get_config
from pipelex.graph.graph_factory import save_graph_outputs_to_dir
from pipelex.graph.graph_rendering import GraphFormat, render_graph_outputs
from pipelex.pipeline.dry_run_pipeline import DryRunPipelineResult, dry_run_pipeline
from pipelex.tools.misc.chart_utils import FlowchartDirection


class GraphOutputFolderMaker(Protocol):
    """Makes the folder a bundle's graph files are written into, once the dry run has settled the pipe the graph draws.

    Where that folder lies is the caller's decision, never this module's: the agent CLI makes a new numbered folder
    beside the bundle, holding a `.gitignore` that keeps it out of every method tree, as a run's output folder does.
    """

    def __call__(self, *, pipe_code: str) -> Path: ...


def _sanitize_graph_name(graph_name: str) -> str:
    """Sanitize graph_name to prevent path traversal.

    Args:
        graph_name: The requested filename for the graph output.

    Returns:
        A safe filename with no directory components.
    """
    sanitized = Path(graph_name).name
    return sanitized or "graph.html"


async def _dry_run_bundle(
    bundle_path: Path,
    *,
    library_dirs: list[str] | None = None,
    pipe_code: str | None = None,
) -> DryRunPipelineResult:
    """Dry-run a bundle file to produce a GraphSpec.

    Reads the file, ensures its parent directory is in library_dirs,
    then delegates to ``dry_run_pipeline``.

    Args:
        bundle_path: Path to the .mthds bundle file.
        library_dirs: Optional library directories for pipe resolution.
        pipe_code: Optional explicit pipe target for graph generation.

    Returns:
        The dry run's graph spec, the pipe it draws and the method's files it was drawn from.
    """
    mthds_content = bundle_path.read_text(encoding="utf-8")

    # Ensure the bundle's parent directory is included in library_dirs
    # so PipelexMTHDSProtocol can resolve sibling dependencies
    bundle_parent_dir = str(bundle_path.parent.resolve())
    effective_library_dirs: list[str]
    if library_dirs:
        effective_library_dirs = list(library_dirs)
        if bundle_parent_dir not in effective_library_dirs:
            effective_library_dirs.append(bundle_parent_dir)
    else:
        effective_library_dirs = [bundle_parent_dir]

    return await dry_run_pipeline(
        mthds_contents=[mthds_content],
        bundle_uris=[str(bundle_path)],
        library_dirs=effective_library_dirs,
        pipe_code=pipe_code,
    )


async def generate_graph_for_bundle(
    bundle_path: Path,
    *,
    graph_format: GraphFormat,
    make_output_folder: GraphOutputFolderMaker,
    library_dirs: list[str] | None = None,
    pipe_code: str | None = None,
    direction: FlowchartDirection | None = None,
    graph_name: str = "dry_run.html",
) -> dict[str, Any]:
    """Generate graph visualization for a bundle via dry-run pipeline execution.

    Reads the bundle, parses main_pipe, performs a dry-run with graph tracing, then renders the graph HTML files and,
    once they have rendered, saves them in the folder `make_output_folder` makes for the pipe the dry run drew. The bundle's own folder is
    usually inside a method's tree, so the files are never written there unasked: a file added to the tree would change
    the digest of the method the graph was drawn from.

    Args:
        bundle_path: Path to the .mthds bundle file.
        graph_format: Which graph format(s) to generate.
        make_output_folder: Makes the folder the graph files are written into, given the pipe the graph draws.
        library_dirs: Optional library directories for pipe resolution.
        pipe_code: Optional explicit pipe target for graph generation.
        direction: Flowchart layout direction (default: None, uses TB).
        graph_name: Filename for the generated HTML graph (default: "dry_run.html").

    Returns:
        Dictionary with graph_files (each file's path), graph_output_dir (the folder made), pipe_code, and direction.

    Raises:
        MthdsParserError: If bundle parsing fails or main_pipe is missing.
        PipelexError: If pipeline execution does not produce a graph spec.
        PipelineExecutionError: If dry-run execution fails.
    """
    dry_run = await _dry_run_bundle(bundle_path, library_dirs=library_dirs, pipe_code=pipe_code)

    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=True,
        mock_inputs=True,
    )

    include_mermaidflow: bool
    include_reactflow: bool
    match graph_format:
        case GraphFormat.MERMAIDFLOW:
            include_mermaidflow = True
            include_reactflow = False
        case GraphFormat.REACTFLOW:
            include_mermaidflow = False
            include_reactflow = True
        case GraphFormat.BOTH:
            include_mermaidflow = True
            include_reactflow = True

    graph_outputs = await render_graph_outputs(
        graph_spec=dry_run.graph_spec,
        graph_config=execution_config.graph,
        include_mermaidflow=include_mermaidflow,
        include_reactflow=include_reactflow,
        pipe_code=dry_run.pipe_ref,
        direction=direction,
        method_sources=dry_run.method_sources,
        pipe_io_artifacts=dry_run.pipe_io_artifacts,
    )
    # The folder is made once the graph has rendered, so a render that fails leaves no empty numbered folder behind.
    output_dir = make_output_folder(pipe_code=dry_run.pipe_ref)
    saved_files = save_graph_outputs_to_dir(graph_outputs=graph_outputs, output_dir=output_dir)

    # Rename reactflow.html to the requested filename
    reactflow_path = saved_files.get("reactflow_html")
    safe_name = _sanitize_graph_name(graph_name)
    if reactflow_path and safe_name:
        final_path = reactflow_path.parent / safe_name
        reactflow_path.rename(final_path)
        saved_files["reactflow_html"] = final_path

    return {
        "graph_files": {key: str(path) for key, path in saved_files.items()},
        "graph_output_dir": str(output_dir),
        "pipe_code": dry_run.pipe_ref,
        "direction": str(direction) if direction else None,
    }


async def generate_view_for_bundle(
    bundle_path: Path,
    *,
    library_dirs: list[str] | None = None,
    pipe_code: str | None = None,
    direction: FlowchartDirection | None = None,
) -> dict[str, Any]:
    """Generate a GraphSpec for a bundle via dry-run pipeline execution.

    Returns structured JSON data (GraphSpec) suitable for client-side rendering,
    without writing any files to disk.

    Args:
        bundle_path: Path to the .mthds bundle file.
        library_dirs: Optional library directories for pipe resolution.
        pipe_code: Optional explicit pipe target for graph generation.
        direction: Flowchart layout direction (default: None, uses config default).

    Returns:
        Dictionary with graphspec (JSON-serializable dict), pipe_code, and direction.

    Raises:
        MthdsParserError: If bundle parsing fails or main_pipe is missing.
        PipelexError: If pipeline execution does not produce a graph spec.
        PipelineExecutionError: If dry-run execution fails.
    """
    dry_run = await _dry_run_bundle(bundle_path, library_dirs=library_dirs, pipe_code=pipe_code)

    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=True,
        mock_inputs=True,
    )
    rf_config = execution_config.graph.reactflow
    effective_direction = direction or rf_config.layout_direction

    return {
        "graphspec": dry_run.graph_spec.model_dump(mode="json", by_alias=True),
        "pipe_code": dry_run.pipe_ref,
        "direction": str(effective_direction) if effective_direction else None,
    }
