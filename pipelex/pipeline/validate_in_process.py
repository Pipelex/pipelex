"""In-process orchestration for the protocol `validate` operation.

`validate_bundles_in_process` is the single in-process implementation of `validate`,
shared by every Pipelex backend that runs the sweep locally: the local runtime
(`PipelexMTHDSProtocol.validate`) and the hosted API's direct (non-Temporal) path
(`ApiRunner.validate`). Keeping it in one place means the load-bearing library-window
management — `validate_bundle` leaves its validation library OPEN on success, and this
long-lived entry point must restore the caller's current-library and tear the validation
library down — lives once, so the two backends cannot drift on teardown semantics.

The `mthds_sources` parameter is the in-memory source-threading hook: the API submits
sourceless bundle text (`mthds_contents: list[str]`), so without per-content sources
`blueprint.source` is `None` and cross-file diagnostics misfire. Threading sources here lands
them on `blueprint.source` for both the success path and the categorized
`ValidateBundleError` (whose per-error `source` the extension maps to the owning file). The
local protocol runtime passes `None` — its `validate` interface carries only sourceless
content strings, so `blueprint.source` stays `None` on that path too. (The CLI populates
`source` from the real file path via a separate `validate_bundle(mthds_file_path=…)` entry
point that bypasses this orchestrator.)
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from pipelex import log
from pipelex.base_exceptions import PipelexError, ValidationErrorItem
from pipelex.core.pipes.declared_item_count import validate_requested_max_declared_item_count
from pipelex.core.pipes.declared_item_count_scope import scoped_dry_run_mock_budget, scoped_max_declared_item_count
from pipelex.core.pipes.pipe_io_artifacts import PipeIOArtifacts
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager, set_current_library
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.libraries.method_tree_listing import MethodTreeListing, get_scoped_tree_listing
from pipelex.libraries.pipe.exceptions import PipeLibraryError
from pipelex.pipe_run.dry_run_in_process import best_effort_graph_spec
from pipelex.pipe_run.dry_run_warning_collector import collecting_dry_run_warnings
from pipelex.pipeline.advisory_warnings import build_advisory_warnings
from pipelex.pipeline.blueprint_selection import collect_entry_pipe_refs
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.controller_taint import collect_controller_taint_analyses
from pipelex.pipeline.exceptions import ValidationDeadlineError
from pipelex.pipeline.input_form import qualify_current_library_crate
from pipelex.pipeline.liftable_pipes import LiftablePipeEntry, build_liftable_pipes
from pipelex.pipeline.tree_files_read import TreeFilesRead, build_tree_files_read
from pipelex.pipeline.usage_stats_reporting import MethodValidationReport
from pipelex.pipeline.validate_bundle import ValidateBundleResult, validate_bundle
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.pipeline.validation_deadline import scoped_validation_deadline, within_validation_deadline
from pipelex.pipeline.validation_report import PipelexValidationReport, build_validation_report
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.job_metadata import validate_request_id
from pipelex.system.storage_scope import validate_read_scope
from pipelex.tools.jinja2.jinja2_parsing import sharing_template_parses
from pipelex.tools.log.error_fields import error_fields

if TYPE_CHECKING:
    from pipelex.graph.graphspec import GraphSpec


class _WindowArtifacts(NamedTuple):
    """What a validation derives from its open library besides the graph: the I/O artifacts and the report's projections."""

    artifacts: PipeIOArtifacts
    liftable_pipes: list[LiftablePipeEntry]
    tree_files_read: TreeFilesRead
    warnings: list[ValidationErrorItem]


