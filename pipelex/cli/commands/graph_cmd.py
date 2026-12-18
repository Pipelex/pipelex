"""CLI commands to render execution graphs.

Supports two graph view types:
- mermaidflow: Mermaid-based flowchart visualization
- reactflow: ReactFlow interactive visualization
"""

from __future__ import annotations

import asyncio
import webbrowser
from pathlib import Path
from typing import Annotated

import typer
from mthds.protocol.problem.registry import CoreCode
from posthog import tag
from pydantic import ValidationError
from rich.markup import escape

from pipelex import log
from pipelex.cli.cli_factory import make_pipelex_for_cli
from pipelex.cli.error_handlers import ErrorContext, is_traceback_requested, print_failure_problem
from pipelex.config import get_config
from pipelex.errors.failure_problem import failure_log_fields
from pipelex.graph.exceptions import GraphSpecValidationError
from pipelex.graph.graph_factory import read_pipe_io_artifacts_from_dir
from pipelex.graph.graph_rendering import render_graph_from_spec
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipelex import Pipelex
from pipelex.runtime_hub import get_error_console, get_telemetry_manager
from pipelex.system.runtime import IntegrationMode
from pipelex.system.telemetry.events import EventName, EventProperty
from pipelex.system.telemetry.otel_constants import OTelLogAttr
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.chart_utils import FlowchartDirection
from pipelex.tools.misc.file_utils import load_text_from_path
from pipelex.tools.misc.package_utils import get_package_version
from pipelex.tools.misc.string_utils import snake_to_title_case

COMMAND = "graph"

graph_app = typer.Typer(no_args_is_help=True)


def _do_graph_render(
    input_file: Path,
    *,
    out: str | None,
    direction: FlowchartDirection | None,
    mermaidflow: bool,
    reactflow: bool,
    subgraphs: bool,
    open_browser: bool,
) -> None:
    """Execute the graph render logic."""
    get_telemetry_manager().track_event(EventName.GRAPH_RENDER)
    # Load the graph
    typer.echo(f"Loading graph from: {input_file}", err=True)
    json_str = load_text_from_path(input_file)
    try:
        graph_spec = GraphSpec.model_validate_json(json_str)
    except ValidationError as validation_error:
        # A spec saved by an earlier version carries fields an `IOSpec` no longer declares, and an
        # `IOSpec` takes no key it does not declare — so it is refused here rather than half-read. The
        # refusal is named, because the command root's fallback prints the pydantic error itself, and
        # that error quotes the offending input: on a graph file the input is the run's traced content,
        # which would put a pipeline's data on the terminal once per rejected field.
        msg = (
            f"This graph spec is in a shape this version does not accept — it was most likely saved by an earlier "
            f"one, whose specs carried fields that have since been retired. Run the pipeline again to get a spec in "
            f"the current shape. ({validation_error.error_count()} field(s) refused in {input_file})"
        )
        raise GraphSpecValidationError(msg).with_error_code(CoreCode.REQUEST_INVALID) from validation_error
    typer.secho(f"✅ Loaded graph with {len(graph_spec.nodes)} nodes", fg=typer.colors.GREEN, err=True)

    # Determine output directory
    output_dir: Path
    if out:
        output_dir = Path(out)
    else:
        output_dir = input_file.parent

    # Determine what to generate:
    # - Default (no flags): both mermaidflow.html + reactflow.html
    # - --mermaidflow: mermaidflow.html only
    # - --reactflow: reactflow.html only
    include_mermaidflow = mermaidflow or (not mermaidflow and not reactflow)
    include_reactflow = reactflow or (not mermaidflow and not reactflow)

    base_graph_config = get_config().interpreter.pipeline_execution.graph
    flow_direction = direction or FlowchartDirection.TOP_DOWN

    saved_files = asyncio.run(
        render_graph_from_spec(
            graph_spec=graph_spec,
            graph_config=base_graph_config,
            include_mermaidflow=include_mermaidflow,
            include_reactflow=include_reactflow,
            output_dir=output_dir,
            title=snake_to_title_case(input_file.stem),
            direction=flow_direction,
            include_subgraphs=subgraphs,
            # A run writes them beside its graphspec, and the page shows the recorded values from them.
            pipe_io_artifacts=read_pipe_io_artifacts_from_dir(directory=input_file.parent),
        )
    )

    # Report saved files
    for file_path in saved_files.values():
        typer.secho(f"✅ {file_path.name}", fg=typer.colors.GREEN, err=True)

    typer.secho(f"\n📊 Saved to: {output_dir}", fg=typer.colors.CYAN, bold=True, err=True)

    # Open in browser if requested
    if open_browser and saved_files:
        saved_paths = list(saved_files.values())
        if len(saved_paths) == 1:
            file_to_open = saved_paths[0]
            webbrowser.open(f"file://{file_to_open.absolute()}")
            typer.secho(f"🌐 Opened {file_to_open.name} in browser", fg=typer.colors.BLUE, err=True)
        else:
            webbrowser.open(f"file://{output_dir.absolute()}")
            typer.secho("🌐 Opened output directory in browser", fg=typer.colors.BLUE, err=True)


