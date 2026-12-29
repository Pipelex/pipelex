"""The batch validation service (D1) — the explicit home for the validation sweep.

A validation sweep is **not** a run: it is a batch *policy* that *uses* runs. So
``BundleValidator`` owns the sweep semantics (strict-mode signature exclusion, the
``validate_with_libraries`` wiring check, the per-pipe tolerant
``SUCCESS / FAILURE / SKIPPED`` aggregation, ``allowed_to_fail`` policy) and
**composes** the shared execution seams (``acquire_library`` /
``prepare_pipe_job``) plus a direct, in-process ``PipeRun`` — the same execution
core ``PipelexMTHDSProtocol`` reaches for a single run. It never forks the runner and
never threads validation-only flags through it.

Two lifecycles (D6):

- :meth:`BundleValidator.acquire_and_validate` — *acquire-and-sweep*: opens a
  fresh library, loads dirs + contents, sweeps **all** loaded pipes, and owns
  teardown in a ``finally``. This is the standalone ``validate --all`` lifecycle.
- :meth:`BundleValidator.validate_pipes` — *public inner sweep*: classifies a
  caller-supplied list of pipes against the caller's **already-open** library and
  **never tears it down**, preserving the loaded-on-success contract that callers
  like ``validate_bundle`` and the build CLIs depend on.
- :meth:`BundleValidator.sweep_pipes` — the same inner sweep, which also returns the main
  pipe's graph when asked to trace it.

The sweep is a **coverage sweep**. When the method has a main pipe, that pipe is dry-run
first, traced when the caller wants its graph, so one pass gives both its verdict and the
graph. The pipes a method folder's ``METHODS.toml`` exports, and every bundle's ``main_pipe``,
are entry points too: each one the main pipe does not reach is then dry-run as its own root.
**The pass of an entry point proves every pipe it runs successfully**: such a pipe reads
``SUCCESS`` and is never dry-run again as its own root, whatever inputs its own dry run would
mock. Only the pipes the main pipe or an export reaches are validated: a pipe none of them runs
is not dry-run, reads ``SKIPPED`` and gets the ``pipelex.validation.unused_pipe`` warning. The
roots are only the pipes left, those an entry point reaches but no entry point's pass ran
successfully, such as a step after one that failed: each is dry-run as its own root, callers
first, unless a run of that pipe with the same input signature (``pipelex.pipeline.dry_run_coverage``:
the concept and shape of each input it needs, plus the run settings that change what it does)
already succeeded in the sweep, in which case it takes that run's verdict and warnings. A
bundle with no main pipe keeps every pipe a root, still with that reuse. The main pipe's
own pass runs everything it reaches, since its graph needs every node.

The per-pipe execution primitive is a **locally-constructed** ``PipeRun`` —
explicitly **not** the hub's ``get_pipe_run()``, which under a Temporal hub would
spawn a workflow per pipe (and is illegal from inside an activity). Keeping it
direct and in-process is what lets the whole sweep be hosted in one Temporal
activity later (D5).
"""

import time
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NamedTuple

from mthds.protocol.problem.registry import CoreCode
from polyfactory.exceptions import FactoryException
from pydantic import BaseModel, Field, ValidationError
from typing_extensions import override

from pipelex import log
from pipelex.base_exceptions import PipelexError, ValidationErrorCategory, ValidationErrorItem
from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.config import get_config
from pipelex.core.exceptions import DryRunFailureErrorData
from pipelex.core.pipes.exceptions import caller_refusal
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.errors.error_codes import ErrorCode
from pipelex.errors.security_event import emit_security_event, mark_security_event_emitted
from pipelex.graph.stuff_io_spec import GRAPH_VALUES_SLOT
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    get_pipe_library,
    scoped_pipe_router,
    set_current_library,
)
from pipelex.libraries.pipe.exceptions import PipeNotFoundError
from pipelex.observer.observer_protocol import ObserverNoOp
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.dry_run_in_process import graph_dry_run_execution_config, tracing_graph_in_memory
from pipelex.pipe_run.dry_run_read_stand_ins import standing_in_for_reads
from pipelex.pipe_run.dry_run_warning_collector import DryRunWarningCollector, collecting_dry_run_warnings, report_dry_run_warning
from pipelex.pipe_run.exceptions import DryRunError
from pipelex.pipe_run.located_failure import find_foreign_fault, find_root_fault
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_router import PipeRouter
from pipelex.pipe_run.pipe_run import PipeRun
from pipelex.pipeline.dry_run_coverage import (
    PipeReachWalk,
    PipeRunSignature,
    get_dry_run_coverage,
    ordered_callers_first,
    scoped_dry_run_coverage,
)
from pipelex.pipeline.exceptions import withhold_names_in_text
from pipelex.pipeline.execution_seams import acquire_library_async, prepare_pipe_job
from pipelex.pipeline.pipeline_factory import PipelineFactory
from pipelex.pipeline.validate_bundle_translation import HOST_LIBRARY_FILE_PLACEHOLDER
from pipelex.pipeline.validation_deadline import within_validation_deadline
from pipelex.runtime_hub import get_telemetry_manager, scoped_content_generator
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.configuration.configs import PipelineExecutionConfig
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.storage_scope import DRY_RUN_STORAGE_SCOPE, DRY_RUN_USER_ID
from pipelex.system.telemetry.events import EventName, EventProperty
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of, format_pydantic_validation_error
from pipelex.validation_error_types import ValidationCoverageErrorType

if TYPE_CHECKING:
    from pipelex.graph.graphspec import GraphSpec
    from pipelex.pipe_run.pipe_run_protocol import PipeRunProtocol
    from pipelex.system.trace_context import TraceContext


class DryRunStatus(StrEnum):
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    SKIPPED = "SKIPPED"

    @property
    def is_failure(self) -> bool:
        match self:
            case DryRunStatus.FAILURE:
                return True
            case DryRunStatus.SUCCESS | DryRunStatus.SKIPPED:
                return False

    @property
    def is_success(self) -> bool:
        match self:
            case DryRunStatus.SUCCESS:
                return True
            case DryRunStatus.FAILURE | DryRunStatus.SKIPPED:
                return False


class DryRunOutput(BaseModel):
    pipe_code: str
    # Namespaced ``domain.pipe_code`` ref — what ``allowed_to_fail_pipes`` matching keys off, so
    # one allowed code can no longer silently match pipes from multiple domains (closes the
    # bare-code collision the old config carried).
    pipe_ref: str
    status: DryRunStatus
    error_message: str | None = None
    # On a FAILURE, the failure located at the innermost pipe that failed and is not allowed to fail,
    # which is this pipe or one it runs, with its code and the sentence its code renders for a caller.
    failure: DryRunFailureErrorData | None = None
    # What the pipe's dry run found without failing, each item located at the pipe that found it, which is this
    # pipe or one it runs: today, the warnings of a PipeDocGen step's template check. The composition point of the
    # verdict's advisory `warnings` reads them from here (see `pipelex.pipeline.dry_run_warnings`). Empty unless
    # the sweep's caller asked for them (`collect_dry_run_warnings`): otherwise the dry run logged them.
    warnings: list[ValidationErrorItem] = Field(default_factory=empty_list_factory_of(ValidationErrorItem))