def _derive_window_artifacts(*, result: ValidateBundleResult) -> _WindowArtifacts:
    """Derive the I/O artifacts, the liftable pipes, the tree files read and the advisory warnings of a validated bundle.

    Must run while the validation library is current: the descriptors and the hint lint read its crate, and the
    contracts resolve its structure classes.
    """
    # One crate qualification per validate pass — the descriptors and the hint lint read the same one.
    qualified_crate = qualify_current_library_crate()
    # The three I/O artifacts come from the one builder a run uses too, so a validate report and
    # a run's results directory cannot drift on how they are derived.
    artifacts = build_pipe_io_artifacts(result.pipes, qualified_crate=qualified_crate)
    # One taint walk per validate pass — both report projections read the same analyses.
    taint_analyses = collect_controller_taint_analyses(result.pipes)
    warnings: list[ValidationErrorItem] = build_advisory_warnings(
        taint_analyses=taint_analyses,
        input_form=artifacts.input_form,
        entry_pipe_refs=collect_entry_pipe_refs(result.blueprints),
        qualified_crate=qualified_crate,
        dry_run_result=result.dry_run_result,
    )
    return _WindowArtifacts(
        artifacts=artifacts,
        liftable_pipes=build_liftable_pipes(taint_analyses),
        # The files of the method's tree each pipe reads, as building and validating it resolved them.
        tree_files_read=build_tree_files_read(pipes=result.pipes),
        warnings=warnings,
    )


def _targets_the_main_pipe(*, graph_pipe_code: str | None, main_pipe_ref: str | None, library_id: str | None) -> bool:
    """Whether the graph a caller asked for is the main pipe's: no target named, or one naming that very pipe.

    A host often names the entry pipe it settled itself, such as a method tree's, which is the pipe the sweep started
    from: its traced dry run already holds that graph. A target that names no pipe, or names it ambiguously, is not the
    main pipe's, and the graph arm degrades on it as it does on any target it cannot resolve.
    """
    if graph_pipe_code is None:
        return True
    if main_pipe_ref is None or library_id is None:
        return False
    try:
        target_pipe = get_library_manager().get_library(library_id=library_id).pipe_library.get_optional_entry_pipe(pipe_code=graph_pipe_code)
    except PipeLibraryError:
        return False
    return target_pipe is not None and target_pipe.pipe_ref == main_pipe_ref


