from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import typer
from posthog import tag
from rich.traceback import Traceback

from pipelex.cli.cli_factory import make_pipelex_for_cli
from pipelex.cli.error_handlers import (
    ErrorContext,
    handle_model_availability_error,
    handle_validate_bundle_error,
)
from pipelex.interpreter_hub import (
    get_library_manager,
    get_own_pipes,
    get_pipe_library,
    get_pipes,
    get_required_entry_pipe,
    resolve_library_dirs,
    set_current_library,
)
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.libraries.pipe.exceptions import PipeLibraryError, PipeNotFoundError
from pipelex.pipe_operators.exceptions import PipeOperatorModelAvailabilityError
from pipelex.pipe_signature.signature_walk import collect_signature_refs
from pipelex.pipelex import Pipelex
from pipelex.pipeline.advisory_warnings import collect_advisory_warnings, collect_current_library_entry_pipe_refs
from pipelex.pipeline.blueprint_selection import collect_entry_pipe_refs
from pipelex.pipeline.bundle_validator import BundleValidator
from pipelex.pipeline.dry_run_warnings import build_dry_run_warnings
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.execution_seams import load_libraries_and_activate
from pipelex.pipeline.usage_stats_reporting import MethodValidationReport
from pipelex.pipeline.validate_bundle import build_pending_signatures, validate_bundle
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.runtime_hub import get_console, get_telemetry_manager
from pipelex.system.runtime import IntegrationMode
from pipelex.system.telemetry.events import EventProperty
from pipelex.tools.misc.package_utils import get_package_version
from pipelex.tools.misc.string_utils import count_with_noun

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from pipelex.base_exceptions import ValidationErrorItem
    from pipelex.libraries.method_tree_listing import MethodTreeListing
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.pipeline.bundle_validator import DryRunOutput

COMMAND = "validate"


def _echo_warnings(*, warnings: list[ValidationErrorItem]) -> int:
    """Render advisory warnings in yellow, in the order given, and return how many there were."""
    for warning in warnings:
        typer.secho(f"Warning: {warning.message}", fg=typer.colors.YELLOW)
    return len(warnings)


def _echo_advisory_warnings(*, pipes: list[PipeAbstract], entry_pipe_refs: list[str], dry_run_result: Mapping[str, DryRunOutput]) -> int:
    """Render every advisory family in yellow, in the composition point's fixed order, and return how many there were.

    Advisory only — a warning never changes the validation verdict or the exit code. Requires the
    validation library to still be loaded: the taint walk resolves child pipes via the hub, and the
    descriptors and the hint lint read the library's accumulated crate.
    """
    return _echo_warnings(warnings=collect_advisory_warnings(pipes=pipes, entry_pipe_refs=entry_pipe_refs, dry_run_result=dry_run_result))


def _format_signatures_summary_suffix(*, signature_count: int) -> str:
    """Return the suffix appended to lenient-mode validation summaries.

    Empty when no signatures were involved so fully-implemented bundles read naturally.
    """
    if signature_count == 0:
        return ""
    if signature_count == 1:
        return " (1 signature)"
    return f" ({signature_count} signatures)"