# The foreign shapes a dry run can fail with (pydantic and polyfactory, while mock data is built) carry no code, so
# their item names what failed rather than repeating their text.
_MOCK_DATA_FAILURE_TEXT = "The dry run could not generate mock data for this pipe"


class _FailingPipeRecorder:
    """The pipes that failed during one pipe's dry run, each with the exception it left with.

    A pipe the configuration allows to fail is never where a failure happened: its failure is tolerated,
    so the failure is noted at the next pipe outward, the innermost one that is not.
    """

    def __init__(self, *, tolerated_pipe_refs: frozenset[str]) -> None:
        self._tolerated_pipe_refs = tolerated_pipe_refs
        self._failures: list[tuple[BaseException, PipeAbstract]] = []

    def record(self, *, error: BaseException, pipe: PipeAbstract) -> None:
        """Remember ``pipe`` as where ``error`` happened, unless a pipe it ran already failed with it or it may fail."""
        if pipe.pipe_ref in self._tolerated_pipe_refs:
            return
        if self.find_failing_pipe(error=error) is None:
            self._failures.append((error, pipe))

    def find_failing_pipe(self, *, error: BaseException) -> PipeAbstract | None:
        """The innermost pipe not allowed to fail that failed with ``error`` or with an error on its cause or context chain."""
        failing_pipes = {id(recorded_error): pipe for recorded_error, pipe in self._failures}
        seen: set[int] = set()
        stack: list[BaseException] = [error]
        while stack:
            current = stack.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            failing_pipe = failing_pipes.get(id(current))
            if failing_pipe is not None:
                return failing_pipe
            for linked in (current.__cause__, current.__context__):
                if linked is not None:
                    stack.append(linked)
        return None


# Scoped to one pipe's dry run by ``BundleValidator._classify_pipe``. A context variable rather than router
# state, so the asyncio tasks a controller's fan-out spawns inherit it, and so concurrent sweeps never mix.
_failing_pipe_recorder: ContextVar[_FailingPipeRecorder | None] = ContextVar("dry_run_failing_pipe_recorder", default=None)


class _DryRunSweepRouter(PipeRouter):
    """The sweep's in-process router: it runs pipes as ``PipeRouter`` does, and notes where each failure happened.

    Every pipe a dry run reaches, the swept pipe and each sub-pipe a controller dispatches, goes through
    this router, so the first pipe a failure leaves is the innermost one that failed (a pipe allowed to fail
    aside, see `_FailingPipeRecorder`). The sweep reports
    the failure there, once, rather than once more for every controller it made fail on its way out.
    """

    @override
    async def run(self, pipe_job: PipeJob) -> PipeOutput:
        try:
            return await super().run(pipe_job)
        except (PipelexError, ValidationError, FactoryException) as exc:
            # The failures the sweep classifies (see `BundleValidator._run_and_classify`); anything else
            # escapes the sweep unclassified, so there is no failure of it to locate.
            recorder = _failing_pipe_recorder.get()
            if recorder is not None:
                recorder.record(error=exc, pipe=pipe_job.pipe)
            raise


class _DryRunFailureFacts(NamedTuple):
    """The code of a dry-run failure, the sentence its verdict item carries, and the parameters it was rendered from."""

    code: ErrorCode
    text: str
    params: dict[str, Any] | None


def _dry_run_failure_facts(*, error: Exception, pipe_code: str) -> _DryRunFailureFacts:
    """The code a dry-run failure carries, the sentence its verdict item puts after the pipe's name, and its parameters.

    All are its root fault's, the error whose code the failure resolves to, since a wrapper around it neither knows
    more nor holds a code of its own; of two faults of the same class the outer one, which restates the inner with more
    context, is the root, as a run failure's problem takes it (see ``find_root_fault``). The sentence is the one the
    code renders for a caller, the failing pipe ``pipe_code`` naming its pipe parameter, never the fault's own message,
    because the verdict is read by the caller. A failure with no Pipelex error on its chain is the dry run failing to
    mock a value: ``method.mock_unsatisfiable``. So is a pydantic ``ValidationError`` or a polyfactory
    ``FactoryException`` raised inside a routed pipe, which reaches the sweep as the ``PipelexUnexpectedError`` the
    router stands in for it (``find_foreign_fault``), and which would otherwise read as a fault of ours.
    """
    root_fault = find_root_fault(error=error)
    if root_fault is None or isinstance(find_foreign_fault(error=error), (ValidationError, FactoryException)):
        return _DryRunFailureFacts(code=CoreCode.METHOD_MOCK_UNSATISFIABLE, text=_MOCK_DATA_FAILURE_TEXT, params=None)
    problem = caller_refusal(refusal=root_fault, pipe_code=pipe_code)
    params = problem.params.as_wire() if problem.params is not None else None
    return _DryRunFailureFacts(code=root_fault.resolve_error_code(), text=problem.detail, params=params or None)


def _disclosed_warnings(*, warnings: list[ValidationErrorItem], source_pipe_refs: frozenset[str] | None) -> list[ValidationErrorItem]:
    """The warnings as the caller may read them: one found at a pipe outside ``source_pipe_refs`` names no file of it.

    A validator of submitted content beside a host's library directories passes that content's pipes, and a warning
    found at a pipe of the host's directories would otherwise name a file there: a ``PipeDocGen`` step's template
    file, which the step may even name by its absolute path on the host. Such a warning is still located at its pipe
    and domain, keeps the finding's own words, and carries no ``template_file`` nor ``source``, every text of it reading
    ``HOST_LIBRARY_FILE_PLACEHOLDER`` where it named one, as a verdict's failure located there carries no ``source``.
    ``None`` keeps every warning whole, as a sweep of one's own library does.
    """
    if source_pipe_refs is None:
        return warnings
    disclosed: list[ValidationErrorItem] = []
    for warning in warnings:
        named_files = [name for name in (warning.template_file, warning.source) if name is not None]
        if not named_files or f"{warning.domain_code}.{warning.pipe_code}" in source_pipe_refs:
            disclosed.append(warning)
            continue
        template_location = warning.template_location
        if template_location is not None:
            template_location = withhold_names_in_text(text=template_location, names=named_files, placeholder=HOST_LIBRARY_FILE_PLACEHOLDER)
        disclosed.append(
            warning.model_copy(
                update={
                    "template_file": None,
                    "source": None,
                    "template_location": template_location,
                    "message": withhold_names_in_text(text=warning.message, names=named_files, placeholder=HOST_LIBRARY_FILE_PLACEHOLDER),
                }
            )
        )
    return disclosed


class DryRunSweep(NamedTuple):
    """What a sweep returns: each swept pipe's outcome, and the graph its main pipe's dry run traced, when it traced one."""

    results: dict[str, DryRunOutput]
    # The main pipe's graph, when the sweep was asked to trace it and its dry run succeeded; None otherwise.
    graph_spec: "GraphSpec | None"
    # Whether the main pipe's dry run traced its graph, so `graph_spec` is the sweep's answer about the graph, even None.
    is_graph_traced: bool


class _SweepRoots(NamedTuple):
    """What every root dry run of one sweep shares."""

    library_id: str
    execution_config: PipelineExecutionConfig
    dry_run_pipeline_id: str
    caller_identity: CallerIdentity | None
    source_pipe_refs: frozenset[str] | None
    collect_dry_run_warnings: bool
    read_scope: str | None