async def validate_bundles_in_process(
    *,
    mthds_contents: list[str] | None = None,
    mthds_sources: list[str] | None = None,
    library_dirs: Sequence[Path] | None = None,
    allow_signatures: bool = False,
    graph_pipe_code: str | None = None,
    log_context: str = "validate",
    caller_identity: CallerIdentity | None = None,
    library_dirs_are_callers: bool = False,
    submitted_files: Mapping[str, bytes] | None = None,
    method_dir: Path | None = None,
    methods_dirs: Sequence[Path] | None = None,
    tree_listing: MethodTreeListing | None = None,
    request_id: str | None = None,
    max_declared_item_count: int | None = None,
    read_scope: str | None = None,
) -> PipelexValidationReport:
    """Parse, validate, and dry-run MTHDS bundles in-process; assemble the canonical report.

    Wraps `validate_bundle` and assembles its result into the canonical
    `PipelexValidationReport` via `build_validation_report`: the primary
    `bundle_blueprint`, `pipe_io_contracts` keyed by namespaced `pipe_ref`, the per-pipe
    `validated_pipes` sweep outcomes, and the runnability verdict — `pending_signatures`
    plus `is_runnable = not pending_signatures`. `graph_spec` is best-effort. When
    `graph_pipe_code` is omitted or names the main pipe, it is the graph the sweep traced while it dry-ran that pipe,
    so the pipe runs once for both; when the sweep had no main pipe to trace, or the caller names another target, the
    graph arm dry-runs that pipe once more in-process against the validation library. A graph-arm domain failure degrades to
    `graph_spec=None` with validation still successful.

    Args:
        mthds_contents: MTHDS contents to load (always a list, even for one file), unless `method_dir` names the
            method instead.
        mthds_sources: Optional per-content sources threaded onto `blueprint.source`
            (length must match `mthds_contents` — `validate_bundle` enforces it). `None`
            for the local protocol runtime, which receives only sourceless content strings
            (so `source` stays `None` on that path).
        library_dirs: Resolved library directories to load before the bundle.
        allow_signatures: Tolerate unimplemented pipe signatures (strict by default).
        graph_pipe_code: Optional explicit pipe target for the best-effort graph arm, dry-run on its own after the
            sweep unless it names the main pipe. When omitted, the graph is that of the main pipe, the entry pipe of `method_dir` by the MTHDS
            protocol's rule, drawing no graph when it has none, or for contents the selected bundle `main_pipe`, traced
            by its dry run in the sweep. Bare and qualified refs are accepted according to the loaded
            pipe library's normal resolution rules.
        log_context: Label the graph-arm degradation and teardown-failure lines carry in their ``caller`` field.
        caller_identity: Who asked for the validation, when the host knows it. It is the
            ambient caller for the whole pass — the sweep's telemetry event and every dry run,
            the graph arm's included — so none of it falls back to the telemetry stream's
            configured id. ``None`` inherits the caller already in scope, if any.
        library_dirs_are_callers: Whether ``library_dirs`` are the caller's own, whose files the
            verdict may name; by default they are a host's, whose files it withholds (see
            ``validate_bundle``).
        submitted_files: The files submitted with ``mthds_contents`` that their steps read, such as a
            ``PipeDocGen`` template file, keyed by canonical bundle-relative path. The dry run reads them, so the
            template check runs on them.
        method_dir: The directory of the caller's method tree, validated whole in place of `mthds_contents`, such as
            the tree a host wrote out for a request (see `validate_bundle`).
        methods_dirs: Directories laid out like `.mthds/methods/` holding the packages shipped with `method_dir`.
        tree_listing: The listing the caller already listed the method's trees through: the validation and its graph
            arm take every tree from it, so each is listed once (`pipelex.libraries.method_tree_listing`). None takes
            the listing a host put in scope (`scoped_tree_listing`), such as the API server around its validator once
            it has checked the method's requirements, else lists the trees for this validation.
        request_id: The inbound request id the host is serving, bound on the log context for the whole pass, so every
            line the sweep and its graph arm write carries it. It must be one to 128 ASCII letters, digits, `_` or `-`
            (`validate_request_id`), the rule a run's request id follows. ``None`` inherits the id already bound, if any.
        max_declared_item_count: The most items a method may declare for one slot (``Concept[N]`` or a step's
            ``nb_output``) for this validation, as the host states it, such as a hosted plane from the caller's plan. It
            is the maximum in force for the whole pass, the load, the sweep's dry runs and the graph arm, so a method
            declaring more is the invalid verdict ``pipelex.deployment.declared_count_over_limit`` and no mock list past
            it is built. ``None`` keeps the one in force: a scope the caller opened, else the deployment's
            ``[interpreter.method_limits] max_declared_item_count`` (`pipelex.core.pipes.declared_item_count`). It may
            not pass the deployment's ``max_declared_item_count_ceiling``. Whatever it is, the whole pass builds at most
            ``max_dry_run_mock_items`` mock items, past which its dry run is the invalid verdict
            ``pipelex.deployment.dry_run_mock_budget_exceeded``, and at most ``max_dry_run_mock_text_characters``
            characters of mock text filled to a field's constraints, past which it is
            ``pipelex.deployment.dry_run_mock_text_budget_exceeded``.

        read_scope: The read scope the host gave the validation (`pipelex.system.storage_scope`), ``None`` when it gave
            none, which every dry run's job carries.

    In every dry run of the pass, a step reading the text at an address that a value of the method names gets the mock a
    declared input gets (`pipelex.system.read_stand_ins`).

    The dry runs of the whole pass, the sweep's and the graph arm's, take at most
    ``[interpreter.method_limits] max_validation_dry_run_seconds`` together, its loads not counted, past which the dry
    run under way is stopped and the pass is the invalid verdict ``pipelex.deployment.validation_deadline_exceeded``
    (``pipelex.pipeline.validation_deadline``). A run has no such deadline.

    Returns:
        PipelexValidationReport with the structural artifacts of a valid bundle.

    Raises:
        RunParameterError: When `request_id` breaks the request id rule, `read_scope` is not a read scope, or
            `max_declared_item_count` is not a count from one to the deployment's `max_declared_item_count_ceiling`:
            the host's bug, refused before any work.
        PipelexError: When the bundle is invalid (parse, static validation, or dry-run failure).
    """
    # Refused before any work, as a run refuses it before its setup: an id that breaks the rule is the host's bug, never
    # the caller's invalid method, so it is not a verdict and nothing is validated, timed or reported for it.
    if request_id is not None:
        validate_request_id(value=request_id)
    if max_declared_item_count is not None:
        validate_requested_max_declared_item_count(value=max_declared_item_count)
    if read_scope is not None:
        validate_read_scope(value=read_scope)
    with (
        log.context(request_id=request_id),
        scoped_caller_identity(caller_identity=caller_identity),
        scoped_max_declared_item_count(maximum=max_declared_item_count),
        # One budget of mock items for the whole validation: the sweep's dry runs and the graph arm spend it together.
        scoped_dry_run_mock_budget(),
        # Each template is parsed once for the whole validation, its load, its dry runs and the graph arm alike.
        sharing_template_parses(),
        # One budget of time for the whole validation's dry runs: the sweep's and the graph arm's together.
        scoped_validation_deadline(),
        MethodValidationReport() as validation_report,
    ):
        return await _validate_bundles_in_scope(
            mthds_contents=mthds_contents,
            mthds_sources=mthds_sources,
            library_dirs=library_dirs,
            allow_signatures=allow_signatures,
            graph_pipe_code=graph_pipe_code,
            log_context=log_context,
            library_dirs_are_callers=library_dirs_are_callers,
            submitted_files=submitted_files,
            method_dir=method_dir,
            methods_dirs=methods_dirs,
            tree_listing=tree_listing or get_scoped_tree_listing() or MethodTreeListing(),
            validation_report=validation_report,
            read_scope=read_scope,
        )