def do_validate_all_libraries_and_dry_run(*, library_dirs: list[Path] | None = None, allow_signatures: bool = False) -> None:
    with MethodValidationReport() as validation_report:
        try:
            with get_telemetry_manager().telemetry_context():
                tag(name=EventProperty.INTEGRATION, value=IntegrationMode.CLI)
                tag(name=EventProperty.PIPELEX_VERSION, value=get_package_version())
                tag(name=EventProperty.CLI_COMMAND, value=f"{COMMAND} all")

                # Single public composer for the open/set/load ceremony — leaves the library loaded and
                # current for the sweep below, owning the standard 3-tier dir resolution and load-failure
                # teardown. No teardown on success here: the caller (validate_pipe_cmd) owns Pipelex teardown.
                # The shared bundle-loading cascade turns a refusal of the libraries into the invalid
                # verdict (exit 1) rendered below, exactly as `validate bundle` does.
                with translate_to_validate_bundle_error():
                    load_libraries_and_activate(library_dirs)

                # The pipe list is needed only to render the "Validating N" line; validate_current_library
                # re-derives its own sweep candidates from the current library (validate_pipes excludes
                # signature pipes in strict mode). The count line mirrors that strict-mode exclusion.
                all_pipes = get_pipes()
                validation_report.describe(pipes=get_own_pipes())
                pipes = all_pipes if allow_signatures else [pipe for pipe in all_pipes if not pipe.is_signature]
                if library_dirs:
                    dirs_str = ", ".join(f'"{lib_dir}"' for lib_dir in library_dirs)
                    typer.echo(f"Validating {count_with_noun(count=len(pipes), singular='pipe')} from: {dirs_str}")

                # validate_current_library owns the static wiring pass and the single PIPE_DRY_RUN telemetry
                # event — sweeping the library we just loaded, without teardown. A pipe whose dry run fails
                # raises DryRunError, which the cascade turns into the same invalid verdict.
                with translate_to_validate_bundle_error():
                    dry_run_results = asyncio.run(
                        BundleValidator().validate_current_library(allow_signatures=allow_signatures, collect_dry_run_warnings=True)
                    )

                # Advisory lints over the whole loaded library (the optionality lint's cross-flow
                # aggregation needs every flow) — printed even when the signature gate below exits
                # non-zero. The entry pipes come off the blueprints the library manager accumulated.
                validation_report.count_warnings(
                    count=_echo_advisory_warnings(
                        pipes=all_pipes,
                        entry_pipe_refs=collect_current_library_entry_pipe_refs(),
                        dry_run_result=dry_run_results,
                    )
                )

                # Gate-from-report (D-B consumer-decides): signatures are never a validation error, but a
                # library with unsatisfied PipeSignature placeholders is valid yet NOT runnable. `validate
                # --all` is strict by default — it exits non-zero on pending signatures unless
                # --allow-signatures tolerates them. The library is still loaded here (no teardown), so the
                # library-wide pending set is read directly off it.
                pending_signatures = build_pending_signatures(get_pipe_library().get_pipes_dict())
                # Valid whatever the gate below decides: a library left unrunnable by its placeholders is still valid.
                validation_report.declare_valid()
                if pending_signatures and not allow_signatures:
                    pending = ", ".join(pending_signatures)
                    typer.secho(
                        f"Libraries are valid but NOT yet runnable — unimplemented PipeSignature placeholder(s): {pending}\n"
                        "Implement them, or re-run with --allow-signatures to accept placeholders.",
                        fg=typer.colors.RED,
                        err=True,
                    )
                    raise typer.Exit(1)

                signature_count = sum(1 for pipe in all_pipes if pipe.is_signature)
                summary_suffix = _format_signatures_summary_suffix(signature_count=signature_count)
                typer.echo(f"Setup sequence passed OK, config and pipelines are validated.{summary_suffix}")
        except ValidateBundleError as bundle_error:
            # A produced negative verdict (exit 1): a refusal of the libraries while loading them, an unknown
            # model among them, or a pipe whose dry run fails — rendered like any other invalid bundle.
            handle_validate_bundle_error(bundle_error, library_dirs=library_dirs, allow_signatures=allow_signatures)
        except PipeOperatorModelAvailabilityError as exc:
            handle_model_availability_error(exc, context=ErrorContext.VALIDATION, exit_code=2)


