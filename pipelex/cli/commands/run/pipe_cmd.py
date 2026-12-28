from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from pipelex.base_exceptions import PipelexConfigError
from pipelex.cli.commands.run._hosted_sources import WORKSPACE_OPTION_HELP, hosted_pipe_library_contents
from pipelex.cli.commands.run._run_core import COMMAND, execute_run, validate_run_flag_combination
from pipelex.cli.commands.run._run_hosted import execute_hosted_run, refuse_local_only_flags, resolve_cli_run_execution
from pipelex.cli.commands.run._run_output_folder import run_output_label
from pipelex.cli.error_handlers import handle_pre_boot_config_error
from pipelex.cli.exceptions import ExportedPipeAmbiguousError
from pipelex.cli.method_resolver import describe_answering_method, resolve_pipe_from_exports
from pipelex.hosted.exceptions import HostedRunSourceError
from pipelex.mthds_parsing.helpers import MTHDS_EXTENSION, is_pipelex_file


def run_pipe_cmd(
    pipe_code: Annotated[
        str,
        typer.Argument(help="Pipe code to run"),
    ],
    inputs: Annotated[
        str | None,
        typer.Option("--inputs", "-i", help="Inputs: a JSON or TOML file (by its extension), or inline JSON starting with {"),
    ] = None,
    save_working_memory: Annotated[
        bool,
        typer.Option("--save-working-memory/--no-save-working-memory", help="Save working memory to JSON file"),
    ] = True,
    working_memory_path: Annotated[
        str | None,
        typer.Option("--working-memory-path", help="Custom path to save working memory JSON"),
    ] = None,
    save_main_stuff: Annotated[
        bool,
        typer.Option("--save-main-stuff/--no-save-main-stuff", help="Save main_stuff in JSON and Markdown formats"),
    ] = True,
    no_pretty_print: Annotated[
        bool,
        typer.Option("--no-pretty-print", help="Skip pretty printing the main_stuff"),
    ] = False,
    graph: Annotated[
        bool | None,
        typer.Option(
            "--graph/--no-graph",
            help="Override config: enable or disable execution graph outputs (JSON, Mermaid, HTML)",
        ),
    ] = None,
    graph_full_data: Annotated[
        bool | None,
        typer.Option(
            "--graph-full-data/--graph-no-data",
            help="Override config: include or exclude full serialized data in graph",
        ),
    ] = None,
    output_dir: Annotated[
        str,
        typer.Option("--output-dir", "-o", help="Base directory for all outputs (working memory, main_stuff, graphs)"),
    ] = "results",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Run pipeline in dry mode (no actual inference calls)"),
    ] = False,
    mock_usage: Annotated[
        bool,
        typer.Option(
            "--mock-usage",
            hidden=True,
            help="Internal test trigger: dry run whose LLM leaf mocks report nonzero synthetic usage so the cost report renders. Requires --dry-run.",
        ),
    ] = False,
    mock_inputs: Annotated[
        bool,
        typer.Option("--mock-inputs", help="Generate mock data for missing required inputs (requires --dry-run)"),
    ] = False,
    library_dir: Annotated[
        list[str] | None,
        typer.Option("--library-dir", "-L", help="Directory to search for pipe definitions (.mthds files). Can be specified multiple times."),
    ] = None,
    orchestrator: Annotated[
        str | None,
        typer.Option("--orchestrator", help="Boot this process under the named orchestrator plugin (e.g. 'temporal'); omit for in-process execution"),
    ] = None,
    dynamic_output_concept_ref: Annotated[
        str | None,
        typer.Option(
            "--dynamic-output-concept",
            "-O",
            help="Concept ref (e.g. 'document_qa.ReferenceCount') used to resolve a pipe whose output is declared as 'Dynamic'.",
        ),
    ] = None,
    costs: Annotated[
        bool | None,
        typer.Option(
            "--costs/--no-costs",
            help="Override config: emit usage (cost) tracing events and render the end-of-run cost report. Default on.",
        ),
    ] = None,
    save_csv: Annotated[
        str | None,
        typer.Option(
            "--save-csv",
            help="Write the main stuff to this literal CSV path (not under --output-dir; absolute/~/relative ok). Requires a flat list output.",
        ),
    ] = None,
    hosted: Annotated[
        bool | None,
        typer.Option(
            "--hosted/--local",
            # Typer renders help as Rich markup, which drops an unescaped [run]: \[ prints the bracket.
            help=r"Run on the hosted Pipelex API (key in PIPELEX_API_KEY) or on this machine. Default: \[run] execution, else local.",
        ),
    ] = None,
    base_url: Annotated[
        str | None,
        typer.Option(
            "--base-url",
            help="Origin of the hosted API a hosted run calls, scheme://host[:port]. Overrides PIPELEX_BASE_URL; default https://api.pipelex.com.",
        ),
    ] = None,
    workspace: Annotated[
        str | None,
        typer.Option("--workspace", help=WORKSPACE_OPTION_HELP),
    ] = None,
) -> None:
    """Run a pipe by code.

    Examples:
        pipelex run pipe my_pipe
        pipelex run pipe my_pipe --inputs data.json
        pipelex run pipe my_pipe --dry-run
        pipelex run pipe my_pipe --dry-run --mock-inputs
        pipelex run pipe my_pipe -L my_library/ --hosted --inputs data.json
    """
    # Helpful error if the user passes a path instead of a pipe code
    target_path = Path(pipe_code)
    if target_path.is_dir() or is_pipelex_file(target_path) or pipe_code.endswith(MTHDS_EXTENSION):
        typer.secho(
            f"Failed to run: '{pipe_code}' looks like a file path or directory.\n"
            f"  To run from a bundle or directory, use: pipelex run bundle {pipe_code}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1)

    validate_run_flag_combination(dry_run=dry_run, mock_usage=mock_usage, mock_inputs=mock_inputs)

    # The caller's own library answers first; an installed method exporting the pipe answers only when it does not.
    try:
        answering_method = resolve_pipe_from_exports(pipe_code, library_dirs=library_dir)
    except ExportedPipeAmbiguousError as exc:
        typer.secho(
            f"Ambiguous pipe code '{pipe_code}': {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1) from exc
    if answering_method:
        typer.secho(describe_answering_method(pipe_code=pipe_code, method=answering_method), err=True)
        library_dir = [str(answering_method.path), *(library_dir or [])]

    execution = resolve_cli_run_execution(hosted=hosted, base_url=base_url, workspace=workspace)
    if execution.is_hosted:
        refuse_local_only_flags(
            dry_run=dry_run,
            mock_usage=mock_usage,
            mock_inputs=mock_inputs,
            orchestrator=orchestrator,
            save_csv=save_csv,
            costs=costs,
            graph_full_data=graph_full_data,
        )
        # The hosted API holds no library of yours: the one a local run would load is sent along.
        try:
            library_contents = hosted_pipe_library_contents(library_dirs=library_dir)
        except HostedRunSourceError as exc:
            typer.secho(f"Failed to run: {exc.message}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc
        except PipelexConfigError as exc:
            # Listing the library's trees reads their limits from the configuration, which nothing has read before it.
            handle_pre_boot_config_error(exc=exc, command=COMMAND, exit_code=1)
        execute_hosted_run(
            contents=library_contents,
            pipe_code=pipe_code,
            inputs=inputs,
            dynamic_output_concept_ref=dynamic_output_concept_ref,
            base_url=base_url,
            workspace_id=workspace,
            output_label=run_output_label(pipe_ref=pipe_code),
            output_dir=output_dir,
            save_working_memory=save_working_memory,
            working_memory_path=working_memory_path,
            save_main_stuff=save_main_stuff,
            no_pretty_print=no_pretty_print,
            graph=graph,
        )
        return

    execute_run(
        pipe_code=pipe_code,
        bundle_path=None,
        inputs=inputs,
        save_working_memory=save_working_memory,
        working_memory_path=working_memory_path,
        save_main_stuff=save_main_stuff,
        no_pretty_print=no_pretty_print,
        graph=graph,
        graph_full_data=graph_full_data,
        output_dir=output_dir,
        dry_run=dry_run,
        mock_usage=mock_usage,
        mock_inputs=mock_inputs,
        library_dir=library_dir,
        costs=costs,
        telemetry_command_label=f"{COMMAND} pipe",
        orchestrator=orchestrator,
        dynamic_output_concept_ref=dynamic_output_concept_ref,
        save_csv=save_csv,
    )
