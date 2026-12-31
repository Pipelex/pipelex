from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import typer
from posthog import tag
from rich.markup import escape

from pipelex import log
from pipelex.base_exceptions import PipelexError
from pipelex.cli.cli_factory import make_pipelex_for_cli
from pipelex.cli.commands.run._inputs_file_loader import DetectedInputsFile, load_inputs_dict_from_bytes, load_inputs_dict_from_path
from pipelex.cli.commands.run._inputs_path_resolver import resolve_inputs_paths
from pipelex.cli.commands.run._main_stuff_file import save_main_stuff_file
from pipelex.cli.commands.run._run_output_folder import make_run_output_folder, run_output_label, write_method_tree_record
from pipelex.cli.deck_notice import warn_if_deck_stale
from pipelex.cli.error_handlers import (
    ErrorContext,
    handle_dedicated_failure_panel,
    handle_model_availability_error,
    handle_model_choice_error,
    handle_validate_bundle_error,
    is_traceback_requested,
    print_failure_problem,
    print_traceback_if_requested,
)
from pipelex.config import get_config
from pipelex.core.concepts.exceptions import ConceptValueError
from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.memory.absence_render import build_absence_json, build_absence_markdown
from pipelex.core.pipes.exceptions import PipeOperatorModelChoiceError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.output_html import render_output_html
from pipelex.core.stuffs.refused_rendering import render_output_json, rendered_or_refusal
from pipelex.core.stuffs.stored_value_output import (
    OutputLoad,
    load_stored_values_of_output,
    render_reference_form_json,
    render_unloaded_output_html,
    render_unloaded_output_markdown,
    render_unloaded_output_viewer,
)
from pipelex.core.stuffs.stuff_viewer import render_stuff_viewer
from pipelex.errors.failure_problem import failure_log_fields
from pipelex.graph.graph_factory import generate_graph_outputs, save_graph_outputs_to_dir
from pipelex.interpreter_hub import clear_current_library, get_concept_library, get_library_manager
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.exceptions import PipeOperatorModelAvailabilityError
from pipelex.pipe_run.exceptions import MissingItemFailureError
from pipelex.pipe_run.missing_item_failure import values_for_a_field
from pipelex.pipelex import Pipelex
from pipelex.pipeline.exceptions import PipelineExecutionError, ValidateBundleError
from pipelex.pipeline.execution_seams import acquire_library
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.reporting.cost_report_renderer import render_cost_report_for_output
from pipelex.runtime_hub import get_console, get_error_console, get_storage_provider, get_telemetry_manager
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.runtime import IntegrationMode
from pipelex.system.telemetry.events import EventProperty
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsMethodSource
from pipelex.system.usage_stats.usage_stats_runs import method_source_scope
from pipelex.tools.log.log_redaction import escape_control_characters
from pipelex.tools.misc.exceptions import JsonTypeError, TomlError
from pipelex.tools.misc.json_utils import save_as_json_to_path
from pipelex.tools.misc.package_utils import get_package_version
from pipelex.tools.tabular.csv_codec import assert_supported_table_suffix, csv_from_list_content, flat_field_names
from pipelex.tools.tabular.exceptions import CsvError

if TYPE_CHECKING:
    from mthds.method_tree.models import MethodTree

    from pipelex.core.concepts.concept import Concept
    from pipelex.core.stuffs.stuff_content import StuffContent
    from pipelex.libraries.method_tree_listing import MethodTreeListing

COMMAND = "run"
_WORKING_MEMORY_FILENAME = "working_memory.json"
_RESULT_LINE_FILENAME = "result_line.txt"
"""The file of a run's output folder holding its result line, when it has one."""
_RUN_WRITTEN_FILENAMES = frozenset({_WORKING_MEMORY_FILENAME, _RESULT_LINE_FILENAME})
"""The files a run writes into its output folder after the main output's own file, which that file never takes the name of."""