async def _validate_pipe_or_bundle(
    *,
    pipe_code: str | None = None,
    bundle_path: Path | None = None,
    method_dir: Path | None = None,
    library_dirs: list[Path] | None = None,
    allow_signatures: bool = False,
    tree_listing: MethodTreeListing | None = None,
) -> None:
    """Core async validation logic shared between the bundle, method and pipe subcommands.

    A method's folder is judged whole, every bundle of its method tree loaded and every pipe its entry pipe reaches
    dry-run (every pipe of it when it decides no entry), with ``library_dirs`` loaded beside it, its tree
    loaded from ``tree_listing``, the listing the command resolved the folder through, when given.
    """
    with MethodValidationReport() as validation_report:
        judged_path = method_dir or bundle_path
        if judged_path:
            judged_label = f"the method at '{method_dir}'" if method_dir else f"bundle '{bundle_path}'"
            judged_subject = f"The method at '{method_dir}'" if method_dir else f"Bundle '{bundle_path}'"
            try:
                if method_dir:
                    bundle_result = await validate_bundle(
                        method_dir=method_dir,
                        library_dirs=library_dirs,
                        library_dirs_are_callers=True,
                        allow_signatures=allow_signatures,
                        collect_dry_run_warnings=True,
                        tree_listing=tree_listing,
                    )
                else:
                    bundle_result = await validate_bundle(
                        mthds_file_path=bundle_path,
                        library_dirs=library_dirs,
                        allow_signatures=allow_signatures,
                        collect_dry_run_warnings=True,
                        tree_listing=tree_listing,
                    )
                # Advisory lints, printed BEFORE the signature gate below exits non-zero — same ordering
                # as `validate --all`. A method with an unimplemented placeholder is the state an author
                # is most often in while building, and it is exactly then that the advisories help.
                # validate_bundle leaves its validation library open on success, so the taint walk behind
                # the lints can still resolve the bundle's pipes.
                validation_report.describe(pipes=bundle_result.pipes)
                validation_report.count_warnings(
                    count=_echo_advisory_warnings(
                        pipes=bundle_result.pipes,
                        entry_pipe_refs=collect_entry_pipe_refs(bundle_result.blueprints),
                        dry_run_result=bundle_result.dry_run_result,
                    )
                )
                # Valid whatever the gate below decides: a bundle left unrunnable by its placeholders is still valid.
                validation_report.declare_valid()

                # Gate-from-report (D-B consumer-decides): signatures are never a validation error, but a
                # bundle with unsatisfied PipeSignature placeholders is valid yet NOT runnable. The CLI
                # exits non-zero on `not is_runnable` unless --allow-signatures tolerates the placeholders.
                if bundle_result.pending_signatures and not allow_signatures:
                    pending = ", ".join(bundle_result.pending_signatures)
                    typer.secho(
                        f"{judged_subject} is valid but NOT yet runnable — unimplemented PipeSignature placeholder(s): {pending}\n"
                        "Implement them, or re-run with --allow-signatures to accept placeholders.",
                        fg=typer.colors.RED,
                        err=True,
                    )
                    raise typer.Exit(1)
                signature_count = sum(1 for pipe in bundle_result.pipes if pipe.is_signature)
                typer.secho(
                    f"Successfully validated {judged_label}{_format_signatures_summary_suffix(signature_count=signature_count)}",
                    fg=typer.colors.GREEN,
                )
            except FileNotFoundError as exc:
                get_console().print(Traceback())
                typer.secho(
                    f"Failed to load {judged_label}:",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(2) from exc
            except ValidateBundleError as bundle_error:
                handle_validate_bundle_error(bundle_error, bundle_path=judged_path, library_dirs=library_dirs, allow_signatures=allow_signatures)
        elif pipe_code:
            library_manager = get_library_manager()
            library_id, _ = library_manager.open_library()
            set_current_library(library_id=library_id)
            effective_dirs, _ = resolve_library_dirs(library_dirs)

            try:
                # The load and the dry run go through the shared bundle-loading cascade, so a refusal of the
                # libraries and a pipe whose dry run fails are invalid verdicts (exit 1) rendered like any
                # other invalid bundle. The entry-pipe lookup between them stays outside it: a code that names
                # no pipe, or several, is an unresolvable target — no verdict, handled by execute_validate.
                if effective_dirs:
                    # In a worker thread, off the event loop, as every load reached from asynchronous code.
                    with translate_to_validate_bundle_error():
                        await run_method_load(library_manager.load_libraries, library_id=library_id, library_dirs=effective_dirs)

                pipe = get_required_entry_pipe(pipe_code=pipe_code)
                validation_report.describe(pipes=get_own_pipes())
                typer.echo(f"Validating pipe '{pipe_code}'...")
                # Signatures are never an error (D-B): a single-pipe validation reaching a PipeSignature
                # dry-runs trivially (the placeholder mints a mock). validate pipe makes no library-wide
                # runnability claim — pending_signatures is a bundle-surface fact — so there is no gate here.
                with translate_to_validate_bundle_error():
                    dry_run_results = await BundleValidator().validate_pipes(
                        pipes=[pipe],
                        library_id=library_id,
                        allow_signatures=allow_signatures,
                        collect_dry_run_warnings=True,
                    )
                # No bundle-wide lint here, since one pipe makes no bundle-wide claim, but what its dry run found
                # without failing is about this pipe, such as a template check's warnings, so it is echoed.
                validation_report.count_warnings(count=_echo_warnings(warnings=build_dry_run_warnings(dry_run_results)))
            except ValidateBundleError as bundle_error:
                handle_validate_bundle_error(bundle_error, library_dirs=library_dirs, allow_signatures=allow_signatures)
            signature_count = len(collect_signature_refs(pipe=pipe))
            typer.secho(
                f"Successfully validated pipe '{pipe_code}'{_format_signatures_summary_suffix(signature_count=signature_count)}",
                fg=typer.colors.GREEN,
            )
        else:
            typer.secho(
                "Failed to validate: no pipe code or bundle specified",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(2)


def execute_validate(
    *,
    pipe_code: str | None,
    bundle_path: Path | None,
    library_dirs: list[Path] | None,
    method_dir: Path | None = None,
    telemetry_command_label: str = COMMAND,
    allow_signatures: bool = False,
    orchestrator: str | None = None,
    tree_listing: MethodTreeListing | None = None,
) -> None:
    """Synchronous entry point wrapping the async validation with Pipelex setup/teardown.

    ``orchestrator`` boots this process under the named orchestrator plugin (mirroring ``run``).
    The validation sweep itself always runs in-process — under an orchestrator-backed hub it scopes
    its own in-process router so nested controller sub-pipes do not dispatch to the orchestrator
    runtime — so this flag does not change *what* validation does; it controls how Pipelex boots,
    which is the lever for exercising the "validation stays in-process on an orchestrator backend" contract.

    ``tree_listing`` is the listing the command resolved its target through, which the validation loads the method's
    trees from, so the tree is listed once.
    """
    make_pipelex_for_cli(context=ErrorContext.VALIDATION, needs_inference=False, boot_orchestrator=orchestrator)

    try:
        with get_telemetry_manager().telemetry_context():
            tag(name=EventProperty.INTEGRATION, value=IntegrationMode.CLI)
            tag(name=EventProperty.PIPELEX_VERSION, value=get_package_version())
            # The label already carries the subcommand (each caller passes e.g. "validate bundle") —
            # tagging it verbatim fixes the historical double suffix ("validate bundle bundle").
            tag(name=EventProperty.CLI_COMMAND, value=telemetry_command_label)

            asyncio.run(
                _validate_pipe_or_bundle(
                    pipe_code=pipe_code,
                    bundle_path=bundle_path,
                    method_dir=method_dir,
                    library_dirs=library_dirs,
                    allow_signatures=allow_signatures,
                    tree_listing=tree_listing,
                )
            )
    except PipeNotFoundError as exc:
        error_message = str(exc)
        if pipe_code == "all":
            error_message += "\nDid you mean 'pipelex validate --all'?"
        typer.secho(
            f"Failed to validate: {error_message}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(2) from exc
    except PipeLibraryError as exc:
        # After the PipeNotFoundError arm (subclass ordering): reached by e.g. an ambiguous bare
        # code declared in several domains. An unresolvable target is a no-verdict exit 2.
        typer.secho(
            f"Failed to validate: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(2) from exc
    except PipeOperatorModelAvailabilityError as exc:
        handle_model_availability_error(exc, context=ErrorContext.VALIDATION, exit_code=2)
    finally:
        Pipelex.teardown_if_needed()