@graph_app.command("render", help="Render an existing graph.json file to mermaidflow.html and/or reactflow.html")
def graph_render_cmd(
    input_file: Annotated[
        Path,
        typer.Argument(help="Path to an existing graph.json file"),
    ],
    out: Annotated[
        str | None,
        typer.Option("--out", "-o", help="Output directory (default: same directory as input)"),
    ] = None,
    direction: Annotated[
        FlowchartDirection | None,
        typer.Option("--direction", help="Flowchart direction"),
    ] = None,
    mermaidflow: Annotated[
        bool,
        typer.Option("--mermaidflow", "-m", help="Generate mermaidflow.html only"),
    ] = False,
    reactflow: Annotated[
        bool,
        typer.Option("--reactflow", "-r", help="Generate reactflow.html only"),
    ] = False,
    subgraphs: Annotated[
        bool,
        typer.Option("--subgraphs/--no-subgraphs", help="Include controller subgraphs in mermaidflow output"),
    ] = True,
    open_browser: Annotated[
        bool,
        typer.Option("--open", help="Open the generated HTML in the default browser"),
    ] = False,
) -> None:
    """Render an existing graph.json file to HTML visualizations.

    By default generates both mermaidflow.html (Mermaid) and reactflow.html (ReactFlow).
    Use --mermaidflow or --reactflow to generate only one of them.

    Examples:
        pipelex graph render graph.json                        # both mermaidflow.html + reactflow.html
        pipelex graph render graph.json --mermaidflow          # mermaidflow.html only
        pipelex graph render graph.json --reactflow            # reactflow.html only
        pipelex graph render graph.json --mermaidflow --no-subgraphs  # flat mermaidflow (no hierarchy)
        pipelex graph render graph.json --open                 # open in browser
        pipelex graph render graph.json -o ./output/           # custom output directory
        pipelex graph render tests/data/graphs/cv_job_match.json -o ./temp/test_outputs/
        pipelex graph render tests/data/graphs/cv_job_match.json --reactflow -o ./temp/test_outputs/
    """
    # Validate input file exists
    if not input_file.exists():
        typer.secho(f"Error: File not found: {input_file}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if input_file.suffix != ".json":
        typer.secho(f"Error: Expected .json file, got: {input_file}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    # Initialize Pipelex (needed for logging and other utilities)
    make_pipelex_for_cli(context=ErrorContext.VALIDATION, needs_inference=False)

    try:
        with get_telemetry_manager().telemetry_context():
            tag(name=EventProperty.INTEGRATION, value=IntegrationMode.CLI)
            tag(name=EventProperty.PIPELEX_VERSION, value=get_package_version())
            tag(name=EventProperty.CLI_COMMAND, value=f"{COMMAND} render")
            _do_graph_render(
                input_file=input_file,
                out=out,
                direction=direction,
                mermaidflow=mermaidflow,
                reactflow=reactflow,
                subgraphs=subgraphs,
                open_browser=open_browser,
            )

    except GraphSpecValidationError as spec_error:
        # A refused spec is a diagnosis, not a crash, so it gets its message and no traceback. The
        # traceback below would print the pydantic error it was raised from, and that error quotes the
        # input it refused — which on a graph file is the run's own traced content. For the same reason
        # the log line carries the error as fields and not the exception itself, whose chain every sink
        # would write. No sink reads a log message as markup, so the fields hold the text as written; the
        # console print below does read markup, and a path may hold brackets, so it prints the text escaped.
        log.error(
            "The graph spec was refused and no graph was rendered", fields={OTelLogAttr.FILE_PATH: str(input_file), **error_fields(exc=spec_error)}
        )
        get_error_console().print(f"\n[bold red]Failed to render graph[/bold red]\n\n{escape(str(spec_error))}\n")
        raise typer.Exit(1) from spec_error

    except Exception as exc:
        # CLI command root: any unexpected failure is reported to the user and exits non-zero via typer.Exit.
        # The CLI's own output is the failure's problem, the exception's type and its message capped, so the terminal
        # says why the render failed whatever the sink and the level. The log line carries identifiers only, the
        # problem's code and the classes along the chain, since an exception's text can quote the graph, which holds
        # a run's traced content. The traceback, which prints every chained exception's text, rides the record only
        # under `--traceback`: the `console` sink renders it under the line, and the `json` and `otlp` sinks write it
        # to the log store. The console renders no locals unless the configuration asks it to, since they would print
        # the loaded graph.
        problem = print_failure_problem(console=get_error_console(), title="Failed to render graph", error=exc)
        log.error(
            "The graph could not be rendered",
            fields={OTelLogAttr.FILE_PATH: str(input_file), **failure_log_fields(error=exc, problem=problem)},
            include_exception=is_traceback_requested(),
        )
        raise typer.Exit(1) from exc

    finally:
        Pipelex.teardown_if_needed()
