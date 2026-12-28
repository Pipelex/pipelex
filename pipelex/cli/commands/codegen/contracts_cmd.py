"""CLI command `pipelex codegen contracts`: write a method's I/O contracts document.

Thin wiring over `build_method_contracts` (`pipelex/codegen/contracts.py`): load and normalize the closure into a
crate, derive the trio the hosted `/v1/pipe-io` route answers (`pipe_io_contracts`, `input_form`, `output_form`)
for every pipe the closure declares, with the default pipe and the runnability facts, and write the rendered JSON
document. The verdict (resolved / invalid library) rides the resolve exit codes via `load_normalized_crate_or_exit`;
the success stream names the written file. When the closure is one method folder, its `METHODS.toml` `main_pipe` is
the default pipe, one that selects no single pipe leaving it `null`; a manifest that cannot be read is the negative
verdict, exit 1. A pipe whose JSON Schema cannot be rendered is no verdict, exit 2.

A host embedding Pipelex gets the same document in process through `generate_method_contracts`.
"""

from pathlib import Path
from typing import Annotated

import typer
from posthog import tag

from pipelex.cli.cli_factory import make_pipelex_for_cli
from pipelex.cli.commands.crate_loading import load_normalized_crate_or_exit
from pipelex.cli.default_output_path import default_output_path_or_exit
from pipelex.cli.error_handlers import ErrorContext
from pipelex.codegen.contracts import DEFAULT_CONTRACTS_FILE_NAME, build_method_contracts, find_method_manifest
from pipelex.interpreter_hub import resolve_library_dirs
from pipelex.pipelex import Pipelex
from pipelex.pipeline.exceptions import MethodEntryError, PipeIOContractError
from pipelex.pipeline.usage_stats_reporting import CodeGenerationReport
from pipelex.runtime_hub import get_telemetry_manager
from pipelex.system.runtime import IntegrationMode
from pipelex.system.telemetry.events import EventProperty
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsCodegenArtifact
from pipelex.tools.misc.file_utils import ensure_directory_for_file_path, failable_load_text_from_path, save_text_to_path
from pipelex.tools.misc.package_utils import get_package_version

COMMAND = "codegen"
SUB_COMMAND = "contracts"


def codegen_contracts_cmd(
    paths: Annotated[
        list[Path] | None,
        typer.Argument(help=".mthds bundles, or directories of them, to resolve into the closure (added to --library-dir)."),
    ] = None,
    output: Annotated[
        str | None,
        typer.Option("--output", "-o", help=f"Path of the contracts document to write (default: {DEFAULT_CONTRACTS_FILE_NAME})."),
    ] = None,
    library_dir: Annotated[
        list[Path] | None,
        typer.Option("--library-dir", "-L", help="Directory of .mthds bundles to load (repeatable)."),
    ] = None,
) -> None:
    """Write the closure's I/O contracts, input form and output form, keyed by pipe ref, as one JSON document."""
    make_pipelex_for_cli(context=ErrorContext.VALIDATION, needs_inference=False)

    try:
        # The usage statistics vocabulary names no contracts artifact, so the generation is reported as `other`.
        with get_telemetry_manager().telemetry_context(), CodeGenerationReport(artifact=UsageStatsCodegenArtifact.OTHER) as generation_report:
            tag(name=EventProperty.INTEGRATION, value=IntegrationMode.CLI)
            tag(name=EventProperty.PIPELEX_VERSION, value=get_package_version())
            tag(name=EventProperty.CLI_COMMAND, value=f"{COMMAND} {SUB_COMMAND}")

            # Refused before the method loads, and with no verdict on it: the fault is in the folder the document goes to.
            destination = (
                Path(output).expanduser()
                if output
                else default_output_path_or_exit(
                    base_dir=Path(), relative_path=Path(DEFAULT_CONTRACTS_FILE_NAME), command=f"{COMMAND} {SUB_COMMAND}", exit_code=2
                )
            )

            combined_dirs: list[Path] = [*(paths or []), *(library_dir or [])]
            # The closure's roots as the load resolves them: the paths given, else the default library directories.
            closure_roots, _ = resolve_library_dirs(combined_dirs or None)
            try:
                # Read before the load, which reports a manifest it cannot read as a fault of this host's library.
                manifest = find_method_manifest(library_dirs=closure_roots)
            except MethodEntryError as exc:
                # A negative verdict on the method: its manifest cannot be read.
                typer.secho(f"Cannot write the contracts — {exc.message}", fg=typer.colors.RED, err=True)
                raise typer.Exit(1) from exc
            crate = load_normalized_crate_or_exit(library_dirs=combined_dirs or None)
            generation_report.describe(crate=crate)

            try:
                contracts = build_method_contracts(crate=crate, library_dirs=closure_roots, manifest=manifest)
            except PipeIOContractError as exc:
                # No verdict on the method: it loads, but a pipe's JSON Schema cannot be rendered.
                typer.secho(f"Cannot write the contracts — {exc.message}", fg=typer.colors.RED, err=True)
                raise typer.Exit(2) from exc
            content = contracts.render()
            # Write-if-changed, like `codegen types` and `codegen inputs`: no mtime churn and a truthful verdict
            # when the committed document is already current.
            if failable_load_text_from_path(destination) == content:
                typer.secho(f"Unchanged {destination}", fg=typer.colors.BLUE)
            else:
                ensure_directory_for_file_path(file_path=destination)
                save_text_to_path(text=content, path=destination)
                typer.secho(f"Generated {destination}", fg=typer.colors.GREEN)
    finally:
        Pipelex.teardown_if_needed()
