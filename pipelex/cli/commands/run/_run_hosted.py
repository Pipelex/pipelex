"""`pipelex run … --hosted`: run a method on the hosted Pipelex API, without booting the local runtime.

A hosted run needs no provider key and no inference configuration on this machine: it reads the `[run]` setting and
the scan settings from the configuration files, sends the method and its inputs through pipelex-sdk, and writes what
the hosted API returns where a local run writes its own outputs.

A long text of the main output, which the hosted API answers as a stored text's reference, is shown and saved as its
text, `pipelex.hosted.hosted_run` having loaded it. One that could not be loaded is shown and saved as its reference,
and the failure is reported on stderr after the run's outputs, as a local run describes a stored value it cannot load
rather than failing a run that succeeded.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import typer
from mthds.protocol.exceptions import PipelineRequestError
from pipelex_sdk.absence import absence_reason, read_absence
from rich.markup import escape

from pipelex.base_exceptions import PipelexError
from pipelex.cli.commands.run._run_core import load_run_inputs
from pipelex.cli.commands.run._run_output_folder import make_run_output_folder
from pipelex.cli.error_handlers import handle_validate_bundle_error, print_problem_items, print_problem_rows, print_traceback_if_requested
from pipelex.core.pipes.pipe_io_artifacts import PipeIOArtifacts, render_pipe_io_artifact_files
from pipelex.hosted.client_factory import make_hosted_client
from pipelex.hosted.error_rendering import describe_hosted_error
from pipelex.hosted.exceptions import HostedRunError, HostedRunInterruptedError
from pipelex.hosted.execution import resolve_run_execution
from pipelex.hosted.hosted_run import HostedRunOutcome, HostedRunRequest, RunStartedCallback, run_hosted
from pipelex.hosted.run_config import RunExecution
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.runtime_hub import get_console, get_error_console
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.configuration.config_surface import STALE_CONFIGURATION_MESSAGE
from pipelex.tools.misc.json_utils import save_as_json_to_path
from pipelex.tools.misc.pretty import pretty_print, pretty_print_md

if TYPE_CHECKING:
    from pipelex_sdk.client import PipelexAPIClient
    from pipelex_sdk.errors import StoredTextLoadError

    from pipelex.cli.commands.run._inputs_file_loader import DetectedInputsFile

_NATIVE_TEXT_CONCEPT_REF = "native.Text"
_MAIN_STUFF_NAME = "main_stuff"
_WORKING_MEMORY_FILENAME = "working_memory.json"
_GRAPHSPEC_FILENAME = "graphspec.json"
_FAILURE_HEADING = "Failed to run on the hosted API"
_STORED_TEXT_HEADING = "A stored text of the run's output could not be loaded"
#: The exit status of a command interrupted by Ctrl-C, the shell's 128 + SIGINT, which Typer gives one too.
_INTERRUPTED_EXIT_CODE = 130


def _fail(*, message: str) -> typer.Exit:
    """Print a refusal and hand back the exit to raise."""
    typer.secho(f"Failed to run: {message}", fg=typer.colors.RED, err=True)
    return typer.Exit(1)


def resolve_cli_run_execution(*, hosted: bool | None, base_url: str | None, workspace: str | None) -> RunExecution:
    """Where this `pipelex run` executes: `--hosted`/`--local`, else `[run] execution`, else local.

    `--base-url` names the hosted API to call and `--workspace` the workspace of a hosted run, so either is refused on a
    run that executes locally rather than ignored. An empty `--workspace`, such as an unset variable's, is refused too,
    rather than read as absent, which would run in another workspace than the one meant.

    Raises:
        typer.Exit: If the configuration cannot be read, `--base-url` or `--workspace` is given to a local run, or
            `--workspace` is empty.
    """
    try:
        execution = resolve_run_execution(requested=RunExecution.from_hosted_flag(hosted=hosted))
    except PipelexError as exc:
        print_traceback_if_requested(console=get_error_console())
        raise _fail(message=exc.message) from exc
    if base_url is not None and not execution.is_hosted:
        msg = "--base-url names the hosted API a hosted run calls, and this run executes locally. Add --hosted, or drop --base-url."
        raise _fail(message=msg)
    if workspace is not None and not execution.is_hosted:
        msg = "--workspace names the workspace a hosted run goes in, and this run executes locally. Add --hosted, or drop --workspace."
        raise _fail(message=msg)
    if workspace is not None and not workspace.strip():
        msg = "--workspace is empty. Give the workspace's id (ws_…), or drop --workspace."
        raise _fail(message=msg)
    return execution


def refuse_local_only_flags(
    *,
    dry_run: bool,
    mock_usage: bool,
    mock_inputs: bool,
    orchestrator: str | None,
    save_csv: str | None,
    costs: bool | None,
    graph_full_data: bool | None,
) -> None:
    """Refuse the flags that steer this machine's runtime, which a hosted run never boots.

    Raises:
        typer.Exit: If any of them is given, naming each and `--local`.
    """
    named: list[str] = []
    if dry_run:
        named.append("--dry-run")
    if mock_usage:
        named.append("--mock-usage")
    if mock_inputs:
        named.append("--mock-inputs")
    if orchestrator is not None:
        named.append("--orchestrator")
    if save_csv is not None:
        named.append("--save-csv")
    if costs is not None:
        named.append("--costs/--no-costs")
    if graph_full_data is not None:
        named.append("--graph-full-data/--graph-no-data")
    if named:
        msg = f"{', '.join(named)} only apply to a run on this machine, and this run executes on the hosted API. Pass --local to run it here."
        raise _fail(message=msg)


def _print_hosted_failure(
    *, error: PipelineRequestError | HostedRunError, credential_sent: bool, workspace_id: str | None, heading: str = _FAILURE_HEADING
) -> None:
    """Print a hosted run's failure as its problem, the one the agent CLI reports (`pipelex.hosted.error_rendering`).

    The heading, the error's own sentence when it says what the problem does not, then the problem's rows: its title,
    its detail, its next step, its code with its domain and its retry verdict, where it happened, the request and the
    run, so a run that failed, outlived the wait, was lost on the way or was left running by an interruption can be
    looked up. Its faults follow, one per line with its code, its sentence and where, each naming its file when the
    hosted API was told it, then the failed run's own problem when the run started and failed, and the advice
    pipelex's own error gives as a tip.

    Args:
        error: The failure.
        credential_sent: Whether the run's requests carried a key, which tells a refused key from a missing one.
        workspace_id: The workspace the run named, `None` when it named none.
        heading: The headline, which names what failed.
    """
    view = describe_hosted_error(error=error, credential_sent=credential_sent, workspace_id=workspace_id)
    # On stderr, as every failure's report: stdout is the run's output.
    console = get_error_console()
    console.print(f"\n[bold red]{escape(heading)}[/bold red]\n")
    # The sentence and the advice are plain text, so they are escaped before Rich reads markup in them.
    printed_message = escape(view.message) if view.message else None
    printed_tip = escape(view.advice) if view.advice else None
    if printed_message is not None:
        console.print(f"  {printed_message}\n")
    print_problem_rows(console=console, problem=view.problem, error_message=printed_message, tip=printed_tip)
    print_problem_items(console=console, problem=view.problem)
    run_error = view.problem.run_error
    if run_error is not None:
        console.print("[bold]The run's own problem[/bold]\n")
        print_problem_rows(console=console, problem=run_error, error_message=printed_message, tip=None)
        print_problem_items(console=console, problem=run_error)
    if printed_tip is not None:
        console.print(f"[bold green]💡 Tip:[/bold green] {printed_tip}\n")


def _print_stored_text_failure(*, error: StoredTextLoadError, credential_sent: bool) -> None:
    """Print, on stderr, the stored text of a completed run's output that could not be loaded: where it sits, where it is
    stored, why, and the problem's rows, saying that the output shown and saved holds it as its reference.
    """
    view = describe_hosted_error(error=error, credential_sent=credential_sent)
    console = get_error_console()
    console.print(f"\n[bold yellow]{escape(_STORED_TEXT_HEADING)}[/bold yellow]\n")
    sentence = (
        f"The run completed, but the text at {error.path} in its output, stored at {error.uri}, could not be loaded ({error.reason}). "
        "The output shown and saved holds it as its reference: its url, size, MIME type and preview."
    )
    console.print(f"  {escape(sentence)}\n")
    printed_message = escape(view.message) if view.message else None
    print_problem_rows(console=console, problem=view.problem, error_message=printed_message, tip=None)
    print_problem_items(console=console, problem=view.problem)


async def _start_and_wait(*, client: PipelexAPIClient, request: HostedRunRequest, on_started: RunStartedCallback) -> HostedRunOutcome:
    async with client:
        return await run_hosted(client=client, request=request, on_started=on_started)


def _main_stuff_concept_ref(*, outcome: HostedRunOutcome) -> str | None:
    """The concept of the main output, read from the working memory, where a step that named its output keeps it
    under that name and points the `main_stuff` alias at it.
    """
    working_memory = outcome.results.working_memory
    if working_memory is None:
        return None
    main_stuff_name = working_memory.aliases.get(_MAIN_STUFF_NAME, _MAIN_STUFF_NAME)
    main_stuff = working_memory.root.get(main_stuff_name)
    return main_stuff.concept if main_stuff is not None else None


def _main_text(*, outcome: HostedRunOutcome) -> str | None:
    """The main output's text when it is native Text, which reads best rendered as Markdown.

    A stored text that was loaded is its text here; one that could not be loaded is still its reference, which has no
    `text`, so it is shown and saved as JSON.
    """
    main_stuff = outcome.results.main_stuff
    if _main_stuff_concept_ref(outcome=outcome) != _NATIVE_TEXT_CONCEPT_REF or not isinstance(main_stuff, dict):
        return None
    text = cast("dict[str, Any]", main_stuff).get("text")
    return text if isinstance(text, str) else None


def bundle_main_pipe_code(*, bundle_path: str, library_dirs: list[str] | None) -> str:
    """The `main_pipe` a bundle declares, read by parsing it here, as a local run reads it when `--pipe` is not given.

    Raises:
        typer.Exit: If the bundle cannot be read, does not parse, or declares no `main_pipe`.
    """
    try:
        mthds_content = Path(bundle_path).read_text(encoding="utf-8")
        with translate_to_validate_bundle_error():
            bundle_blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source=bundle_path)
    except (OSError, UnicodeDecodeError) as exc:
        raise _fail(message=f"could not read the bundle '{bundle_path}': {exc}") from exc
    except ValidateBundleError as exc:
        library_dir_paths = [Path(one_dir) for one_dir in library_dirs] if library_dirs else None
        handle_validate_bundle_error(exc, bundle_path=Path(bundle_path), library_dirs=library_dir_paths)
    if not bundle_blueprint.main_pipe:
        msg = f"the bundle '{bundle_path}' declares no main_pipe. Name the pipe to run with --pipe, or declare a main_pipe in the bundle."
        raise _fail(message=msg)
    return bundle_blueprint.main_pipe


def _print_stale_configuration_warning() -> None:
    """Say which configuration files this run carried forward in memory, and the remedy of each, on stderr.

    A local run boots, and the boot emits the warning the configuration loader parks when it carries a stale file forward. A
    hosted run never boots, so without this the file would be carried forward on every run in silence.
    """
    stale_warning = config_manager.take_stale_configuration_warning()
    if stale_warning is None:
        return
    console = get_error_console()
    for stale_file in stale_warning.files:
        console.print(f"[yellow]{STALE_CONFIGURATION_MESSAGE}: {escape(str(stale_file.file_path))}[/yellow]")
        console.print(f"  → {stale_file.user_action}")


def execute_hosted_run(
    *,
    contents: dict[str, bytes] | None = None,
    method_ref: str | None = None,
    method_id: str | None = None,
    pipe_code: str | None,
    inputs: str | DetectedInputsFile | None,
    dynamic_output_concept_ref: str | None,
    base_url: str | None,
    workspace_id: str | None = None,
    output_label: str,
    output_dir: str,
    save_working_memory: bool,
    working_memory_path: str | None,
    save_main_stuff: bool,
    no_pretty_print: bool,
    graph: bool | None,
) -> None:
    """Run on the hosted API, print the main output, and save the outputs as a local run saves them.

    The method is named by exactly one of `contents`, a local method's bundles as one tree's bytes by tree path,
    `method_ref` and `method_id`. `inputs` is `--inputs` as the
    command resolved it, inline JSON or a JSON or TOML file, or the inputs file auto-detection read from a bundle
    directory, read as a local run reads it, and a local file it names at a document or image input is uploaded first.
    `workspace_id` is `--workspace`, the workspace the run goes in and its files are uploaded to.

    The outputs go to `<output_dir>/<output_label>_output_NN/`: `main_stuff.json` (and `main_stuff.md` for a text
    output), `working_memory.json`, and `graphspec.json` when the hosted API returned the run's graph, with the three
    files describing its data beside it, which `pipelex graph render` turns into a viewer. A stored text of the main
    output is saved as its text; one that could not be loaded is saved as its reference, and the command reports it on
    stderr and still exits 0, since the run completed.

    The run's id is printed as soon as the hosted API acknowledges the start. Interrupted by Ctrl-C, the command names
    the run, which keeps going on the hosted API, and exits 130.

    Raises:
        typer.Exit: If the base URL is not an origin, the inputs cannot be read, or the hosted run fails or is
            interrupted, after printing why and what next.
    """
    _print_stale_configuration_warning()
    try:
        client = make_hosted_client(base_url=base_url)
    except PipelexError as exc:
        raise _fail(message=exc.message) from exc

    loaded_inputs = load_run_inputs(inputs=inputs)
    request = HostedRunRequest(
        contents=contents,
        method_ref=method_ref,
        method_id=method_id,
        pipe_code=pipe_code,
        inputs=loaded_inputs.pipeline_inputs,
        inputs_base_dir=loaded_inputs.inputs_base_dir,
        dynamic_output_concept_ref=dynamic_output_concept_ref,
        workspace_id=workspace_id,
    )

    console = get_console()
    console.print(f"Running on the hosted Pipelex API at [bold]{escape(client.base_url)}[/bold]")
    # Whether the run's requests carry a key, which tells a refused key from a missing one; never the key itself.
    credential_sent = bool(client.api_key)
    started_run_ids: list[str] = []

    def _announce_start(*, pipeline_run_id: str) -> None:
        started_run_ids.append(pipeline_run_id)
        console.print(f"Run {escape(pipeline_run_id)} started on the hosted API")

    try:
        outcome = asyncio.run(_start_and_wait(client=client, request=request, on_started=_announce_start))
    except (KeyboardInterrupt, asyncio.CancelledError) as exc:
        # Ctrl-C stops the wait, not the run: name the run that keeps going, then exit as an interrupted command does.
        interrupted = HostedRunInterruptedError(pipeline_run_id=started_run_ids[-1] if started_run_ids else None)
        _print_hosted_failure(error=interrupted, credential_sent=credential_sent, workspace_id=workspace_id, heading="Interrupted")
        raise typer.Exit(_INTERRUPTED_EXIT_CODE) from exc
    except (PipelineRequestError, HostedRunError) as exc:
        print_traceback_if_requested(console=console)
        _print_hosted_failure(error=exc, credential_sent=credential_sent, workspace_id=workspace_id)
        raise typer.Exit(1) from exc
    except Exception as exc:
        # CLI command root: any unexpected failure is reported to the user and exits non-zero via typer.Exit.
        print_traceback_if_requested(console=console)
        console.print(f"\n[bold red]{_FAILURE_HEADING}[/bold red]\n")
        console.print(f"  {escape(f'{type(exc).__name__}: {exc}')}\n")
        raise typer.Exit(1) from exc

    results = outcome.results
    main_text = _main_text(outcome=outcome)
    if not no_pretty_print:
        title = f"Final output of {output_label}"
        absence = read_absence(results.main_stuff)
        if absence is not None:
            get_console().print(f"{escape(title)} resolved absent: {escape(absence_reason(absence) or 'no reason was given')}")
        elif main_text is not None:
            pretty_print_md(main_text, title=title)
        else:
            pretty_print(json.dumps(results.main_stuff, indent=2, ensure_ascii=False), title=title)

    output_path: Path | None = None
    saved: list[str] = []
    if save_main_stuff or save_working_memory or (graph is not False and results.graph_spec is not None):
        output_path = make_run_output_folder(output_dir=Path(output_dir), label=output_label)

    if output_path is not None and save_main_stuff:
        save_as_json_to_path(object_to_save=results.main_stuff, path=output_path / "main_stuff.json")
        saved.append("main_stuff.json")
        if main_text is not None:
            (output_path / "main_stuff.md").write_text(main_text, encoding="utf-8")
            saved.append("main_stuff.md")

    working_memory_output_path: Path | None = None
    if output_path is not None and save_working_memory and results.working_memory is not None:
        working_memory_output_path = Path(working_memory_path) if working_memory_path else output_path / _WORKING_MEMORY_FILENAME
        save_as_json_to_path(object_to_save=results.working_memory.model_dump(mode="json"), path=working_memory_output_path)
        saved.append(_WORKING_MEMORY_FILENAME if working_memory_output_path.parent == output_path else str(working_memory_output_path))

    graphspec_path: Path | None = None
    if output_path is not None and graph is not False and results.graph_spec is not None:
        graphspec_path = output_path / _GRAPHSPEC_FILENAME
        save_as_json_to_path(object_to_save=results.graph_spec, path=graphspec_path)
        saved.append(_GRAPHSPEC_FILENAME)
        # The graphspec's companions, as a local run writes them: a viewer shows the graph's values from them.
        if results.pipe_io_contracts is not None and results.input_form is not None and results.output_form is not None:
            artifacts = PipeIOArtifacts(pipe_io_contracts=results.pipe_io_contracts, input_form=results.input_form, output_form=results.output_form)
            for file_name, text in render_pipe_io_artifact_files(artifacts).items():
                (output_path / file_name).write_text(text, encoding="utf-8")
                saved.append(file_name)

    stored_text_error = outcome.stored_text_error
    if stored_text_error is None:
        console.print("\n[green]✓[/green] [bold]Hosted run completed successfully[/bold]")
    else:
        console.print("\n[yellow]![/yellow] [bold]Hosted run completed, but a stored text of its output was not loaded[/bold]")
    console.print(f"  Run id: {escape(results.pipeline_run_id)}")
    if outcome.uploads:
        console.print(f"  Uploaded {len(outcome.uploads)} local file(s) for the run")
    if output_path is not None and saved:
        console.print(f"  Output saved to [bold magenta]{escape(str(output_path))}[/bold magenta]:")
        for saved_name in saved:
            console.print(f"    [green]✓[/green] {escape(saved_name)}")
    if graphspec_path is not None:
        console.print(f"  View the run's graph with: pipelex graph render {escape(str(graphspec_path))}")
    if outcome.withheld_files:
        console.print("  [yellow]![/yellow] Files of the method left out of what was sent, since they look like secrets:")
        for withheld_file in outcome.withheld_files:
            console.print(f"    {escape(withheld_file.path)}: {escape(withheld_file.reason)}")
    if stored_text_error is not None:
        _print_stored_text_failure(error=stored_text_error, credential_sent=credential_sent)