async def _validate_bundles_in_scope(
    *,
    mthds_contents: list[str] | None,
    mthds_sources: list[str] | None,
    library_dirs: Sequence[Path] | None,
    allow_signatures: bool,
    graph_pipe_code: str | None,
    log_context: str,
    library_dirs_are_callers: bool,
    submitted_files: Mapping[str, bytes] | None,
    method_dir: Path | None,
    methods_dirs: Sequence[Path] | None,
    tree_listing: MethodTreeListing,
    validation_report: MethodValidationReport,
    read_scope: str | None,
) -> PipelexValidationReport:
    """The body of :func:`validate_bundles_in_process`, run inside the caller's scope and timed by `validation_report`."""
    # `validate_bundle` deliberately leaves its validation library OPEN and current on
    # success (the CLI surfaces consume it before process exit). This entry point is
    # long-lived, so restore the caller's current-library and tear the validation library
    # down on the way out — on failure `validate_bundle` already did both, so
    # `validation_library_id` stays None and the cleanup below is a no-op. Artifacts that
    # need the open validation library are built INSIDE the window, before the `finally`
    # tears it down: `pipe_io_contracts`'s JSON-Schema rendering resolves bundle-defined
    # structure classes through the class registry, `input_form`'s class-backed reflection
    # reads the same registry, and the graph arm, when it runs, dry-runs its target against the
    # loaded library.
    prev_library_id = get_current_library_id_or_none()
    validation_library_id: str | None = None
    # Explicit body-success flag — NOT sys.exc_info() in the finally, which also sees an
    # exception the CALLER is currently handling (validate awaited inside an except block)
    # and would wrongly suppress a genuine teardown failure after a successful body.
    body_succeeded = False
    try:
        result = await validate_bundle(
            mthds_contents=mthds_contents,
            mthds_sources=mthds_sources,
            library_dirs=library_dirs,
            allow_signatures=allow_signatures,
            library_dirs_are_callers=library_dirs_are_callers,
            collect_dry_run_warnings=True,
            submitted_files=submitted_files,
            method_dir=method_dir,
            methods_dirs=methods_dirs,
            tree_listing=tree_listing,
            # The main pipe's dry run in the sweep draws its graph, which serves unless the caller names another target.
            traces_graph=True,
            read_scope=read_scope,
        )
        # Capture the validation library id ONCE, right after validate_bundle leaves it
        # current — the graph arm and the finally must target the SAME library even if
        # something inside the window later moves the contextvar.
        validation_library_id = get_current_library_id_or_none()
        validation_report.describe(pipes=result.pipes)
        # Deriving the artifacts walks every pipe's concepts, blocking work that a large method makes long: it runs in a
        # worker thread, inside the same window, the open validation library being current there too. The thread is the
        # derivation pool's, never the method-load pool's, whose threads a fetch on a miss can hold for seconds.
        # Artifacts the work policy refuses are the method's to make smaller, the same invalid verdict a refused load gets.
        try:
            window_artifacts = await run_method_derivation(_derive_window_artifacts, result=result)
        except WorkRefusedError:
            with translate_to_validate_bundle_error():
                raise
        artifacts = window_artifacts.artifacts
        liftable_pipes = window_artifacts.liftable_pipes
        tree_files_read = window_artifacts.tree_files_read
        warnings = window_artifacts.warnings
        validation_report.count_warnings(count=len(warnings))
        # The graph is the main pipe's, drawn from its dry run in the sweep, which validated the method from it. A graph
        # target the caller named that is another pipe, or a main pipe the sweep did not start from, such as one excluded as a signature, is
        # dry-run once more for its graph, under the validation's deadline as the sweep is: passing it refuses the
        # validation as the sweep's would, the same invalid verdict, which the sweep's gets from `validate_bundle`'s
        # translation. What that dry run finds again, which `warnings` already carries, is collected and dropped
        # rather than logged as if nothing reported it.
        graph_spec: GraphSpec | None
        if result.is_graph_traced and _targets_the_main_pipe(
            graph_pipe_code=graph_pipe_code, main_pipe_ref=result.main_pipe_ref, library_id=validation_library_id
        ):
            graph_spec = result.graph_spec
        else:
            try:
                with collecting_dry_run_warnings():
                    async with within_validation_deadline():
                        graph_spec = await best_effort_graph_spec(
                            pipe_ref=graph_pipe_code or result.main_pipe_ref,
                            library_id=validation_library_id,
                            log_context=log_context,
                            read_scope=read_scope,
                        )
            except ValidationDeadlineError:
                with translate_to_validate_bundle_error():
                    raise
        body_succeeded = True
    finally:
        if validation_library_id is not None and validation_library_id != prev_library_id:
            # Restore the caller's outer current-library FIRST so the guarantee survives a
            # teardown raise — mirrors act_dry_validate.
            if prev_library_id is not None:
                set_current_library(library_id=prev_library_id)
            else:
                clear_current_library()
            try:
                get_library_manager().teardown(library_id=validation_library_id)
            except PipelexError as teardown_error:
                # A teardown failure must not REPLACE the body's in-flight error (the
                # caller's error would name the teardown instead of the actual problem) —
                # suppress it and let the primary propagate; raise it only when the body
                # succeeded. Mirrors act_dry_validate's finally.
                if body_succeeded:
                    raise
                # As fields and no traceback: the validation error is chained onto this one, so its traceback would
                # print the validation error's text, which can quote the bundle, and which its own catcher reports.
                log.error(
                    "The validation library could not be torn down after the validation failed",
                    fields={"caller": log_context, "library_id": validation_library_id, **error_fields(exc=teardown_error)},
                )
    return build_validation_report(
        blueprints=result.blueprints,
        pipe_io_contracts=artifacts.pipe_io_contracts,
        input_form=artifacts.input_form,
        output_form=artifacts.output_form,
        liftable_pipes=liftable_pipes,
        dry_run_result=result.dry_run_result,
        pending_signatures=result.pending_signatures,
        tree_files_read=tree_files_read,
        graph_spec=graph_spec,
        warnings=warnings,
    )
