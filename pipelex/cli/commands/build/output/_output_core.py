from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from posthog import tag

from pipelex.cli.cli_factory import make_pipelex_for_cli
from pipelex.cli.default_output_path import default_output_path_or_exit
from pipelex.cli.error_handlers import (
    ErrorContext,
    handle_model_availability_error,
    handle_model_choice_error,
)
from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.pipes.exceptions import PipeOperatorModelChoiceError
from pipelex.interpreter_hub import get_library_manager, get_required_entry_pipe, resolve_library_dirs, set_current_library
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.pipe_machinery.rendering.output_renderer import render_output
from pipelex.pipe_operators.exceptions import PipeOperatorModelAvailabilityError
from pipelex.pipelex import PACKAGE_VERSION
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_hub import get_telemetry_manager
from pipelex.system.runtime import IntegrationMode
from pipelex.system.telemetry.events import EventProperty
from pipelex.tools.misc.file_utils import (
    ensure_directory_for_file_path,
    save_text_to_path,
)

COMMAND = "build"
SUB_COMMAND_OUTPUT = "output"


def default_output_file_name(*, output_format: ConceptRepresentationFormat) -> str:
    """The file an output representation goes to when the caller names none."""
    match output_format:
        case ConceptRepresentationFormat.JSON:
            return "output.json"
        case ConceptRepresentationFormat.PYTHON:
            return "output.py"
        case ConceptRepresentationFormat.SCHEMA:
            return "output_schema.json"


async def _generate_output_core(
    *,
    pipe_code: str | None = None,
    bundle_path: Path | None = None,
    output_path: Path | None = None,
    default_output_dir: Path | None = None,
    output_format: ConceptRepresentationFormat = ConceptRepresentationFormat.JSON,
    library_dir: list[str] | None = None,
) -> None:
    """Core logic for generating output representation for a pipe.

    The file goes to ``output_path``, else into ``default_output_dir`` (a method's folder), else beside the bundle,
    else under ``results/``. A default path a symbolic link takes out of its folder is refused.
    """
    if bundle_path:
        try:
            # The bundle loads in one library with the method's whole folder and the -L directories, as `run bundle`
            # loads it, so a concept or a pipe it takes from a sibling bundle of its method resolves.
            validate_bundle_result = await validate_bundle(
                mthds_file_path=bundle_path,
                library_dirs=[Path(one_dir) for one_dir in library_dir] if library_dir else None,
            )
            bundle_blueprint = validate_bundle_result.blueprints[0]
            if not pipe_code:
                main_pipe_code = bundle_blueprint.main_pipe
                if not main_pipe_code:
                    msg = (
                        f"Bundle '{bundle_path}' does not declare a main_pipe. In order to build output for a bundle, "
                        "you must specify a main pipe in the bundle itself or specify a pipe code in the command line using the --pipe option."
                    )
                    typer.secho(msg, fg=typer.colors.RED, err=True)
                    raise typer.Exit(1) from ValueError(msg)
                typer.echo(f"Using main pipe '{main_pipe_code}' from bundle '{bundle_path}'")
                pipe_code = main_pipe_code
            else:
                typer.echo(f"Using pipe '{pipe_code}' from bundle '{bundle_path}'")
        except FileNotFoundError as exc:
            typer.secho(f"Failed to load bundle '{bundle_path}': {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc
        except ValidateBundleError as exc:
            typer.secho(f"Failed to load bundle '{bundle_path}': {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc
    else:
        # No bundle: the pipe named is found in the library directories, a method's folder among them.
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        set_current_library(library_id=library_id)
        effective_dirs, _ = resolve_library_dirs(library_dir)
        if effective_dirs:
            # In a worker thread, off the event loop, as every load reached from asynchronous code.
            await run_method_load(library_manager.load_libraries, library_id=library_id, library_dirs=effective_dirs)
        if not pipe_code:
            typer.secho("Failed to build output: no pipe code specified", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)

    try:
        the_pipe = get_required_entry_pipe(pipe_code=pipe_code)
    except Exception as exc:
        # CLI command boundary: any failure resolving the pipe is reported to the user and exits via typer.Exit.
        typer.secho(f"Error: Failed to resolve pipe '{pipe_code}': {exc}", fg=typer.colors.RED)
        raise typer.Exit(1) from exc

    try:
        output_str = render_output(the_pipe, output_format=output_format)
    except ValueError as exc:
        typer.secho(str(exc), fg=typer.colors.YELLOW)
        raise typer.Exit(0) from exc
    except Exception as exc:
        # CLI command boundary: any failure generating the output is reported to the user and exits via typer.Exit.
        typer.secho(f"Error generating output: {exc}", fg=typer.colors.RED)
        raise typer.Exit(1) from exc

    final_output_path: Path
    output_dir = default_output_dir or (bundle_path.parent if bundle_path else None)
    if output_path:
        final_output_path = output_path
    else:
        default_file_name = default_output_file_name(output_format=output_format)
        final_output_path = default_output_path_or_exit(
            base_dir=output_dir or Path(),
            relative_path=Path(default_file_name) if output_dir else Path("results") / default_file_name,
            command=f"{COMMAND} {SUB_COMMAND_OUTPUT}",
        )

    try:
        ensure_directory_for_file_path(file_path=final_output_path)
        save_text_to_path(text=output_str, path=final_output_path)
        typer.secho(f"Generated output file: {final_output_path}", fg=typer.colors.GREEN)
    except Exception as exc:
        # CLI command boundary: any failure writing the file is reported to the user and exits via typer.Exit.
        typer.secho(f"Error saving file: {exc}", fg=typer.colors.RED)
        raise typer.Exit(1) from exc


def execute_generate_output(
    *,
    pipe_code: str | None,
    bundle_path: Path | None,
    output_path: Path | None,
    output_format: ConceptRepresentationFormat,
    default_output_dir: Path | None = None,
    library_dir: list[str] | None = None,
    telemetry_command_label: str = f"{COMMAND} {SUB_COMMAND_OUTPUT}",
) -> None:
    """Synchronous entry point wrapping the async output generation with Pipelex setup/teardown."""
    pipelex_instance = make_pipelex_for_cli(context=ErrorContext.VALIDATION_BEFORE_BUILD_OUTPUT, library_dirs=library_dir, needs_inference=False)

    try:
        with get_telemetry_manager().telemetry_context():
            tag(name=EventProperty.INTEGRATION, value=IntegrationMode.CLI)
            tag(name=EventProperty.PIPELEX_VERSION, value=PACKAGE_VERSION)
            tag(name=EventProperty.CLI_COMMAND, value=telemetry_command_label)

            asyncio.run(
                _generate_output_core(
                    pipe_code=pipe_code,
                    bundle_path=bundle_path,
                    output_path=output_path,
                    default_output_dir=default_output_dir,
                    output_format=output_format,
                    library_dir=library_dir,
                )
            )

    except PipeOperatorModelChoiceError as exc:
        handle_model_choice_error(exc, context=ErrorContext.BUILD)

    except PipeOperatorModelAvailabilityError as exc:
        handle_model_availability_error(exc, context=ErrorContext.BUILD)

    finally:
        pipelex_instance.teardown()