class _RootDryRun(NamedTuple):
    """One root dry run's classified outcome, and the graph it traced, when it traced one and succeeded."""

    output: DryRunOutput
    graph_spec: "GraphSpec | None"
    # Whether the run failed on the values its graph records repeating past the run's limits, a failure only a traced run meets.
    is_graph_values_failure: bool = False


class BundleValidator:
    """Owns the validation sweep; composes the shared seams + a direct in-process ``PipeRun``."""

    def __init__(self) -> None:
        # Locally-constructed, direct execution primitive — NOT get_pipe_run() (see module docstring).
        # The ObserverNoOp keeps the sweep observation-silent; validation surfaces its own report.
        # Keep the router instance (don't discard it inside PipeRun): the sweep installs it as the active
        # router via scoped_pipe_router (see validate_pipes) so nested controller sub-pipes — which
        # dispatch through get_pipe_router() — resolve THIS in-process router instead of the hub default.
        # Mirrors runtime_bridge.direct_orchestrator.DirectOrchestrator.execute. Being the sweep's own
        # router, it also notes the innermost pipe each failure left (see `_DryRunSweepRouter`).
        self._pipe_router = _DryRunSweepRouter(observer=ObserverNoOp())
        self._pipe_run: PipeRunProtocol = PipeRun(pipe_router=self._pipe_router, reports_usage_stats=False, reports_errors=False)

    async def acquire_and_validate(
        self,
        *,
        library_dirs: list[str] | None = None,
        mthds_contents: list[str] | None = None,
        bundle_uris: list[str] | None = None,
        library_id: str = "",
        allow_signatures: bool = False,
        caller_identity: CallerIdentity | None = None,
    ) -> dict[str, DryRunOutput]:
        """Acquire a fresh library, load dirs + contents, sweep **all** loaded pipes, tear down.

        The standalone ``validate --all`` lifecycle (D6): owns acquire + teardown. Always tears
        the acquired library down (unlike ``validate_bundle``'s teardown-on-failure-only), restoring
        the caller's outer current-library first so the guarantee survives a teardown raise.

        Callers that must keep the library loaded after validation (``validate_bundle``, the build
        CLIs) own their library and use :meth:`validate_pipes` instead.
        """
        with scoped_caller_identity(caller_identity=caller_identity):
            prev_library_id = get_current_library_id_or_none()
            # Loaded in a worker thread, off the event loop, and left current in this context for the sweep.
            acquired_id, _ = await acquire_library_async(
                library_id=library_id,
                library_dirs=library_dirs,
                mthds_contents=mthds_contents,
                bundle_uris=bundle_uris,
            )
            try:
                # acquire_library_async left the freshly-acquired library current, so the inner sweep over the
                # current library targets exactly acquired_id (it filters signatures in strict mode itself).
                return await self.validate_current_library(allow_signatures=allow_signatures, caller_identity=caller_identity)
            finally:
                # Restore the caller's outer current-library FIRST (so the guarantee survives a teardown
                # raise), then tear the acquired library down — mirroring validate_bundle / acquire_library.
                # set_current_library cannot take None, so route the "no outer was set" case through
                # clear_current_library.
                if prev_library_id is not None:
                    set_current_library(library_id=prev_library_id)
                else:
                    clear_current_library()
                get_library_manager().teardown(library_id=acquired_id)

    async def validate_current_library(
        self, *, allow_signatures: bool = False, caller_identity: CallerIdentity | None = None, collect_dry_run_warnings: bool = False
    ) -> dict[str, DryRunOutput]:
        """Sweep every pipe in the already-open **current** library, **without** tearing it down.

        The public inner sweep over the active library (D6): the caller owns the library lifecycle —
        this borrows the current library, classifies its pipes, and leaves it loaded. Signature
        filtering is delegated to :meth:`validate_pipes` (the single sweep entry): in strict mode
        signature pipes are excluded from the sweep; in lenient mode they stay (they dry-run trivially
        by minting a mock). This is the loaded-library twin of :meth:`acquire_and_validate` (which
        acquires + tears down) and the shared core both the ``validate --all`` CLI and downstream
        consumers (e.g. cocode) build on instead of re-deriving ``get_pipes`` + ``validate_pipes`` by hand.
        ``collect_dry_run_warnings`` is :meth:`validate_pipes`'.
        """
        return await self.validate_pipes(
            get_pipe_library().get_pipes(),
            library_id=get_current_library(),
            allow_signatures=allow_signatures,
            caller_identity=caller_identity,
            collect_dry_run_warnings=collect_dry_run_warnings,
        )

    async def validate_pipes(
        self,
        pipes: list[PipeAbstract],
        *,
        library_id: str,
        allow_signatures: bool = False,
        caller_identity: CallerIdentity | None = None,
        source_pipe_refs: frozenset[str] | None = None,
        collect_dry_run_warnings: bool = False,
        main_pipe_ref: str | None = None,
    ) -> dict[str, DryRunOutput]:
        """Classify each pipe ``SUCCESS / FAILURE / SKIPPED`` against an already-open library.

        The per-pipe status map of :meth:`sweep_pipes`, which documents the sweep; see it for every argument.
        """
        sweep = await self.sweep_pipes(
            pipes,
            library_id=library_id,
            allow_signatures=allow_signatures,
            caller_identity=caller_identity,
            source_pipe_refs=source_pipe_refs,
            collect_dry_run_warnings=collect_dry_run_warnings,
            main_pipe_ref=main_pipe_ref,
        )
        return sweep.results

    async def sweep_pipes(
        self,
        pipes: list[PipeAbstract],
        *,
        library_id: str,
        allow_signatures: bool = False,
        caller_identity: CallerIdentity | None = None,
        source_pipe_refs: frozenset[str] | None = None,
        collect_dry_run_warnings: bool = False,
        main_pipe_ref: str | None = None,
        exported_pipe_refs: frozenset[str] | None = None,
        traces_main_pipe_graph: bool = False,
        read_scope: str | None = None,
    ) -> DryRunSweep:
        """Classify each pipe ``SUCCESS / FAILURE / SKIPPED`` against an already-open library, and draw the main pipe's graph.

        Borrows the caller's open library and **never tears it down** (D6). Order:

        1. ``validate_with_libraries`` wiring pass. A controller referencing an unloaded
           cross-package sub-pipe is recorded SKIPPED and dropped from the remaining steps rather
           than aborting the sweep.
        2. One ``PIPE_DRY_RUN`` telemetry event for the whole sweep.
        3. The coverage-based dry-run sweep, classifying each outcome (below).
        4. Aggregation: a single ``allowed_to_fail`` match on the namespaced ``pipe_ref`` collecting
           **all** unexpected failures into one ``DryRunError`` (never a per-pipe early abort).

        **No pipe is dry-run as its own root once an entry point's pass ran it successfully, nor on a
        signature that already succeeded** (`pipelex.pipeline.dry_run_coverage`). With a
        ``main_pipe_ref`` naming one of the swept pipes, the sweep validates the method that pipe starts:
        the main pipe is dry-run first, its whole tree with it, a condition's every outcome, a parallel's
        every branch and a batch's every mock item, as a run would: one run per node of its graph, nothing
        reused inside it. ``exported_pipe_refs`` are the pipes the method's manifest exports and the
        bundles' ``main_pipe``, entry points other methods run: each one the main pipe does not reach is
        then dry-run as its own root, and what it reaches is the method's too. The main pass, and each
        entry point's own pass, proves every pipe it ran successfully: that pipe reads ``SUCCESS``, with the
        warnings its runs found, and is not dry-run again. The pipes left, which an entry point reaches
        through what its controllers name or by running them but no entry point's pass ran successfully,
        are the roots: each is classified as its own dry run would classify it, but a root whose own dry run
        would have the inputs and settings of a run that already succeeded in the sweep takes that run's
        verdict, a success with the warnings its subtree found, and runs nothing. A pipe neither the main pipe nor an export reaches is not dry-run:
        it is SKIPPED, with an advisory warning naming it as unused (``unused_pipe``), since a pipe that
        never runs proves nothing about the method. With no
        main pipe, a library of pipes, every pipe is a root, still each taking the verdict of a run that
        already succeeded with its signature, and callers are dry-run before the pipes they run so that they do.
        A failure is never taken from another run: the pipe is dry-run again, so its failure is located as
        its own dry run meets it.

        With ``traces_main_pipe_graph``, the main pipe's dry run traces its graph in memory, which the
        sweep returns as its ``graph_spec``: the validate surfaces draw the method's graph from it rather
        than dry-running the main pipe once more. A traced dry run that fails only because the values its
        graph records repeat past the run's limits, a failure an untraced run never meets, is run again
        untraced, which decides the main pipe's verdict, and the sweep then has no graph. Any other failure
        of the traced dry run is the main pipe's verdict and located failure as it stands: the main pipe is
        dry-run once.

        Signatures are **never an error** (D-B): ``allow_signatures`` is a sweep-mechanics flag, not a
        verdict. In strict mode (``allow_signatures=False``) signature pipes are excluded from the
        sweep up front — not mock-run, absent from the returned status map (and so from
        ``validated_pipes``). In lenient mode they stay and dry-run trivially by minting a mock. Either
        way the unsatisfied set is reported library-wide via ``pending_signatures`` + ``is_runnable``
        by the caller, and the "is this a failure?" decision is the consumer's (the CLI exit-code gate;
        the HTTP caller reading ``is_runnable``). A non-signature pipe that *reaches* a signature
        dry-runs trivially in both modes (the signature mints a mock), so it is never a failure here.
        A main pipe that is excluded as a signature or skipped by the wiring check leaves the sweep with no main pipe;
        one its own dry run reads SKIPPED is still the main pipe, whose reach is read from what it names.

        ``caller_identity`` is who asked for the sweep, when a host knows it (the hosted
        ``/validate`` route does). It is made the ambient caller for the sweep, so the
        ``PIPE_DRY_RUN`` event and every dry run's job metadata are attributed to that caller
        rather than to the telemetry stream's configured fallback. ``None`` inherits whatever
        caller is already in scope, and with none — a local CLI sweep — the dry runs state
        ``DRY_RUN_USER_ID`` and the event goes out under the fallback, as before.

        ``source_pipe_refs`` names the pipes whose file a located failure may carry as its ``source``,
        and whose files a warning may name: a validator of submitted content beside a host's library
        directories passes that content's pipes, so a failure or a warning located at a pipe loaded from
        those directories never names a file on the host. ``None`` lets every failure carry its pipe's file, as a local sweep of one's own library
        does, and as submitted content validated beside directories that are the caller's own
        (``library_dirs_are_callers``) does.

        ``collect_dry_run_warnings`` is for a caller that reports what the dry runs find without failing,
        such as a template check's warnings, in a verdict of its own (the validate surfaces): each pipe's
        output then carries them in ``warnings``, and the dry runs log none of them. Any other caller leaves
        it ``False``, and the dry runs log what they find, as a dry run outside any sweep does, so no warning
        is dropped unseen. A sweep that raises keeps none: an invalid verdict carries its errors alone, as it
        carries none of the static lints.

        A step reading the text at an address that a value of the method names gets the mock a declared input gets
        (`pipelex.system.read_stand_ins`). ``read_scope`` is the scope the host gave
        the validation, which every dry run's job carries.

        Returns the per-pipe status map (carrying allowed failures + skips) and the main pipe's graph. Raises
        ``DryRunError`` on ≥1 unexpected failure.
        """
        with scoped_caller_identity(caller_identity=caller_identity) as effective_caller_identity:
            start_time = time.time()
            sweep = await self._sweep(
                pipes=pipes,
                library_id=library_id,
                allow_signatures=allow_signatures,
                caller_identity=effective_caller_identity,
                source_pipe_refs=source_pipe_refs,
                collect_dry_run_warnings=collect_dry_run_warnings,
                main_pipe_ref=main_pipe_ref,
                exported_pipe_refs=exported_pipe_refs or frozenset(),
                traces_main_pipe_graph=traces_main_pipe_graph,
                read_scope=read_scope,
            )
            self._aggregate(results=sweep.results, start_time=start_time)
            return sweep

    async def _sweep(
        self,
        *,
        pipes: list[PipeAbstract],
        library_id: str,
        allow_signatures: bool,
        caller_identity: CallerIdentity | None,
        source_pipe_refs: frozenset[str] | None,
        collect_dry_run_warnings: bool,
        main_pipe_ref: str | None,
        exported_pipe_refs: frozenset[str],
        traces_main_pipe_graph: bool,
        read_scope: str | None,
    ) -> DryRunSweep:
        """Steps 1 to 3 of :meth:`sweep_pipes`, run inside the caller's scope: every pipe classified, nothing judged yet."""
        # allow_signatures is the sweep-mechanics flag (D-B): in strict mode signature pipes are
        # excluded from the sweep entirely (not mock-run, absent from validated_pipes); in lenient
        # mode they stay and dry-run trivially. Filter up front so a signature pipe is dropped from
        # BOTH the wiring check and the dry-run sweep — never raised on, never an error.
        sweep_candidates = pipes if allow_signatures else [pipe for pipe in pipes if not pipe.is_signature]

        # 1. Static library-wiring check. This is *more* than a dry run (the runner's DRY path does
        #    not perform it) — keeping it here preserves coverage and removes the old redundancy where
        #    both `validate --all` and the per-pipe dry run called it. A controller whose branch
        #    references an UNLOADED cross-package sub-pipe (PipeParallel / PipeBatch / PipeCondition
        #    resolve their sub-pipes with an unguarded get_required_pipe) raises PipeNotFoundError here.
        #    Same-package gaps already hard-fail earlier at library load, so the only case reaching this
        #    catch is the intended cross-package one — record it SKIPPED and drop it from the sweep,
        #    matching the old per-pipe dry-run's PipeNotFoundError tolerance instead of aborting the sweep.
        sweepable_pipes: list[PipeAbstract] = []
        results: dict[str, DryRunOutput] = {}
        for pipe in sweep_candidates:
            try:
                pipe.validate_with_libraries()
            except PipeNotFoundError as not_found_error:
                error_message = f"Skipped dry run for pipe '{pipe.pipe_ref}': unresolved dependency: {not_found_error}"
                log.verbose(
                    "A pipe's dry run was skipped for an unresolved dependency",
                    fields={"pipe_ref": pipe.pipe_ref, **error_fields(exc=not_found_error)},
                )
                results[pipe.pipe_ref] = DryRunOutput(
                    pipe_code=pipe.code, pipe_ref=pipe.pipe_ref, status=DryRunStatus.SKIPPED, error_message=error_message
                )
                continue
            sweepable_pipes.append(pipe)

        # 2. One validation telemetry event per sweep (relocated from the CLI's _validate_core).
        #    It has no run to hand over — the sweep is not a run — so it is attributed to the
        #    caller `validate_pipes` put in scope, and to the stream's fallback only when none is.
        get_telemetry_manager().track_event(event_name=EventName.PIPE_DRY_RUN, properties={EventProperty.NB_PIPES: len(sweepable_pipes)})

        # 3. The dry-run sweep. Each pipe is dry-run under a UNIQUE per-sweep pipeline run id (a
        #    `dry_run_`-prefixed uuid, not a constant — self-describing if it ever surfaces in a log).
        #    The DRY leaf emits a synthetic zero-token LLM report; with the live registry gone (usage now
        #    rides on PipeOutput) the sweep accumulates no per-run state on the process-global reporting
        #    manager, so overlapping sweeps (e.g. concurrent `/validate` API requests) cannot collide.
        #    Mock inputs are built by prepare_pipe_job from this DRY + is_mock_inputs config.
        execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
            generate_graph=False,
            mock_inputs=True,
        )
        dry_run_pipeline_id = f"dry_run_{PipelineFactory.make_pipeline_run_id()}"
        main_pipe = next((pipe for pipe in sweepable_pipes if pipe.pipe_ref == main_pipe_ref), None) if main_pipe_ref else None
        # Install the in-process router as the active router for the WHOLE sweep so nested controller
        # sub-pipes — which dispatch through get_pipe_router() — resolve THIS router instead of falling
        # back to the hub default. Under a Temporal-enabled hub the default is the Temporal router, so
        # without the scope a controller (a PipeBatch/PipeParallel fan-out, or any PipeSequence step)
        # would leak its nested pipes to Temporal — turning a no-cost in-process dry run into real
        # top-level workflow dispatches (HTTP 422). Mirrors runtime_bridge.direct_orchestrator.DirectOrchestrator.execute. The
        # scope is contextvar-based, so concurrent /validate sweeps don't cross-contaminate, and the
        # asyncio tasks a batch fan-out spawns copy the context at creation (inside this scope) so they
        # inherit the override too.
        # scoped_content_generator: the sweep is always DRY and must stay in-process, so its
        # inference leaves resolve an inline ContentGenerator even under a Temporal-enabled hub
        # (where get_content_generator() is ContentGeneratorInWorkflow) — same rationale as the
        # router scope above. The DRY mock lives at the cogt leaf (Part B), so the inline
        # generator's leaves mock without dispatching and without touching storage.
        # scoped_dry_run_coverage: the sweep watches every pipe run its dry runs make, so a pipe already run with the
        # inputs and settings of its own dry run takes that run's verdict (`pipelex.pipeline.dry_run_coverage`).
        # standing_in_for_reads: a step reading the text at an address the method's own values name gets the mock a
        # declared input gets (`pipelex.system.read_stand_ins`).
        # The sweep runs under the deadline of the in-process validation in scope, when one is: past it, the validation
        # is refused rather than any pipe classified (`pipelex.pipeline.validation_deadline`).
        roots = _SweepRoots(
            library_id=library_id,
            execution_config=execution_config,
            dry_run_pipeline_id=dry_run_pipeline_id,
            caller_identity=caller_identity,
            source_pipe_refs=source_pipe_refs,
            collect_dry_run_warnings=collect_dry_run_warnings,
            read_scope=read_scope,
        )
        with (
            scoped_pipe_router(self._pipe_router),
            scoped_content_generator(ContentGenerator.make_inline()),
            standing_in_for_reads(),
            scoped_dry_run_coverage() as coverage,
        ):
            async with within_validation_deadline():
                outputs, graph_spec = await self._dry_run_roots(
                    sweepable_pipes=sweepable_pipes,
                    candidate_pipes=sweep_candidates,
                    main_pipe=main_pipe,
                    exported_pipe_refs=exported_pipe_refs,
                    traces_main_pipe_graph=traces_main_pipe_graph,
                    roots=roots,
                )
            log.verbose(
                f"Dry run sweep made {sum(coverage.executions.values())} pipe runs and reused {sum(coverage.reused.values())} verdicts",
            )
        for pipe in sweepable_pipes:
            results[pipe.pipe_ref] = outputs[id(pipe)]
        return DryRunSweep(results=results, graph_spec=graph_spec, is_graph_traced=main_pipe is not None and traces_main_pipe_graph)

    async def _dry_run_roots(
        self,
        *,
        sweepable_pipes: list[PipeAbstract],
        candidate_pipes: list[PipeAbstract],
        main_pipe: PipeAbstract | None,
        exported_pipe_refs: frozenset[str],
        traces_main_pipe_graph: bool,
        roots: "_SweepRoots",
    ) -> tuple[dict[int, DryRunOutput], "GraphSpec | None"]:
        """Classify every swept pipe, keyed by the pipe's identity, the main pipe first; return them with its graph.

        The exported pipes the main pipe does not reach come next, each dry-run as its own root, callers first: they are
        entry points of the method, so what each reaches is the method's as what the main pipe reaches is. They are dry-run
        before any other pipe is judged, so a pipe reached only through an export is never reported unused.

        Each entry point's pass proves the pipes it ran successfully (`DryRunCoverage.prove_succeeded_runs`): they read
        ``SUCCESS`` without a root dry run of their own. Only the pipes left are dry-run as roots.

        What the entry points reach is walked through every candidate pipe, the ones the wiring check skipped included, so
        a pipe reached only through a skipped controller is still the method's.
        """
        outputs: dict[int, DryRunOutput] = {}
        graph_spec: GraphSpec | None = None
        reached_pipe_refs: set[str] | None = None
        if main_pipe is not None:
            main_dry_run = await self._classify_pipe(pipe=main_pipe, roots=roots, traces_graph=traces_main_pipe_graph)
            if traces_main_pipe_graph and main_dry_run.is_graph_values_failure:
                # Tracing the graph adds one failure of its own: the values its graph records repeating past the run's
                # limits. The graph was always best effort, so a traced run that failed on it is run again untraced,
                # which gives the main pipe the verdict an untraced dry run gives it, and the method no graph. Any other
                # failure is the method's, met as an untraced run meets it, so it stands and the main pipe runs once.
                main_dry_run = await self._classify_pipe(pipe=main_pipe, roots=roots, traces_graph=False)
            outputs[id(main_pipe)] = main_dry_run.output
            graph_spec = main_dry_run.graph_spec
            if traces_main_pipe_graph and main_dry_run.output.status.is_success and graph_spec is None:
                log.warning("The main pipe's dry run produced no graph", fields={"pipe_ref": main_pipe.pipe_ref})
            # What the main pipe reaches: what its controllers name, and whatever its dry run ran.
            reach_walk = PipeReachWalk(pipes=candidate_pipes)
            reached_pipe_refs = {pipe.pipe_ref for pipe in reach_walk.newly_reached_from(entry_pipe=main_pipe)}
            reached_pipe_refs |= self._run_pipe_refs(candidate_pipes=candidate_pipes)
            # The exports the main pipe does not reach are entry points of their own: each is dry-run as its own root, and
            # what it reaches joins what the method reaches.
            unreached_exports = [pipe for pipe in sweepable_pipes if pipe.pipe_ref in exported_pipe_refs and pipe.pipe_ref not in reached_pipe_refs]
            coverage = get_dry_run_coverage()
            if coverage is not None:
                coverage.prove_succeeded_runs()
            for exported_pipe in ordered_callers_first(unreached_exports):
                if id(exported_pipe) in outputs:
                    continue
                if coverage is not None and coverage.is_proven(pipe=exported_pipe):
                    outputs[id(exported_pipe)] = self._proven_pipe_output(pipe=exported_pipe, roots=roots)
                    continue
                outputs[id(exported_pipe)] = (await self._classify_pipe(pipe=exported_pipe, roots=roots, traces_graph=False)).output
                if coverage is not None:
                    coverage.prove_succeeded_runs()
                reached_pipe_refs.update(pipe.pipe_ref for pipe in reach_walk.newly_reached_from(entry_pipe=exported_pipe))
            reached_pipe_refs |= self._run_pipe_refs(candidate_pipes=candidate_pipes)
        coverage = get_dry_run_coverage()
        for pipe in ordered_callers_first(sweepable_pipes):
            if id(pipe) in outputs:
                continue
            if main_pipe is not None and reached_pipe_refs is not None and pipe.pipe_ref not in reached_pipe_refs:
                outputs[id(pipe)] = self._unused_pipe_output(pipe=pipe, main_pipe=main_pipe, has_exports=bool(exported_pipe_refs), roots=roots)
                continue
            if coverage is not None and coverage.is_proven(pipe=pipe):
                # An entry point's pass ran it successfully on the values the method gives it: it is not run again.
                outputs[id(pipe)] = self._proven_pipe_output(pipe=pipe, roots=roots)
                continue
            outputs[id(pipe)] = (await self._classify_pipe(pipe=pipe, roots=roots, traces_graph=False)).output
        return outputs, graph_spec

    @classmethod
    def _proven_pipe_output(cls, *, pipe: PipeAbstract, roots: "_SweepRoots") -> DryRunOutput:
        """The output of a pipe an entry point's pass ran successfully: SUCCESS, with the warnings its runs found.

        Without ``collect_dry_run_warnings`` those warnings were logged when its runs found them, so it carries none.
        """
        coverage = get_dry_run_coverage()
        warnings: list[ValidationErrorItem] = []
        if roots.collect_dry_run_warnings and coverage is not None:
            warnings = _disclosed_warnings(warnings=coverage.proven_warnings(pipe=pipe), source_pipe_refs=roots.source_pipe_refs)
        return DryRunOutput(pipe_code=pipe.code, pipe_ref=pipe.pipe_ref, status=DryRunStatus.SUCCESS, warnings=warnings)

    @classmethod
    def _run_pipe_refs(cls, *, candidate_pipes: list[PipeAbstract]) -> set[str]:
        """The candidate pipes the sweep's dry runs have run so far, which their entry points reach whether a controller names them or not.

        A candidate counts as run only when that very pipe ran (`DryRunCoverage.run_pipe_keys`), never because a dependency
        package's pipe of the same `domain.code` did.
        """
        coverage = get_dry_run_coverage()
        run_pipe_keys = coverage.run_pipe_keys if coverage is not None else set[str]()
        return {pipe.pipe_ref for pipe in candidate_pipes if pipe.visit_key in run_pipe_keys}

    @classmethod
    def _unused_pipe_output(cls, *, pipe: PipeAbstract, main_pipe: PipeAbstract, has_exports: bool, roots: "_SweepRoots") -> DryRunOutput:
        """The output of a pipe neither the main pipe nor an export reaches: SKIPPED, not dry-run, with the warning naming it unused."""
        exports_clause = " or by any pipe the method exports" if has_exports else ""
        source: str | None = None
        if roots.source_pipe_refs is None or pipe.pipe_ref in roots.source_pipe_refs:
            pipe_source = get_library_manager().get_pipe_source(pipe.pipe_ref)
            source = str(pipe_source) if pipe_source is not None else None
        warning = ValidationErrorItem(
            category=ValidationErrorCategory.DRY_RUN,
            error_type=ValidationCoverageErrorType.UNUSED_PIPE,
            message=f"Pipe '{pipe.code}' is never run by the main pipe '{main_pipe.code}'{exports_clause}, so it was not validated.",
            pipe_code=pipe.code,
            domain_code=pipe.domain_code,
            source=source,
        )
        warnings: list[ValidationErrorItem] = []
        if roots.collect_dry_run_warnings:
            warnings = _disclosed_warnings(warnings=[warning], source_pipe_refs=roots.source_pipe_refs)
        else:
            log.warning(
                "A pipe no entry point of the method runs was not validated", fields={"pipe_ref": pipe.pipe_ref, "main_pipe_ref": main_pipe.pipe_ref}
            )
        return DryRunOutput(
            pipe_code=pipe.code,
            pipe_ref=pipe.pipe_ref,
            status=DryRunStatus.SKIPPED,
            error_message=(
                f"Skipped dry run for pipe '{pipe.pipe_ref}': neither the main pipe '{main_pipe.pipe_ref}' nor any pipe the method exports runs it"
                if has_exports
                else f"Skipped dry run for pipe '{pipe.pipe_ref}': the main pipe '{main_pipe.pipe_ref}' never runs it"
            ),
            warnings=warnings,
        )

    async def _classify_pipe(self, *, pipe: PipeAbstract, roots: "_SweepRoots", traces_graph: bool) -> "_RootDryRun":
        """Build the mock job and run the pipe DRY through the direct primitive; classify the outcome.

        Wraps **both** the mock-input build (``prepare_pipe_job``) and the run in one try, catching the
        project base ``PipelexError`` (a legitimately broad domain-failure surface — *not* ``Exception``)
        plus pydantic ``ValidationError`` and polyfactory ``FactoryException`` (the third-party shapes a
        ``PipeSignature`` mint can raise). The per-pipe step classifies **only** — no ``allowed_to_fail``
        check and no early raise; those live at the aggregate step.

        The dry run is done for ``caller_identity`` when one is known, so its job metadata states
        that caller — the pipe run opens its caller scope from it — and ``DRY_RUN_USER_ID`` only
        when the sweep belongs to nobody. It stores nothing either way: ``storage_scope`` stays
        ``DRY_RUN_STORAGE_SCOPE``.

        A FAILURE carries its ``failure``, located at the innermost pipe that failed and is not allowed to
        fail: the sweep's router notes where each failure happened, so a controller failing because a pipe
        it runs failed reports that pipe, and ``_aggregate`` keeps the failure once. A failure met at a pipe
        allowed to fail is reported at the pipe around it that is not, the one whose failure is unexpected.

        With ``collect_dry_run_warnings``, whatever the outcome, the output carries the ``warnings`` the dry run
        found without failing, which the dry run's pipes report to a collector scoped to this pipe (see
        ``pipelex.pipe_run.dry_run_warning_collector``); without it no collector is installed, and they log them.

        With ``traces_graph`` the dry run traces its graph in memory, returned beside its output.
        """
        recorder = _FailingPipeRecorder(tolerated_pipe_refs=frozenset(get_config().inference.dry_run.allowed_to_fail_pipes))
        recorder_token = _failing_pipe_recorder.set(recorder)
        warning_collection: AbstractContextManager[DryRunWarningCollector | None] = (
            collecting_dry_run_warnings() if roots.collect_dry_run_warnings else nullcontext()
        )
        try:
            with warning_collection as warning_collector:
                root_dry_run = await self._run_and_classify(pipe=pipe, roots=roots, recorder=recorder, traces_graph=traces_graph)
            if warning_collector is None:
                return root_dry_run
            warnings = _disclosed_warnings(warnings=warning_collector.warnings, source_pipe_refs=roots.source_pipe_refs)
            return root_dry_run._replace(output=root_dry_run.output.model_copy(update={"warnings": warnings}))
        finally:
            _failing_pipe_recorder.reset(recorder_token)

    @classmethod
    def _takes_recorded_verdict(cls, *, pipe_job: PipeJob) -> bool:
        """Whether a run with this job's signature already succeeded in the sweep, its warnings then reported again.

        The pipe takes that run's verdict and is not run: the warnings that run's subtree found are reported to this
        dry run's collector, as its own run would have found them (`pipelex.pipeline.dry_run_coverage`).
        """
        coverage = get_dry_run_coverage()
        # Reading a signature reads the job's memory: done only for a pipe a run of which succeeded.
        if coverage is None or not coverage.has_succeeded_runs_of(pipe=pipe_job.pipe):
            return False
        signature = coverage.signature_of(pipe=pipe_job.pipe, working_memory=pipe_job.get_working_memory(), pipe_run_params=pipe_job.pipe_run_params)
        recorded_warnings = coverage.succeeded_warnings(signature=signature)
        if recorded_warnings is None:
            return False
        for warning in recorded_warnings:
            report_dry_run_warning(warning=warning)
        coverage.note_reused(signature=signature)
        return True

    async def _run_and_classify(
        self,
        *,
        pipe: PipeAbstract,
        roots: "_SweepRoots",
        recorder: _FailingPipeRecorder,
        traces_graph: bool,
    ) -> "_RootDryRun":
        """The body of :meth:`_classify_pipe`, run while ``recorder`` notes where failures happen."""
        caller_identity = roots.caller_identity
        source_pipe_refs = roots.source_pipe_refs
        execution_config = roots.execution_config
        pipeline_run_id = roots.dry_run_pipeline_id
        graph_trace: AbstractContextManager[TraceContext | None] = nullcontext()
        if traces_graph:
            # The graph's own run id keys its tracer, and the graph is generated as a graph dry run generates it.
            execution_config = graph_dry_run_execution_config()
            pipeline_run_id = f"dry_run_graph_{PipelineFactory.make_pipeline_run_id()}"
            graph_trace = tracing_graph_in_memory(pipe=pipe, pipeline_run_id=pipeline_run_id, execution_config=execution_config)
        coverage = get_dry_run_coverage()
        root_signature: PipeRunSignature | None = None
        try:
            with graph_trace as trace_context:
                pipe_job = await prepare_pipe_job(
                    pipe=pipe,
                    library_id=roots.library_id,
                    execution_config=execution_config,
                    pipe_run_mode=PipeRunMode.DRY,
                    pipeline_run_id=pipeline_run_id,
                    user_id=caller_identity.user_id if caller_identity is not None else DRY_RUN_USER_ID,
                    extras=caller_identity.extras if caller_identity is not None else None,
                    # A dry run provably stores nothing, but `storage_scope` is
                    # required — so it says so, loudly and greppably, instead of
                    # inheriting a default. A silent default on this field is
                    # exactly how the shared `anonymous/` namespace grew: a
                    # placeholder never meant to reach storage became the key
                    # prefix for every run. If `dry-run-no-storage` ever appears as
                    # an S3 prefix, a dry run stored something and that is the bug.
                    storage_scope=DRY_RUN_STORAGE_SCOPE,
                    # The scope the host gave the validation, as every job of its request carries it.
                    read_scope=roots.read_scope,
                    trace_context=trace_context,
                )
                # A dry run tracing the graph always runs: the graph is drawn from its own pipe runs.
                if not traces_graph and self._takes_recorded_verdict(pipe_job=pipe_job):
                    return _RootDryRun(output=DryRunOutput(pipe_code=pipe.code, pipe_ref=pipe.pipe_ref, status=DryRunStatus.SUCCESS), graph_spec=None)
                if coverage is not None:
                    root_signature = coverage.signature_of(
                        pipe=pipe_job.pipe, working_memory=pipe_job.get_working_memory(), pipe_run_params=pipe_job.pipe_run_params
                    )
                pipe_output = await self._pipe_run.run(pipe_job)
        except (PipelexError, ValidationError, FactoryException) as exc:
            if coverage is not None and root_signature is not None:
                # The pipe's own run may have returned, and been recorded as succeeded, before a check only a root's
                # output meets failed this run: that success must not stand for a later root dry run to take.
                coverage.forget(signature=root_signature)
            # A foreign exception a pipe raised arrives located as a PipelexError by the router: it
            # is a programming bug, never the bundle's failure, and its text is never the caller's.
            foreign_fault = find_foreign_fault(error=exc)
            if foreign_fault is not None and not isinstance(foreign_fault, (ValidationError, FactoryException)):
                raise
            # SKIPPED = a cross-package unresolved dependency. Routing through PipeRun.run no longer
            # surfaces a bare PipeNotFoundError: the run layer re-raises the original and the router may
            # wrap it (PipeNotFoundError is a PipelexError, so the base catch reaches it). Walk the whole
            # cause/context chain — testing exc itself first — to reclassify it as SKIPPED.
            if self._root_cause_is(exc=exc, exc_type=PipeNotFoundError):
                error_message = f"Skipped dry run for pipe '{pipe.pipe_ref}': unresolved dependency: {exc}"
                log.verbose("A pipe's dry run was skipped for an unresolved dependency", fields={"pipe_ref": pipe.pipe_ref, **error_fields(exc=exc)})
                return _RootDryRun(
                    output=DryRunOutput(pipe_code=pipe.code, pipe_ref=pipe.pipe_ref, status=DryRunStatus.SKIPPED, error_message=error_message),
                    graph_spec=None,
                )
            # A refusal of a security rule is logged once, where it is met: the pipe run logs the one it meets while it
            # executes (`PipeRun.run`), which this finds marked, and this logs one met before any pipe run, such as while
            # the mock inputs are built, which nobody else would, so the sweep's error can be marked as logged.
            emit_security_event(
                error=exc,
                pipeline_run_id=pipeline_run_id,
                extras=caller_identity.extras if caller_identity is not None else None,
            )
            formatted_error = format_pydantic_validation_error(exc) if isinstance(exc, ValidationError) else str(exc)
            error_message = f"Dry run failed for pipe '{pipe.pipe_ref}': {formatted_error}"
            # A failure raised outside any routed pipe run (the mock-input build) is the swept pipe's own.
            failing_pipe = recorder.find_failing_pipe(error=exc) or pipe
            # Only a pipe of the content under validation names its file: one loaded from a host's own
            # library directories would put a path on the host into a caller's verdict.
            failing_pipe_source: str | None = None
            if source_pipe_refs is None or failing_pipe.pipe_ref in source_pipe_refs:
                failing_pipe_source = get_library_manager().get_pipe_source(failing_pipe.pipe_ref)
            failure_facts = _dry_run_failure_facts(error=exc, pipe_code=failing_pipe.code)
            failure = DryRunFailureErrorData(
                code=failure_facts.code,
                pipe_code=failing_pipe.code,
                domain_code=failing_pipe.domain_code,
                # Compatibility boundary: injected managers written against the previous protocol may still
                # return ``Path``. Normalize before assigning to the string-only model.
                source=str(failing_pipe_source) if failing_pipe_source is not None else None,
                message=f"Pipe '{failing_pipe.code}' failed its dry run: {failure_facts.text}",
                params=failure_facts.params,
            )
            return _RootDryRun(
                output=DryRunOutput(
                    pipe_code=pipe.code, pipe_ref=pipe.pipe_ref, status=DryRunStatus.FAILURE, error_message=error_message, failure=failure
                ),
                graph_spec=None,
                is_graph_values_failure=traces_graph and self._is_graph_values_failure(exc=exc),
            )
        return _RootDryRun(
            output=DryRunOutput(pipe_code=pipe.code, pipe_ref=pipe.pipe_ref, status=DryRunStatus.SUCCESS), graph_spec=pipe_output.graph_spec
        )

    @classmethod
    def _aggregate(cls, *, results: dict[str, DryRunOutput], start_time: float) -> dict[str, DryRunOutput]:
        """Tally outcomes; raise one ``DryRunError`` listing **every** unexpected failure, else return.

        A single ``allowed_to_fail`` match on the namespaced ``pipe_ref`` (the dict key). Collect-all,
        not first-failure-abort: every non-allowed failure is reported in one error, as one located
        failure per failing pipe (see :meth:`_located_failures`).
        """
        allowed_to_fail_pipes = get_config().inference.dry_run.allowed_to_fail_pipes

        # Only the failed refs feed logic (the allowed_to_fail match); success/skipped counts are
        # log-only, so derive them inline rather than accumulating dead lists.
        success_count = 0
        failed_pipes: list[str] = []
        skipped_count = 0
        for pipe_ref, dry_run_output in results.items():
            match dry_run_output.status:
                case DryRunStatus.SUCCESS:
                    success_count += 1
                case DryRunStatus.FAILURE:
                    failed_pipes.append(pipe_ref)
                case DryRunStatus.SKIPPED:
                    skipped_count += 1

        # The dict key IS the namespaced pipe_ref, so matching on it keys allowed_to_fail off the
        # qualified ref (C-7) rather than the bare code.
        unexpected_failures = {pipe_ref: results[pipe_ref] for pipe_ref in failed_pipes if pipe_ref not in allowed_to_fail_pipes}

        log.verbose(
            f"Dry run completed: {success_count} successful, {len(failed_pipes)} failed, "
            f"{skipped_count} skipped, {len(allowed_to_fail_pipes)} allowed to fail, in {time.time() - start_time:.2f} seconds",
        )
        if unexpected_failures:
            failures = cls._located_failures(unexpected_failures=unexpected_failures)
            # The message is the operator's diagnostics, so it gives each failure as the dry run met it, such as a
            # combine's restatement naming the branch to change, which the failures' caller sentences leave out.
            met_texts = {id(output.failure): output.error_message for output in unexpected_failures.values() if output.failure is not None}
            details = "\n".join(f"- {met_texts.get(id(failure)) or failure.message}" for failure in failures)
            msg = f"Dry run failed for {len(failures)} pipe(s):\n{details}"
            dry_run_error = DryRunError(msg, failures=failures)
            if dry_run_error.security_failure_codes:
                # Each refusal's security event was logged where the sweep met it (`_run_and_classify`), and this error,
                # which reports the first under its code, is new: marked, so the boundary it reaches does not log it twice.
                mark_security_event_emitted(error=dry_run_error)
            raise dry_run_error
        return results

    @classmethod
    def _located_failures(cls, *, unexpected_failures: dict[str, DryRunOutput]) -> list[DryRunFailureErrorData]:
        """One failure per failing pipe, in sweep order.

        Each failure is located at the innermost pipe that failed and is not allowed to fail, so a controller that failed because
        a pipe it runs failed carries that pipe's failure; the failures are then kept once per pipe.
        When a pipe's failure reaches the list both through its own dry run and through a controller's,
        its own is kept, since it names the failure as that pipe met it. The pipe is the key rather than
        the message, because one fault's message differs with the run that met it (the output name a
        controller gives the pipe appears in it), and keying on it would report that fault twice.
        """
        failures_by_pipe_ref: dict[str, DryRunFailureErrorData] = {}
        for swept_pipe_ref, dry_run_output in unexpected_failures.items():
            failure = dry_run_output.failure or DryRunFailureErrorData(
                code=CoreCode.RUNTIME_UNEXPECTED,
                pipe_code=dry_run_output.pipe_code,
                message=f"Pipe '{dry_run_output.pipe_code}' failed its dry run",
            )
            failing_pipe_ref = f"{failure.domain_code}.{failure.pipe_code}" if failure.domain_code else swept_pipe_ref
            is_own_failure = failing_pipe_ref == swept_pipe_ref
            if failing_pipe_ref not in failures_by_pipe_ref or is_own_failure:
                failures_by_pipe_ref[failing_pipe_ref] = failure
        return list(failures_by_pipe_ref.values())

    @classmethod
    def _root_cause_is(cls, *, exc: BaseException, exc_type: type[BaseException]) -> bool:
        """Return True if ``exc`` itself, or any link in its ``__cause__`` / ``__context__`` chain, is ``exc_type``."""
        return any(isinstance(linked, exc_type) for linked in cls._exception_chain(exc=exc))

    @classmethod
    def _is_graph_values_failure(cls, *, exc: BaseException) -> bool:
        """Whether ``exc`` comes of the values a traced run's graph records repeating past the run's limits.

        Only a run that traces its graph records them (`pipelex.graph.stuff_io_spec.GraphValuesMeter`), so an untraced
        run never meets this failure.
        """
        return any(isinstance(linked, RepeatedValuesOverLimitError) and linked.slot == GRAPH_VALUES_SLOT for linked in cls._exception_chain(exc=exc))

    @classmethod
    def _exception_chain(cls, *, exc: BaseException) -> list[BaseException]:
        """``exc`` and every link of its ``__cause__`` / ``__context__`` chains, each once, ``exc`` first.

        Walks both chains (a tree, not a line) with a seen-set guard so a cyclic ``__context__`` cannot loop forever.
        """
        chain: list[BaseException] = []
        seen: set[int] = set()
        stack: list[BaseException] = [exc]
        while stack:
            current = stack.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            chain.append(current)
            for linked in (current.__cause__, current.__context__):
                if linked is not None:
                    stack.append(linked)
        return chain