def validate_run_flag_combination(*, dry_run: bool, mock_usage: bool, mock_inputs: bool) -> None:
    """Reject illegal ``--dry-run`` / ``--mock-usage`` / ``--mock-inputs`` combinations.

    Single owner of which run-flag combinations are legal, shared by the ``pipe`` / ``method`` / ``bundle``
    run subcommands so they can't drift:

    - ``--mock-inputs`` requires ``--dry-run`` — it synthesizes missing required inputs for a dry
      run; a live run must be fed real inputs.
    - ``--mock-usage`` (hidden test trigger) requires ``--dry-run`` — it is a sub-flag of the dry
      run (non-zero synthetic usage so the cost report renders); on a live run it is a contract
      violation.

    Prints the offending combination to stderr and raises ``typer.Exit(1)``; returns ``None`` when the
    combination is legal.
    """
    if mock_inputs and not dry_run:
        typer.secho("Failed to run: --mock-inputs requires --dry-run", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    if mock_usage and not dry_run:
        typer.secho("Failed to run: --mock-usage requires --dry-run", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)


class LoadedRunInputs(NamedTuple):
    """A run's inputs as `--inputs` gave them, and the directory their relative file paths resolve against."""

    pipeline_inputs: dict[str, Any] | None
    #: The inputs file's directory, `None` for inline JSON, which has no file to anchor to.
    inputs_base_dir: Path | None


def load_run_inputs(*, inputs: str | DetectedInputsFile | None) -> LoadedRunInputs:
    """Load a run's inputs, their relative `url` paths resolved against the inputs file's directory.

    `inputs` is `--inputs` as given, inline JSON (a `{` prefix) or a JSON or TOML file, read as given, a link
    followed, or the inputs file auto-detection found in a bundle directory, parsed from the bytes it read without
    following a link and never opened again. Shared by local and hosted runs, so both read the same inputs the same way.

    Raises:
        typer.Exit: If the inputs cannot be read or parsed, after printing why.
    """
    if isinstance(inputs, DetectedInputsFile):
        return _load_run_inputs_file(inputs_path=inputs.path, label=str(inputs.path), data=inputs.data)
    if not inputs:
        return LoadedRunInputs(pipeline_inputs=None, inputs_base_dir=None)
    if inputs.startswith("{"):
        try:
            inline_inputs: dict[str, Any] = json.loads(inputs)
        except json.JSONDecodeError as json_decode_exc:
            print_traceback_if_requested(console=get_error_console())
            typer.secho(f"Failed to parse inline JSON inputs: {json_decode_exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from json_decode_exc
        # Inline JSON has no file to anchor relative paths to.
        return LoadedRunInputs(pipeline_inputs=inline_inputs, inputs_base_dir=None)
    # expanduser so a quoted / `=`-form `~/inputs.json` resolves to the home dir, not a
    # literal `~` component (unquoted `~` is shell-expanded, but the quoted/`=` forms are not).
    return _load_run_inputs_file(inputs_path=Path(inputs).expanduser(), label=inputs, data=None)


def _load_run_inputs_file(*, inputs_path: Path, label: str, data: bytes | None) -> LoadedRunInputs:
    """Load an inputs file: from `data` when auto-detection read it, else by reading the file, a link followed.

    `label` names the file in what is printed: the `--inputs` value as given, or the auto-detected path.

    Raises:
        typer.Exit: If the file cannot be read or parsed, after printing why.
    """
    try:
        pipeline_inputs = load_inputs_dict_from_path(inputs_path) if data is None else load_inputs_dict_from_bytes(data=data, path=inputs_path)
        # Resolve relative url paths against the inputs file's parent directory. The same
        # directory is threaded to the runner as inputs_base_dir so the shaper can resolve
        # bare relative file-ish / CSV strings (whose declared concept the CLI cannot see).
        inputs_base_dir = inputs_path.parent.resolve()
        pipeline_inputs = resolve_inputs_paths(pipeline_inputs, base_dir=inputs_base_dir)
        typer.echo(f"Loaded inputs from: {label}")
    except FileNotFoundError as file_not_found_exc:
        print_traceback_if_requested(console=get_error_console())
        typer.secho(f"Failed to load input file '{label}': file not found", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from file_not_found_exc
    except json.JSONDecodeError as json_decode_exc:
        print_traceback_if_requested(console=get_error_console())
        typer.secho(f"Failed to parse input file '{label}': invalid JSON: {json_decode_exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from json_decode_exc
    except JsonTypeError as json_type_error_exc:
        print_traceback_if_requested(console=get_error_console())
        typer.secho(f"Failed to parse input file '{label}': must be a valid JSON dictionary", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from json_type_error_exc
    except TomlError as toml_error_exc:
        print_traceback_if_requested(console=get_error_console())
        typer.secho(f"Failed to parse input file: {toml_error_exc.message}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from toml_error_exc
    return LoadedRunInputs(pipeline_inputs=pipeline_inputs, inputs_base_dir=inputs_base_dir)


def _resolve_row_model_for_empty_result(
    *,
    concept: Concept,
    bundle_path: str | None,
    mthds_content: str | None,
    library_dir: list[str] | None,
    tree_listing: MethodTreeListing | None,
) -> type[StuffContent]:
    """Resolve the CSV row model for a run that produced no rows, by reloading its bundle.

    A run whose main output is an empty list leaves no instance to read the row class off, and the
    run's own library — which owned the ClassRegistry holding its generated structure classes — is
    torn down by the time ``--save-csv`` runs. Reloading the same bundle into a throwaway library
    regenerates the declared concept's structure class under the same name and fields, which is what
    the header needs. The load inputs are the ones handed to the runner just above, and so is the run's
    tree listing, so the two load the same trees without listing them again. The library is torn
    down again immediately; only the resolved class survives.
    """
    library_id, _main_pipe = acquire_library(
        library_id="",
        library_dirs=library_dir,
        mthds_contents=[mthds_content] if mthds_content else None,
        bundle_uris=[bundle_path] if bundle_path else None,
        tree_listing=tree_listing,
    )
    try:
        return get_concept_library().get_structure_class(concept=concept)
    finally:
        clear_current_library()
        get_library_manager().teardown(library_id=library_id)


async def _execute_run(
    *,
    pipe_code: str | None,
    bundle_path: str | None,
    inputs: str | DetectedInputsFile | None,
    save_working_memory: bool,
    working_memory_path: str | None,
    save_main_stuff: bool,
    no_pretty_print: bool,
    graph: bool | None,
    graph_full_data: bool | None,
    output_dir: str,
    dry_run: bool,
    mock_usage: bool,
    mock_inputs: bool,
    library_dir: list[str] | None,
    costs: bool | None = None,
    dynamic_output_concept_ref: str | None = None,
    save_csv: str | None = None,
    method_tree: MethodTree | None = None,
    tree_listing: MethodTreeListing | None = None,
    method_address: str | None = None,
) -> None:
    """Core async execution logic for running a pipe.

    Shared between the ``method``, ``pipe`` and ``bundle`` subcommands. ``method_tree`` is the method tree the run
    reads, when the command listed one, recorded as ``method_tree.json`` in the run's output folder, and
    ``tree_listing`` the listing the command listed it through, which the run loads its trees from, so the tree recorded
    is the tree loaded. ``method_address`` is the address of the published package a ``method`` run resolved, when it
    resolved one: the method's identity behind each pipe's ``pipe_id`` (:mod:`pipelex.system.telemetry.pipe_identity`).
    """
    # Fail fast on an unusable --save-csv target BEFORE running the pipeline, so a bad path (empty,
    # or an unsupported suffix like .xlsx) doesn't waste a full inference run. The output-shape and
    # row-flatness checks need the result, so they stay in the save block after execution.
    if save_csv is not None:
        if not save_csv.strip():
            typer.secho("Failed to --save-csv: an empty output path was given.", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        try:
            assert_supported_table_suffix(Path(save_csv))
        except CsvError as exc:
            typer.secho(f"Failed to --save-csv: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc

    # An invalid bundle is refused with the grouped panel `validate` prints, whichever step refuses it:
    # the parse below, or the load at the start of the run.
    bundle_file_path = Path(bundle_path) if bundle_path else None
    library_dir_paths = [Path(one_library_dir) for one_library_dir in library_dir] if library_dir else None

    mthds_content: str | None = None
    if bundle_path:
        try:
            mthds_content = Path(bundle_path).read_text(encoding="utf-8")
            # Use lightweight parsing to extract main_pipe without full validation
            # Full validation happens later during execute
            if not pipe_code:
                with translate_to_validate_bundle_error():
                    bundle_blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source=bundle_path)
                main_pipe_code = bundle_blueprint.main_pipe
                if not main_pipe_code:
                    msg = (
                        f"Bundle '{bundle_path}' does not declare a main_pipe. In order to run a bundle, "
                        "you must specify a main pipe in the bundle itself or specify a pipe code in the command line using the --pipe option."
                    )
                    typer.secho(msg, fg=typer.colors.RED, err=True)
                    raise typer.Exit(1)
                pipe_code = main_pipe_code
        except FileNotFoundError as exc:
            print_traceback_if_requested(console=get_error_console())
            typer.secho(f"Failed to load bundle '{bundle_path}': {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc
        except ValidateBundleError as exc:
            handle_validate_bundle_error(exc, bundle_path=bundle_file_path, library_dirs=library_dir_paths)
    elif not pipe_code:
        typer.secho("Failed to run: no pipe code specified", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    pipeline_inputs, inputs_base_dir = load_run_inputs(inputs=inputs)

    # Determine pipe run mode
    pipe_run_mode = PipeRunMode.DRY if dry_run else None

    # Build effective execution config with CLI overrides
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=graph,
        generate_usage=costs,
        force_include_full_data=graph_full_data,
        mock_inputs=mock_inputs or None,
    )

    try:
        runner = PipelexMTHDSProtocol(
            bundle_uris=[bundle_path] if bundle_path else None,
            pipe_run_mode=pipe_run_mode,
            is_mock_usage=mock_usage,
            execution_config=execution_config,
            library_dirs=library_dir,
            inputs_base_dir=inputs_base_dir,
            # The directories a CLI loads are the caller's own: a refusal there is their invalid bundle.
            library_dirs_are_callers=True,
            method_address=method_address,
        )
        # The CLI reads every bundle it runs from the caller's files; a method it resolved declared its own source first.
        with method_source_scope(source=UsageStatsMethodSource.LOCAL_BUNDLE):
            response = await runner.execute(
                pipe_code=pipe_code,
                mthds_contents=[mthds_content] if mthds_content else None,
                inputs=pipeline_inputs,
                dynamic_output_concept_ref=dynamic_output_concept_ref,
                tree_listing=tree_listing,
            )
        pipe_output = response.pipe_output
        run_read_scope = runner.read_scope
    except ValidateBundleError as exc:
        # The run refused the bundle while loading it, before any pipe ran.
        handle_validate_bundle_error(exc, bundle_path=bundle_file_path, library_dirs=library_dir_paths)
    except PipelineExecutionError as exc:
        # A failure whose cause has a dedicated panel (a model that is not available, a model choice
        # that cannot be read) renders it: the panel names the pipe that failed, the model and the stack.
        handle_dedicated_failure_panel(error=exc, context=ErrorContext.PIPE_RUN)
        print_traceback_if_requested(console=get_error_console())
        # The message names the pipe that failed and its path; the pipeline named first is the entry pipe. The problem
        # is the root fault's, located at the failing pipe, with its code and next step.
        entry_pipe_code = exc.pipe_stack[0] if exc.pipe_stack else exc.pipe_code
        print_failure_problem(console=get_error_console(), title=f"Failed to execute pipeline '{entry_pipe_code}'", error=exc)
        raise typer.Exit(1) from exc
    except PipelexError as exc:
        # The report goes to stderr, as every failure's does: stdout is the run's output.
        error_console = get_error_console()
        print_traceback_if_requested(console=error_console)
        print_failure_problem(console=error_console, title=f"Failed to execute pipeline '{pipe_code or bundle_path}'", error=exc)
        raise typer.Exit(1) from exc

    # Pretty print the resolved main result unless disabled or in dry run mode. A completed run
    # always resolves its declared output: a value or a recorded absence.
    main_resolved = pipe_output.working_memory.resolve_main_stuff()
    # The output's stored values are loaded before anything prints or saves it, under the run's own read scope: a value
    # that cannot be loaded, such as a local file that is gone, prints its description and saves as its reference.
    is_pretty_printed = not no_pretty_print and not dry_run
    output_load = OutputLoad(is_loaded=True)
    if not isinstance(main_resolved, AbsenceRecord) and (is_pretty_printed or save_main_stuff):
        output_load = await load_stored_values_of_output(
            content=main_resolved.content, read_scope=run_read_scope, storage_provider=get_storage_provider()
        )
    if output_load.refusal is not None and not is_pretty_printed:
        typer.secho(output_load.refusal, fg=typer.colors.YELLOW, err=True)
    if is_pretty_printed:
        if isinstance(main_resolved, AbsenceRecord):
            get_console().print(
                f"Final output of pipe [red]{pipe_code}[/red] resolved absent: {escape(main_resolved.origin().reason)}",
            )
        elif output_load.refusal is not None:
            # What prints is the refusal and what each stored value is, never the values themselves.
            get_console().print(
                render_unloaded_output_markdown(content=main_resolved.content, refusal=output_load.refusal), markup=False, emoji=False
            )
        else:
            title = f"Final output of pipe [red]{pipe_code}[/red]"
            main_resolved.pretty_print_stuff(title=title)

    # Determine if we need an output directory
    output_path: Path | None = None
    graph_spec = pipe_output.graph_spec
    needs_output_path = (graph_spec is not None) or save_main_stuff or save_working_memory

    if needs_output_path:
        # Named after the pipe's own code: a qualified `domain.pipe_code` keeps its domain out of the folder's name.
        output_path = make_run_output_folder(output_dir=Path(output_dir), label=run_output_label(pipe_ref=pipe_code))

    # The method tree the run read, recorded beside its outputs: its digest names the exact files of the method.
    method_tree_record_path: Path | None = None
    if output_path is not None and method_tree is not None:
        method_tree_record_path = write_method_tree_record(output_path=output_path, method_tree=method_tree)

    # Save graph outputs if requested
    saved_graphs: list[str] = []
    if graph_spec:
        if not output_path:
            typer.secho("Failed to save graphs: no output directory specified", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)

        graph_outputs = await generate_graph_outputs(
            graph_spec=graph_spec,
            graph_config=execution_config.graph,
            pipe_code=pipe_code,
            pipe_io_artifacts=pipe_output.pipe_io_artifacts,
            method_sources=pipe_output.method_sources,
        )

        saved_graph_files = save_graph_outputs_to_dir(graph_outputs=graph_outputs, output_dir=output_path)
        for output_type in saved_graph_files:
            if "mermaidflow" in output_type and "mermaidflow" not in saved_graphs:
                saved_graphs.append("mermaidflow")
            elif "reactflow" in output_type and "reactflow" not in saved_graphs:
                saved_graphs.append("reactflow")

    # Save main_stuff files if enabled. An absent main output saves the explicit absence
    # artifact (json + md, no interactive viewer — nothing to view), never value renders.
    saved_main_stuff_formats: list[str] = []
    saved_main_stuff_file: Path | None = None
    if save_main_stuff and output_path:
        if isinstance(main_resolved, AbsenceRecord):
            absence_json_path = output_path / "main_stuff.json"
            absence_json_path.write_text(build_absence_json(main_resolved), encoding="utf-8")
            saved_main_stuff_formats.append("json")

            absence_md_path = output_path / "main_stuff.md"
            absence_md_path.write_text(build_absence_markdown(main_resolved), encoding="utf-8")
            saved_main_stuff_formats.append("md")
        else:
            main_stuff = main_resolved
            main_stuff_json: str
            main_stuff_md: str
            main_stuff_html: str
            main_stuff_viewer: str
            if output_load.is_loaded:
                main_stuff_json = await render_output_json(content=main_stuff.content)
                main_stuff_md = await rendered_or_refusal(render=main_stuff.content.rendered_markdown_async(), is_html=False)
                main_stuff_html = await rendered_or_refusal(render=render_output_html(content=main_stuff.content), is_html=True)
                main_stuff_viewer = await rendered_or_refusal(render=render_stuff_viewer(main_stuff), is_html=True)
            else:
                if output_load.refusal is None:
                    typer.secho(
                        "The output holds stored values that could not be loaded: its files describe them and its JSON keeps their references.",
                        fg=typer.colors.YELLOW,
                        err=True,
                    )
                main_stuff_json = render_reference_form_json(content=main_stuff.content)
                main_stuff_md = render_unloaded_output_markdown(content=main_stuff.content, refusal=output_load.refusal)
                main_stuff_html = render_unloaded_output_html(content=main_stuff.content, refusal=output_load.refusal)
                main_stuff_viewer = render_unloaded_output_viewer(content=main_stuff.content, title=main_stuff.title, refusal=output_load.refusal)
            main_stuff_json_path = output_path / "main_stuff.json"
            main_stuff_json_path.write_text(main_stuff_json, encoding="utf-8")
            saved_main_stuff_formats.append("json")

            main_stuff_md_path = output_path / "main_stuff.md"
            main_stuff_md_path.write_text(main_stuff_md, encoding="utf-8")
            saved_main_stuff_formats.append("md")

            main_stuff_html_path = output_path / "main_stuff.html"
            main_stuff_html_path.write_text(main_stuff_html, encoding="utf-8")
            saved_main_stuff_formats.append("html")

            main_stuff_viewer_path = output_path / "main_stuff_viewer.html"
            main_stuff_viewer_path.write_text(main_stuff_viewer, encoding="utf-8")
            saved_main_stuff_formats.append("html_viewer")

            # A Document or Image main output also lands as the file itself, under its own name. A dry run
            # produced a placeholder, not a file, so there is nothing to copy.
            if not dry_run:
                try:
                    saved_main_stuff_file = await save_main_stuff_file(
                        content=main_stuff.content, output_dir=output_path, reserved_names=_RUN_WRITTEN_FILENAMES
                    )
                except (PipelexError, OSError, ValueError) as file_exc:
                    typer.secho(f"Could not copy the main output's file into {output_path}: {file_exc}", fg=typer.colors.YELLOW, err=True)

    # The run's result line, the one line wording what it produced (spec: manifest-format.md, "Result Line"), is
    # kept beside the output's files and shown to the person who ran it.
    # The file keeps the line as the run gave it; the terminal reads it with its control characters escaped, since the
    # line words the method's output and an escape sequence in it would drive the terminal (colours, cursor moves, an OSC
    # clipboard write). A dry run's line words mock values, so the terminal says so.
    saved_result_line = False
    if pipe_output.result_line is not None:
        if output_path:
            try:
                (output_path / _RESULT_LINE_FILENAME).write_text(f"{pipe_output.result_line}\n", encoding="utf-8")
                saved_result_line = True
            except OSError as write_exc:
                typer.secho(f"Could not save the result line into {output_path}: {write_exc}", fg=typer.colors.YELLOW, err=True)
        shown_result_line = escape_control_characters(text=pipe_output.result_line)
        if dry_run:
            typer.secho(f"Result (dry run, from mock values): {shown_result_line}", fg=typer.colors.YELLOW, err=True)
        else:
            typer.secho(f"Result: {shown_result_line}", fg=typer.colors.GREEN, err=True)

    # Save working memory to JSON if enabled
    working_memory_output_path: str | None = None
    if save_working_memory and output_path:
        if working_memory_path:
            working_memory_output_path = working_memory_path
        else:
            working_memory_output_path = str(output_path / _WORKING_MEMORY_FILENAME)
        working_memory_dict = pipe_output.working_memory.smart_dump()
        save_as_json_to_path(object_to_save=working_memory_dict, path=Path(working_memory_output_path))

    # Save main_stuff as CSV if requested. CQ1: write to the literal <path> (cwd-relative),
    # NOT resolved under --output-dir. Requires the main stuff to be a flat list (e.g. PersonSummary[]);
    # the codec rejects a non-flat row concept with a clear CsvFlatnessError.
    if save_csv is not None:
        # The path string and its suffix were already validated up front (fail-fast, before the run).
        if isinstance(main_resolved, AbsenceRecord):
            typer.secho(
                f"Failed to --save-csv: the main output resolved absent ({main_resolved.origin().reason}). "
                "CSV output requires the pipe to produce a flat list (e.g. 'PersonSummary[]').",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(1)
        csv_main_stuff = main_resolved
        csv_content = csv_main_stuff.content
        if not isinstance(csv_content, ListContent):
            typer.secho(
                f"Failed to --save-csv: the main stuff is a {type(csv_content).__name__}, not a list. "
                "CSV output requires the pipe to produce a flat list (e.g. 'PersonSummary[]').",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(1)
        # A row cannot say that an item is missing, so the rows are those of the items that exist, and a failed one is refused.
        try:
            listed_rows = values_for_a_field(content=cast("ListContent[StuffContent]", csv_content), list_label="the main output")
            csv_list_content = cast("ListContent[StuffContent]", listed_rows)
        except MissingItemFailureError as exc:
            typer.secho(
                f"Failed to --save-csv: {exc} The JSON output holds every item, and the reason each missing one is missing.",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(1) from exc
        # expanduser so a quoted/`=`-form `~/out.csv` writes to the home dir, not a literal `./~` dir.
        csv_path = Path(save_csv).expanduser()
        # A CSV-save failure (output concept with no structure class, non-flat output, a failed bundle
        # reload, write error) is framed as a --save-csv failure, not a pipeline failure — the pipeline
        # already succeeded. Every PipelexError raised in this block (the codec's CsvError, a reload's
        # LibraryError) would otherwise read as "Failed to execute pipeline" under execute_run's generic
        # `except PipelexError`; ConceptValueError (a ValueError) and OSError would escape as a raw traceback.
        try:
            # Resolving the row model is the one post-run step that needs the run's library, and
            # `runner.execute` tore that library down on its way out — along with the ClassRegistry its
            # dynamically generated structure classes were registered in. So there is no ambient registry
            # left to resolve `<domain>__<Concept>` by name against, and the model is recovered two ways:
            # from the rows the run produced (each is an instance of exactly the class the pipeline
            # structured its output into), and — for an empty result, which has no instance to ask —
            # by reloading the bundle into a throwaway library just long enough to resolve the declared
            # concept's class. The reload is what keeps `--save-csv` writing a correct header-only file
            # for a run that produced no rows. Its failures are ConceptValueError/PipelexError, framed as
            # a save-csv failure by the guard below rather than escaping as a pipeline failure.
            csv_row_model: type[StuffContent]
            if csv_list_content.items:
                csv_row_model = type(csv_list_content.items[0])
            else:
                # The reload is a whole library load, opened, read and torn down in a worker thread, off the event loop.
                csv_row_model = await run_method_load(
                    _resolve_row_model_for_empty_result,
                    concept=csv_main_stuff.concept,
                    bundle_path=bundle_path,
                    mthds_content=mthds_content,
                    library_dir=library_dir,
                    tree_listing=tree_listing,
                )
            # Validate the row flatness BEFORE touching the filesystem, so a non-flat output leaves no
            # directory behind (the suffix was already validated up front).
            flat_field_names(csv_row_model)
            # CQ1: write to the literal cwd-relative path, but still create its parent dirs so a
            # nested target (e.g. reports/2026/out.csv) doesn't fail late after the run completed.
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            csv_from_list_content(csv_list_content, row_model=csv_row_model, path=csv_path)
        except (ConceptValueError, PipelexError, OSError) as csv_exc:
            typer.secho(f"Failed to --save-csv to '{save_csv}': {csv_exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from csv_exc

    # Render the end-of-run cost report from the usage assembled onto pipe_output (event-sourced).
    # The gate is read off the output itself — pipe_output.tokens_usages is None exactly when cost
    # reporting was off for this run — so the submitter no longer re-derives it from config. Channels
    # (console / CSV) follow the reporting config (D6).
    render_cost_report_for_output(pipe_output)

    # Print completion recap
    console = get_console()
    if dry_run:
        console.print("\n[yellow]✓[/yellow] [bold]Dry run completed successfully[/bold]")
    else:
        console.print("\n[green]✓[/green] [bold]Pipeline execution completed successfully[/bold]")
    # Paths are escaped: a file name or an --output-dir can hold brackets, which Rich would read as markup.
    if output_path:
        console.print(f"  Output saved to [bold magenta]{escape(str(output_path))}[/bold magenta]:")
        if saved_graphs:
            console.print(f"    [green]✓[/green] graphs: {', '.join(saved_graphs)}")
        if saved_main_stuff_formats:
            console.print(f"    [green]✓[/green] main_stuff: {', '.join(saved_main_stuff_formats)}")
        if saved_main_stuff_file:
            console.print(f"    [green]✓[/green] file: [bold magenta]{escape(str(saved_main_stuff_file))}[/bold magenta]")
        if saved_result_line:
            console.print(f"    [green]✓[/green] {_RESULT_LINE_FILENAME}")
        if working_memory_output_path:
            if Path(working_memory_output_path).is_relative_to(output_path):
                console.print(f"    [green]✓[/green] {_WORKING_MEMORY_FILENAME}")
            else:
                console.print(f"    [green]✓[/green] working_memory: {escape(working_memory_output_path)}")
        if method_tree_record_path:
            console.print(f"    [green]✓[/green] {method_tree_record_path.name}")
    if method_tree is not None:
        console.print(f"  Method tree: {escape(method_tree.digest)}, {len(method_tree.files)} files")
    # CSV output is written to a literal cwd-relative path (CQ1), independent of --output-dir.
    if save_csv is not None:
        console.print(f"  [green]✓[/green] CSV saved to [bold magenta]{escape(save_csv)}[/bold magenta]")


def execute_run(
    *,
    pipe_code: str | None,
    bundle_path: str | None,
    inputs: str | DetectedInputsFile | None,
    save_working_memory: bool,
    working_memory_path: str | None,
    save_main_stuff: bool,
    no_pretty_print: bool,
    graph: bool | None,
    graph_full_data: bool | None,
    output_dir: str,
    dry_run: bool,
    mock_usage: bool,
    mock_inputs: bool,
    library_dir: list[str] | None,
    costs: bool | None = None,
    telemetry_command_label: str = COMMAND,
    orchestrator: str | None = None,
    dynamic_output_concept_ref: str | None = None,
    save_csv: str | None = None,
    method_tree: MethodTree | None = None,
    tree_listing: MethodTreeListing | None = None,
    method_address: str | None = None,
) -> None:
    """Synchronous entry point that wraps the async execution with Pipelex setup/teardown.

    Shared between the ``method``, ``pipe`` and ``bundle`` subcommands, for a run that executes on this machine. It
    prints the deck staleness notice, which the root callback leaves to it: only a local run reads the deck.
    ``inputs`` is ``--inputs`` as given, or the inputs file ``run bundle`` auto-detected (see ``load_run_inputs``).
    ``tree_listing`` is the listing the command listed ``method_tree`` through, which the run loads its trees from.
    ``method_address`` is the address of the published package a ``method`` run resolved, or ``None``.
    """
    warn_if_deck_stale()
    # A dry run makes no inference call, so it must not demand credentials: `needs_inference=False`
    # forces every run to DRY and resolves no backend's credentials, yet keeps every enabled backend
    # with its models, so a dry run resolves model handles exactly as a live run would, whichever keys
    # the machine holds (see docs/features/validation-dry-run.md). This is the same boot
    # `pipelex-agent run --dry-run` uses, so the two CLIs agree.
    make_pipelex_for_cli(
        context=ErrorContext.VALIDATION_BEFORE_PIPE_RUN,
        library_dirs=library_dir,
        needs_inference=not dry_run,
        boot_orchestrator=orchestrator,
    )

    try:
        with get_telemetry_manager().telemetry_context():
            tag(name=EventProperty.INTEGRATION, value=IntegrationMode.CLI)
            tag(name=EventProperty.PIPELEX_VERSION, value=get_package_version())
            tag(name=EventProperty.CLI_COMMAND, value=telemetry_command_label)
            asyncio.run(
                _execute_run(
                    pipe_code=pipe_code,
                    bundle_path=bundle_path,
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
                    dynamic_output_concept_ref=dynamic_output_concept_ref,
                    save_csv=save_csv,
                    method_tree=method_tree,
                    tree_listing=tree_listing,
                    method_address=method_address,
                )
            )

    except PipeOperatorModelChoiceError as exc:
        handle_model_choice_error(exc, context=ErrorContext.PIPE_RUN)

    except PipeOperatorModelAvailabilityError as exc:
        handle_model_availability_error(exc, context=ErrorContext.PIPE_RUN)

    except typer.Exit:
        raise

    except PipelexError as exc:
        error_console = get_error_console()
        print_traceback_if_requested(console=error_console)
        print_failure_problem(console=error_console, title="Failed to execute pipeline", error=exc)
        raise typer.Exit(1) from exc

    except Exception as exc:
        # CLI command root: any unexpected failure is reported to the user and exits non-zero via typer.Exit.
        # The CLI's own output is the failure's problem, the exception's type and its message capped, so the terminal
        # says why the run failed whatever the sink and the level. The log line carries identifiers only, the problem's
        # code and the classes along the chain: an exception's text, and every chained one's, can quote the run's data,
        # a foreign `ValidationError` the values it refused or a method function's exception what it was given. The
        # traceback, which prints every one of those texts, rides the record only under `--traceback`, where the
        # `console` sink renders it under the line and the `json` and `otlp` sinks write it to the log store; printing
        # it on the console as well would show it twice. The console renders no locals unless the configuration asks
        # it to, since they hold the run's working memory.
        problem = print_failure_problem(console=get_error_console(), title="Failed to execute pipeline", error=exc)
        log.error(
            "The pipeline could not be executed",
            fields=failure_log_fields(error=exc, problem=problem),
            include_exception=is_traceback_requested(),
        )
        raise typer.Exit(1) from exc

    finally:
        Pipelex.teardown_if_needed()
