from __future__ import annotations

from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple, TypeVar, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from mthds.protocol.problem.registry import CoreCode
from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.bundle_validation_failure import BundleValidationFailure
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.libraries.method_requirements import ensure_served_method_requirements_met
from pipelex.libraries.method_tree_listing import MethodTreeListing, scoped_tree_listing
from pipelex.pipe_run.exceptions import AsyncExecutionNotEnabledError
from pipelex.pipe_run.pipe_run_protocol import PipeRunProtocol
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.method_entry import REQUEST_METHOD_LABEL
from pipelex.pipeline.pipe_run_order import OrderedMethod
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, PipelexRunResultStart, RunState
from pipelex.pipeline.pipeline_run_setup import make_pipe_run_order
from pipelex.pipeline.request_exceptions import PipelexRequestError
from pipelex.pipeline.runner import PipelexMTHDSProtocol, refuse_method_files
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.reporting.usage_records import apply_tokens_usage_wire_shape
from pipelex.runtime_bridge.exceptions import MissingBundleValidatorError, MissingOrchestratorError
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from pipelex.runtime_hub import get_bundle_validator_registry, get_orchestrator_registry
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.storage_scope import LOCAL_STORAGE_SCOPE, SINGLE_TENANT_USER_ID, validate_storage_scope_within_read_scope
from pydantic import ValidationError
from typing_extensions import override

from pipelex_api.api_config import ApiConfig, get_api_config, is_callers_override, resolve_orchestration_mode
from pipelex_api.blob_store import RunnerBlobStore
from pipelex_api.bundle_resources import decode_bundle_resources
from pipelex_api.exceptions import CustomCodeOrigin, ReservedObjectKeyError, RunnerAuthError, RunnerRequestError
from pipelex_api.json_body import decode_json_body
from pipelex_api.method_source import fetched_method_async
from pipelex_api.method_tree_request import (
    BUNDLE_FIELD,
    RequestMethod,
    ensure_method_holds_a_bundle,
    ensure_python_allowed_async,
    ensure_submitted_python_allowed_async,
    read_archive_method,
    read_request_method,
    record_request_method,
    select_tree_entry,
    tree_documents_of,
    with_resources,
    written_method_async,
)
from pipelex_api.middleware import request_id_of
from pipelex_api.openapi_responses import (
    PROBLEM_403_READ_SCOPE,
    PROBLEM_404_METHOD_PACKAGE,
    PROBLEM_409_DUPLICATE_RUN,
    PROBLEM_429,
    PROBLEM_429_METHOD_FETCHES,
    PROBLEM_500_HELD_BLOBS,
    PROBLEM_501_RUN_POLICY,
    PROBLEM_501_START,
    PROBLEM_502_EXECUTE,
    PROBLEM_503_METHOD_FETCH,
    PROBLEM_504_PROVIDER_TIMEOUT,
)
from pipelex_api.problem_view import problem_view_of
from pipelex_api.request_refusals import WHOLE_BODY_FIELD, callback_url_refusal_in, refused_request_error
from pipelex_api.routes.pipelex.utils import get_current_iso_timestamp
from pipelex_api.run_extras_binding import bind_run_extras, bound_run_extras
from pipelex_api.run_notes import apply_run_notes_view
from pipelex_api.run_webhooks import (
    caller_webhook_urls,
    ensure_caller_webhooks_signable,
    ensure_completion_target_configured,
    execute_delivery_assignment,
    start_caller_webhook_urls,
    start_delivery_assignment,
)
from pipelex_api.schemas.models import (
    PipelexApiExecuteRequest,
    PipelexApiExecuteResponse,
    PipelexApiStartRequest,
    PipelexApiStartResponse,
    PipelineApiExtras,
    PipelineApiStartExtras,
    RunRequest,
)
from pipelex_api.security import AuthMode, get_auth_mode

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Mapping

    from mthds.method_tree.file_entry import MethodFiles
    from mthds.protocol.pipe_output import VariableMultiplicity
    from mthds.protocol.pipeline_inputs import PipelineInputs
    from mthds.protocol.working_memory import WorkingMemoryAbstract
    from pipelex.methods.fetching import MethodProvenance
    from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
    from pipelex.pipe_run.pipe_job import PipeJob
    from pipelex.pipeline.validation_report import PipelexValidationReport
    from pipelex.plugins.orchestrator_registry import OrchestratorProtocol
    from pipelex.runtime_bridge.payloads import PipelexPipeRunOutput
    from pipelex.system.template_bindings import TemplateBinding

    from pipelex_api.security import RequestUser


router = APIRouter(tags=["run"])


def get_request_user_id(request: Request) -> str:
    """The caller this run is attributed to, and the owner its storage is keyed by.

    **There is no `anonymous` fallback any more, and its removal is the point.**
    This used to return the literal `"anonymous"` whenever `request.state.user`
    was unset, which is reached on every auth path that establishes no
    per-caller identity. That string then became the first segment of every
    storage key the run wrote, so a deployment serving many callers put all of
    them in one namespace where each could read the others' outputs — and it
    looked like a working request the whole way through.

    An identity-bearing deployment cannot get here without a user: `verify_jwt`
    and `verify_api_key` raise on a bad token, and `no_auth` now raises when
    `TRUST_FORWARDED_IDENTITY_HEADERS` is on and no id was forwarded. So a
    missing user means the deployment declared it has no user model
    (`AUTH_MODE=none` with no trusted proxy, or the shared static key), which is
    a single tenant by configuration rather than an unknown caller.
    """
    user: RequestUser | None = getattr(request.state, "user", None)
    return user.user_id if user else SINGLE_TENANT_USER_ID


def get_request_caller_identity(request: Request) -> CallerIdentity:
    """The caller of a request, for the work done for it before its run or validation states one: fetching its method.

    The user its authentication binds, with the labels its body named, its `analytics_groups`.
    """
    return CallerIdentity.make_from_host(user_id=get_request_user_id(request), extras=bound_run_extras(request))


def _resolve_storage_scope(request: Request, *, requested: str | None) -> str:
    """Where this run's bytes go — the host's value, or the caller's own id.

    **Scope is data, not identity**, which is why it arrives in the BODY while
    `user_id` arrives on a trusted header. The runtime needs to know where to
    write, not who to trust, so a multi-tenant host computes this where it knows
    its own tenancy (`<org>/<workspace>/<method>/<run>` on hosted Pipelex) and sends it.

    The fallback is the CALLER'S OWN ID, deliberately, and not a shared constant.
    This runner used to derive the prefix from `user_id` internally; removing
    that coupling is the point of the change, but the safe default when a
    deployment says nothing is still one namespace per caller. A shared literal
    here would recreate the `anonymous/` bug in a new spelling — every caller of
    an identity-bearing deployment writing into one namespace, each able to read
    the others' outputs, and looking like a working request throughout.

    A single-tenant deployment therefore gets `single-tenant/…` by configuration
    rather than by accident, and a multi-tenant one that forgets to send a scope
    still isolates its callers.
    """
    return requested or get_request_user_id(request)


# What a request refused for its `read_scope` lacks, as the `requirement` of its `auth.forbidden`.
READ_SCOPE_UNDER_CALLER_REQUIREMENT = "read_scope_under_caller"


def bound_read_scope(request: Request, *, requested: str | None) -> str | None:
    """The read scope a request sent, once this caller may read under it; every route taking a `read_scope` reads it here.

    Who may name a read scope depends on who the caller is. With `AUTH_MODE=none` the caller is the host itself, a
    trusted proxy forwarding the user's identity (the hosted plane, which sends the organization it serves) or a
    single tenant, and with the shared `api_key` it is one tenant: a sent value is taken as it is. With `AUTH_MODE=jwt`
    the caller reaches this runner directly, its token's `user_id` its only identity, so it reads only under that id: a
    sent scope must be the id or lie under it, else the request is refused with a 403 `auth.forbidden`, whose
    `requirement` is `read_scope_under_caller`, before anything is read, so no caller reads another's blobs or runs
    under another's scope. A run's storage scope must lie under its read scope, so it is bound with it.
    """
    if requested is None:
        return None
    match get_auth_mode():
        case AuthMode.NONE | AuthMode.API_KEY:
            return requested
        case AuthMode.JWT:
            caller_id = get_request_user_id(request)
            if requested.split("/")[0] != caller_id:
                msg = f"The read_scope {requested!r} does not lie under this caller's own id, the only scope its token may read."
                raise RunnerAuthError(msg).with_error_code(CoreCode.AUTH_FORBIDDEN).with_params(requirement=READ_SCOPE_UNDER_CALLER_REQUIREMENT)
            return requested


def _resolve_read_scope(request: Request, *, requested: str | None) -> str | None:
    """What this run may read — the host's value, the caller's own id, or everything.

    A sent value is the host's, taken once this caller may read under it (`bound_read_scope`). The fallback mirrors the
    storage scope's (design DR2 of the read-scope campaign): when the field is omitted, a deployment that identifies its
    callers scopes the run to the caller's own id, which is also where their writes land by default, and a
    single-tenant deployment runs unscoped. On a multi-tenant host that forgets the field, the fallback fails closed:
    the host's own storage scope lies under no caller's id, so the run is refused rather than reading across tenants.
    """
    if requested is not None:
        return bound_read_scope(request, requested=requested)
    return caller_read_scope(request)


def caller_read_scope(request: Request) -> str | None:
    """What a request that names no read scope may read: the caller's own id, or everything when no caller is known.

    A deployment that identifies its callers (`AUTH_MODE=jwt`, or a trusted proxy's forwarded id) scopes the caller to
    its own id, where its writes land by default. A single-tenant deployment (`AUTH_MODE=none` without forwarded
    identity, or the shared `api_key`) has one tenant, whose runs may already write and read any key through
    `storage_scope` and `read_scope`, so it reads unscoped.
    """
    user: RequestUser | None = getattr(request.state, "user", None)
    return user.user_id if user else None


def resolve_blob_scope(request: Request, *, read_scope: str | None) -> str:
    """The scope of the blob store a request's hash entries resolve in: its read scope, else the caller's own id.

    The same scope a run reads under, so a hash entry resolves only in the caller's own blobs, never across tenants:
    a multi-tenant host sends the organization it serves as the read scope, a caller holding its own token may name
    only a scope under its id (`bound_read_scope`), and a deployment that identifies no caller is one tenant,
    `single-tenant`.
    """
    return bound_read_scope(request, requested=read_scope) or get_request_user_id(request)


async def require_bound_templates_held(*, blob_scope: str, template_bindings: list[TemplateBinding] | None) -> None:
    """Refuse a binding whose file the run's blob scope does not hold, before anything reads a bound file.

    A bound file is read through the method file store, whose local index serves a file by its hash whichever library of
    this process holds it, across tenants. Holding a binding to the caller's own blobs closes that: the bytes are named by
    their hash, so bytes this process holds of a hash the caller's scope holds are the caller's own. The refusal is the one
    a hash entry of a method tree gets (`pipelex_api.method_tree_request`), so the host uploads the file and sends the
    request again.

    Raises:
        RunnerRequestError: A 422 `request.blobs_missing` naming the field `template_bindings` and listing the hashes.
    """
    if not template_bindings:
        return
    stored_sizes = await RunnerBlobStore.make_for_scope(scope=blob_scope).stored_sizes(sha256s={binding.sha256 for binding in template_bindings})
    missing = sorted(sha256 for sha256, size in stored_sizes.items() if size is None)
    if missing:
        msg = (
            f"The request binds templates by hash whose bytes this runner does not hold: {', '.join(missing)}. "
            "Upload them (POST /v1/blobs/missing, then PUT /v1/blobs/{sha256}) and send the request again."
        )
        raise RunnerRequestError(msg, field="template_bindings").with_error_code(CoreCode.REQUEST_BLOBS_MISSING).with_params(missing_blobs=missing)


class _RunScopes(NamedTuple):
    storage_scope: str
    read_scope: str | None


# The run request's field naming the scope a run may read, which a refusal of the scopes it resolves to names.
_READ_SCOPE_FIELD = "read_scope"


def _resolve_run_scopes(request: Request, *, extras: PipelineApiExtras) -> _RunScopes:
    """Resolve the run's storage and read scopes, and refuse a pair the run could not work under.

    The runtime refuses a storage scope outside the read scope, and the local storage
    sentinel beside any read scope, with a bare `ValueError` from inside the run, which
    would answer 500. Checking the resolved pair here answers the caller's mistake with a
    422 naming the field, before any method is fetched or library loaded.
    """
    storage_scope = _resolve_storage_scope(request, requested=extras.storage_scope)
    read_scope = _resolve_read_scope(request, requested=extras.read_scope)
    if read_scope is not None:
        if storage_scope == LOCAL_STORAGE_SCOPE:
            msg = f"A run with a read_scope must pass its own storage_scope, not the local sentinel {LOCAL_STORAGE_SCOPE!r}."
            raise RunnerRequestError(msg, field=_READ_SCOPE_FIELD)
        try:
            validate_storage_scope_within_read_scope(storage_scope=storage_scope, read_scope=read_scope)
        except ValueError as exc:
            origin = "sent" if extras.read_scope is not None else "defaulted to the caller's id"
            msg = f"{exc} The read_scope {read_scope!r} was {origin}, and the storage_scope is {storage_scope!r}."
            raise RunnerRequestError(msg, field=_READ_SCOPE_FIELD) from exc
    return _RunScopes(storage_scope=storage_scope, read_scope=read_scope)


def _pipe_output_from_run_output(run_output: PipelexPipeRunOutput) -> PipeOutput:
    """Rehydrate an orchestrator's JSON-safe `PipelexPipeRunOutput` into a typed `PipeOutput`.

    The `OrchestratorRegistry` answers with the JSON-safe boundary payload (the same shape
    that crosses the Temporal worker boundary), produced by `serialize_completed_output`.
    `/execute` returns the FULL output, so the synchronous path reverses that serialization
    here, restoring the rich `PipeOutput` the base `execute` then wraps in
    `PipelexRunResultExecute`:

      - `working_memory` is rebuilt via `hydrate_working_memory` — the same routine the
        Temporal workers use — so it must run while the run library (hence the scoped
        `ClassRegistry`) is still open; the base `execute` keeps it open until after the run
        returns, which is exactly this call site.
      - `graph_spec` / `pipe_io_artifacts` / `tokens_usages` are validated back from their
        `model_dump(mode="json")` dumps with `strict=False`: the orchestrator dumped them in JSON mode (e.g.
        `GraphSpec.created_at` became an ISO string), and those models are `strict=True`, so a
        strict re-validation would reject the string. `strict=False` is the correct tool for
        reversing our own trusted JSON dump — it is a round-trip, not untrusted ingest.

    Routing DIRECT through this serialize→rehydrate round-trip is intentional: it keeps
    `/execute` on the SAME per-call dispatch seam as `/start` and `/validate` (no per-mode
    branch), at the cost of one in-process re-serialization of the working memory.
    """
    return PipeOutput.model_validate(
        {
            "working_memory": hydrate_working_memory(run_output.output_dict),
            "pipeline_run_id": run_output.pipeline_run_id,
            "graph_spec": run_output.graph_spec_dump,
            "graph_assembly_error": run_output.graph_assembly_error,
            "pipe_io_artifacts": run_output.pipe_io_artifacts_dump,
            "pipe_io_artifacts_error": run_output.pipe_io_artifacts_error,
            "tokens_usages": run_output.tokens_usages_dump,
            "usage_assembly_error": run_output.usage_assembly_error,
            "result_line": run_output.result_line,
        },
        strict=False,
    )


class _OrchestratorPipeRun(PipeRunProtocol):
    """Adapts a mode-selected orchestrator to the `PipeRunProtocol` the base `execute` drives.

    `ApiRunner.execute` injects one of these as `self._pipe_run` so the base `execute` retains
    ALL of its run lifecycle (library setup/teardown, tracer close, pipeline-manager cleanup,
    telemetry, error mapping) while the actual dispatch goes through the per-request
    `orchestration_mode`'s orchestrator instead of the boot-global pipe-run slot. The
    orchestrator's JSON-safe output is rehydrated back into the rich `PipeOutput` the base expects.

    The blocking wait-semantics is intrinsic to `orchestrator.execute` (the protocol's BLOCKING arm —
    it awaits completion and returns the completed-run `PipelexPipeRunOutput`); `/execute` is
    synchronous and always drives this arm, so there is no delivery axis to thread here.
    """

    def __init__(self, *, orchestrator: OrchestratorProtocol, orchestration_mode: str) -> None:
        self._orchestrator = orchestrator
        self._orchestration_mode = orchestration_mode

    @override
    async def run(self, pipe_job: PipeJob, *, delivery_assignment: DeliveryAssignment | None = None) -> PipeOutput:
        run_output = await self._orchestrator.execute(pipe_job=pipe_job, delivery_assignment=delivery_assignment)
        return _pipe_output_from_run_output(run_output)


def _missing_orchestrator_error(*, mode: str, api_config: ApiConfig) -> MissingOrchestratorError:
    """The refusal of a run whose orchestration mode no installed plugin serves, coded by whose choice the mode was.

    A mode the caller named as a per-request override is the caller's to change (`runtime.unsupported`); the
    deployment's own default is the operator's, who installs its plugin (`pipelex.plugin.not_found`).
    """
    if is_callers_override(orchestration_mode=mode, config=api_config):
        return MissingOrchestratorError(mode=mode).with_error_code(CoreCode.RUNTIME_UNSUPPORTED)
    return MissingOrchestratorError(mode=mode).with_error_code(PipelexErrorCode.PLUGIN_NOT_FOUND)


def _missing_bundle_validator_error(*, mode: str, api_config: ApiConfig) -> MissingBundleValidatorError:
    """The `/validate` twin of `_missing_orchestrator_error`, coded the same way by whose choice the mode was."""
    if is_callers_override(orchestration_mode=mode, config=api_config):
        return MissingBundleValidatorError(mode=mode).with_error_code(CoreCode.RUNTIME_UNSUPPORTED)
    return MissingBundleValidatorError(mode=mode).with_error_code(PipelexErrorCode.PLUGIN_NOT_FOUND)


def _json_kind(value: object) -> str:
    """The JSON type a parsed value was sent as, for a refusal that names what the caller sent."""
    match value:
        case bool():
            return "boolean"
        case int() | float():
            return "number"
        case str():
            return "string"
        case list():
            return "array"
        case _:
            return "value"


def _ordered_method_of(
    *,
    library_dirs: list[str] | None,
    methods_dirs: list[Path] | None,
    mthds_contents: list[str] | None,
    submitted_files: Mapping[str, bytes] | None,
) -> OrderedMethod:
    """Where a started run's method is in this process: the one directory the route wrote its tree into, or its contents.

    Raises:
        PipelexUnexpectedError: The runner holds more than one library directory, or none beside no contents: the route
            hands a started run exactly one method, so either is an in-process misuse.
    """
    if library_dirs:
        if len(library_dirs) != 1 or mthds_contents is not None:
            msg = "A started run's method is one written tree or content strings: the runner was handed several."
            raise PipelexUnexpectedError(msg)
        return OrderedMethod(method_dir=Path(library_dirs[0]), methods_dirs=methods_dirs)
    if not mthds_contents:
        msg = "A started run carries its method: the runner was handed neither a written tree nor content strings."
        raise PipelexUnexpectedError(msg)
    return OrderedMethod(mthds_contents=mthds_contents, submitted_files=submitted_files or None)


class ApiRunner(PipelexMTHDSProtocol):
    """API runner that dispatches `execute`, `start`, and `validate` through the per-call plugin registries.

    Every surface resolves the deployment's `orchestration_mode` (config default + optional
    per-request override) and dispatches through a per-call hub registry: `execute` runs a
    top-level pipe through the `OrchestratorRegistry`'s blocking `execute` arm and returns the
    full output, `start` enqueues one through the same registry's fire-and-forget `start` arm,
    `validate_verdict` produces a validation verdict through the `BundleValidatorRegistry`. On the
    orchestrator-agnostic base that means `direct` in-process; a `temporal` mode dispatches to a
    worker when `pipelex-temporal` is installed and selected. The base names no orchestrator and
    imports no orchestrator SDK; a mode with no registered arm fails loud with the matching
    `Missing*Error` (carrying the install hint). Delivery is endpoint-intrinsic — the caller never
    chooses it; only the backend is resolved per request. Dispatch changes the BACKEND, never the
    artifact shapes — every operation answers with the same canonical models as the local runtime.
    """

    @override
    async def execute(
        self,
        pipe_code: str | None = None,
        files: MethodFiles | None = None,
        inputs: PipelineInputs | WorkingMemoryAbstract[Any] | None = None,
        output_name: str | None = None,
        output_multiplicity: VariableMultiplicity | None = None,
        dynamic_output_concept_ref: str | None = None,
        extra: dict[str, Any] | None = None,
        *,
        mthds_contents: list[str] | None = None,
        delivery_assignment: DeliveryAssignment | None = None,
        request_id: str | None = None,
        tree_listing: MethodTreeListing | None = None,
        pipeline_run_id: str | None = None,
        callback_urls: list[str] | None = None,
        requested_orchestration_mode: str | None = None,
    ) -> PipelexRunResultExecute:
        """Execute a method synchronously, dispatching by the resolved `orchestration_mode`.

        Symmetric with `start`: the effective `orchestration_mode` is resolved FIRST (config default
        + optional per-request override, so a forbidden override is refused with a 422 before any
        library load), then the run is dispatched through the hub's `OrchestratorRegistry` instead
        of the boot-global pipe-run slot. `direct` runs in-process on this agnostic base; a
        `temporal` mode dispatches the whole job to a worker and awaits it. A mode with no registered
        orchestrator fails loud with `MissingOrchestratorError` (carrying the install hint).

        `/execute` is synchronous — it returns the full output — so it drives the orchestrator's
        blocking `execute` arm regardless of backend. Wait-semantics is endpoint-intrinsic, never
        requestable, so there is nothing for the caller to get wrong here (the fire-and-forget arm
        is `/start`'s, gated there by an honest capability check).

        The orchestrator is injected as this runner's `_pipe_run` so the inherited base `execute`
        keeps the entire run lifecycle (library setup/teardown, tracer close, pipeline-manager
        cleanup, telemetry, error mapping); only the dispatch backend and the output rehydration
        (`_OrchestratorPipeRun`) change. `request_id` is an API-layer extra threaded into
        `RunMetadata.request_id` for log correlation, so it reaches the job a worker is handed.
        `requested_orchestration_mode` is the optional per-request backend override
        (`PipelineApiExtras.orchestration_mode`).

        The method's trees are listed once for the request: the check of its requirements lists them through
        `tree_listing`, or a listing of its own when none is given, and the run loads them from that same listing.

        `pipeline_run_id` is the run's id when the caller chose it, honored as `start` honors it: a run of the same
        caller (`user_id`) still in flight under the same id refuses this one with a 409 `pipelex.run.already_exists`. `callback_urls` are the
        caller's webhooks (`pipelex_api.run_webhooks`): each receives the run's signed `run.finished` event when the run
        ends, before this call returns, and a runner whose operator configured no signing secret refuses them with a
        422 `pipelex.webhook.secret_not_configured` before anything loads. Their delivery never changes the run's outcome.
        """
        # The route resolves a method sent as `files` into a written tree before it calls this runner, which takes it
        # as its library directory, so the map reaches the runner only from in-process code, and is refused as the
        # base runner refuses it, before any backend is looked up.
        refuse_method_files(files=files)
        caller_urls = caller_webhook_urls(callback_urls=callback_urls)
        ensure_caller_webhooks_signable(caller_urls=caller_urls)
        # Resolve the effective orchestration mode FIRST — a per-request override the deployment
        # policy forbids is refused (422) here, before any library load / run registration. Mirrors start().
        api_config = get_api_config()
        orchestration_mode = resolve_orchestration_mode(requested_orchestration_mode, config=api_config)
        orchestrator = get_orchestrator_registry().get_optional(mode=orchestration_mode)
        if orchestrator is None:
            raise _missing_orchestrator_error(mode=orchestration_mode, api_config=api_config)
        listing = tree_listing if tree_listing is not None else MethodTreeListing()
        await self._ensure_served_method_requirements_met(tree_listing=listing)

        # Dispatch the run through the mode-selected orchestrator by injecting it as this runner's
        # PipeRun, then delegate to the base execute, which owns the full run lifecycle. The
        # ApiRunner is constructed per request, so mutating _pipe_run here is request-scoped.
        # `/execute` is synchronous, so it drives the orchestrator's BLOCKING `execute` arm.
        self._pipe_run = _OrchestratorPipeRun(orchestrator=orchestrator, orchestration_mode=orchestration_mode)
        return await super().execute(
            pipe_code=pipe_code,
            files=files,
            mthds_contents=mthds_contents,
            inputs=inputs,
            output_name=output_name,
            output_multiplicity=output_multiplicity,
            dynamic_output_concept_ref=dynamic_output_concept_ref,
            extra=extra,
            delivery_assignment=execute_delivery_assignment(caller_urls=caller_urls, delivery_assignment=delivery_assignment),
            request_id=request_id,
            tree_listing=listing,
            pipeline_run_id=pipeline_run_id,
        )

    @override
    async def start(
        self,
        pipe_code: str | None = None,
        files: MethodFiles | None = None,
        inputs: PipelineInputs | WorkingMemoryAbstract[Any] | None = None,
        output_name: str | None = None,
        output_multiplicity: VariableMultiplicity | None = None,
        dynamic_output_concept_ref: str | None = None,
        extra: dict[str, Any] | None = None,
        *,
        mthds_contents: list[str] | None = None,
        pipeline_run_id: str | None = None,
        callback_urls: list[str] | None = None,
        request_id: str | None = None,
        requested_orchestration_mode: str | None = None,
        validated_runtime_version: str | None = None,
    ) -> PipelexRunResultStart:
        """Start a method run asynchronously: hand it to the resolved orchestrator, loading nothing.

        `/start` only dispatches. It does not judge the method's `requirements.txt`, load its library, resolve its entry
        pipe, shape its inputs or open a tracer: the orchestrator's worker does all of that, and is the only process that
        loads the method (`pipelex.pipeline.ordered_run_setup`). What the start keeps needs no method: the webhook
        signing checks, the orchestration mode and its fire-and-forget capability, the parameters the host states for
        the run (`make_pipe_run_order`, the checks a run's setup makes before it registers anything), the run's id,
        minted here when the caller chose none, and the dispatch of a `PipeRunOrder` with the `OrderedMethod` saying
        where the method is in this process. A method the worker cannot load fails as a run, with the typed error this
        start answered while it loaded the method itself, recorded on the run.

        `/start` is genuinely fire-and-forget, so it is HONEST about its capability: the resolved mode's orchestrator is
        looked up and its `supports_fire_and_forget` checked before dispatch. A blocking-only orchestrator (the
        in-process `direct` base) is refused with a 501 (`runtime.unsupported`) — use `/execute`. A mode with no
        registered orchestrator fails loud with `MissingOrchestratorError` (carrying the install hint).

        `pipeline_run_id` is the client-supplied run identifier, honored (the protocol lets an implementation decline
        it), and `StartAck.pipeline_run_id` echoes it, or the one minted here. `callback_urls` are the caller's webhooks:
        each receives the run's signed `run.finished` event, and a runner whose operator configured no signing secret
        refuses them with a 422 before anything is dispatched. The deployment's own completion target,
        `COMPLETION_CALLBACK_URL`, is notified beside them (`pipelex_api.run_webhooks`). `extra` is the protocol's
        generic extension slot, which nothing on the wire reaches: a non-empty value is an in-process misuse and is
        rejected. `request_id` rides the order to the worker for log correlation. `requested_orchestration_mode` is the
        optional per-request backend override, resolved against the deployment's policy. `validated_runtime_version` is
        the runtime version the host's validation stamp says validated the method: a worker running that version does
        not validate it again, and any other validates it (load and dry run) before it runs.

        The ack carries no `crate_fingerprint`: no crate is built here, the worker builds it.
        """
        # The route resolves a method sent as `files` into a written tree before it calls this runner, which takes it
        # as its library directory, so the map reaches the runner only from in-process code, and is refused as the
        # base runner refuses it.
        refuse_method_files(files=files)
        if extra:
            # Nothing on the wire reaches `extra`: the route parses the extras itself and passes them by name, so a
            # value here is a fault of the in-process code calling this runner, never the caller's.
            msg = f"ApiRunner defines no extension args beyond its named ones; got {sorted(extra)}."
            raise PipelexUnexpectedError(msg)
        if inputs is not None and not isinstance(inputs, dict):
            # The route passes the inputs as the caller sent them, a JSON object: a working memory reaches this runner
            # only from in-process code, and it cannot travel to a worker as raw inputs.
            msg = f"ApiRunner.start takes the run's inputs as raw JSON, never as a {type(inputs).__name__}."
            raise PipelexUnexpectedError(msg)
        # The caller's webhooks this runner cannot sign, and a completion target it cannot sign, are refused before
        # anything else is looked up.
        caller_urls = start_caller_webhook_urls(callback_urls=callback_urls, pipeline_run_id=pipeline_run_id)
        ensure_caller_webhooks_signable(caller_urls=caller_urls)
        ensure_completion_target_configured()
        # Resolve the effective orchestration mode — a per-request override the deployment policy forbids is refused
        # (422) here. Then look up the orchestrator and check its async capability: `/start` is fire-and-forget, so a
        # blocking-only orchestrator (direct on the agnostic base) is refused HONESTLY with a 501 `runtime.unsupported`
        # instead of silently running blocking and acking.
        api_config = get_api_config()
        orchestration_mode = resolve_orchestration_mode(requested_orchestration_mode, config=api_config)
        orchestrator = get_orchestrator_registry().get_optional(mode=orchestration_mode)
        if orchestrator is None:
            raise _missing_orchestrator_error(mode=orchestration_mode, api_config=api_config)
        if not orchestrator.supports_fire_and_forget:
            msg = (
                f"Orchestration mode '{orchestration_mode}' cannot honor fire-and-forget delivery: /start requires an "
                f"async-capable orchestration, and this deployment has none. Use /execute (synchronous) instead."
            )
            raise AsyncExecutionNotEnabledError(msg)
        created_at = get_current_iso_timestamp()
        method = _ordered_method_of(
            library_dirs=self.library_dirs,
            methods_dirs=self.methods_dirs,
            mthds_contents=mthds_contents,
            submitted_files=self.submitted_files,
        )
        order = make_pipe_run_order(
            pipeline_run_id=pipeline_run_id,
            pipe_code=pipe_code,
            inputs=cast("dict[str, Any] | None", inputs),
            output_name=output_name,
            output_multiplicity=output_multiplicity,
            dynamic_output_concept_ref=dynamic_output_concept_ref,
            pipe_run_mode=self.pipe_run_mode,
            user_id=self.user_id,
            storage_scope=self.storage_scope,
            read_scope=self.read_scope,
            extras=self.extras,
            method_id=self.method_id,
            method_address=self.method_address,
            capture_pipe_codes=self.capture_pipe_codes,
            max_declared_item_count=self.max_declared_item_count,
            max_loop_turns=self.max_loop_turns,
            template_bindings=self.template_bindings,
            request_id=request_id,
            validated_runtime_version=validated_runtime_version,
        )
        # Its results stored (with NO `key_prefix`: the runtime owns the `results/` leaf), the deployment's completion
        # target notified, then the caller's webhooks sent their event. The completion URL is dropped from the caller's
        # again now that the run's id is resolved, since the deployment's URL may name it.
        delivery_assignment = start_delivery_assignment(caller_urls=caller_urls, pipeline_run_id=order.pipeline_run_id)
        # The orchestrator hands the method over before `start` returns (`OrchestratorProtocol`): the route removes the
        # directory it wrote the method into once this returns.
        dispatch_ack = await orchestrator.start(order=order, method=method, delivery_assignment=delivery_assignment)

        return PipelexRunResultStart(
            pipeline_run_id=order.pipeline_run_id,
            created_at=created_at,
            state=RunState.STARTED,
            workflow_id=dispatch_ack.workflow_id,
        )

    async def _ensure_served_method_requirements_met(self, *, tree_listing: MethodTreeListing) -> None:
        """Refuse the request's method when its requirements.txt is not met, before anything loads or is dispatched.

        This runner's `library_dirs` are the directories it wrote the request's method tree into, the caller's own,
        whose load reports a requirements refusal as the caller's too; judging it here first refuses the run before
        any library opens or any run is registered, naming no path on this host. The tree is held as written, so its
        listing is the tree the request sent. The listing reads and hashes files, so it runs off the event loop, in the method-load pool,
        and it is made through `tree_listing`, which the caller hands to the request's load, so the load reads the trees
        checked here without listing them again.

        A refusal of the method is the invalid verdict the load of the same directories gives, through the one translation
        the run path's load uses (`translate_to_validate_bundle_error`): a `method.invalid` problem whose items each keep
        their own code, a `method.dependency_missing` or a `method.package_invalid` located at `requirements.txt` and at the
        line refused. A run answers it as a 422, and a validation as its invalid verdict.

        Raises:
            ValidateBundleError: The method's requirements.txt holds a line the standard refuses, or the PipeFunc
                environment does not meet the method's requirements, or the deployment refuses them with its own reason.
            HostLibraryTreeError: A directory of the request could not be listed as a method tree.
            PipeFuncPackageSetUnstatedError: The deployment states no package set for its PipeFunc sandbox.
        """
        if not self.library_dirs:
            return
        library_dirs = [Path(library_dir) for library_dir in self.library_dirs]
        # In the method-load pool, whose cancellation waits for the check to end: the directories it lists are removed
        # when the request's scope exits, which a client disconnect can make happen while the check still hashes them.
        # The directories are the caller's (`library_dirs_are_callers`), so their refusal is translated as their load's is.
        # They are judged for this runner's caller, whom the load that follows makes current itself.
        with scoped_caller_identity(caller_identity=self.caller_identity), translate_to_validate_bundle_error():
            await run_method_load(ensure_served_method_requirements_met, library_dirs=library_dirs, tree_listing=tree_listing)

    async def validate_verdict(
        self,
        *,
        mthds_contents: list[str] | None,
        mthds_sources: list[str] | None,
        allow_signatures: bool,
        requested_orchestration_mode: str | None,
        graph_pipe_code: str | None,
        request_id: str | None,
        method_dir: Path | None = None,
    ) -> PipelexValidationReport | BundleValidationFailure:
        """Validate MTHDS bundles, returning the verdict as a value (the route maps it to a 200).

        Mode-aware, mirroring `start`: the effective `orchestration_mode` is resolved FIRST (config
        default + optional per-request override, so a forbidden override is refused with a 422
        before any library load), then dispatched through the hub's `BundleValidatorRegistry`.
        `direct` validates in-process on this agnostic base; a `temporal` mode dispatches the
        whole job to a worker (`pipelex-temporal`). A mode with no registered validator fails
        loud with `MissingBundleValidatorError` (carrying the install hint). Validation is inherently
        blocking, so there is no delivery axis here — the registry holds one validator per mode.

        Returns the verdict, not a raise: the valid `PipelexValidationReport`, or the
        `BundleValidationFailure` an invalid bundle produces (carrying `validation_errors`). A genuine
        no-verdict infra fault propagates to the global problem+json handler (5xx). The route
        discriminates on `isinstance(verdict, PipelexValidationReport)`.

        `mthds_sources` is the optional per-content source-threading hook: each source lands on
        the corresponding `blueprint.source`, so the structured `validation_errors` on a failure —
        and the `bundle_blueprint` on success — carry a real `source` instead of `None`. The route
        maps a length mismatch to a 422 before we get here; `None` keeps the sourceless behavior.
        `library_dirs` is host context the in-process arm needs; a dispatched arm ignores it (the
        worker loads its own library), so the requirements.txt of the methods they hold is checked here
        first, for every arm, and a method whose requirements are not met is an invalid verdict. A
        method with no entry pipe validates fine and simply carries `graph_spec=None` (D2 — no
        precondition).

        `graph_pipe_code` is the pipe the best-effort graph is drawn from, resolved the way a run
        resolves its entry pipe; `None` keeps the runtime's default, the entry pipe of
        `method_dir`, with no graph when it has none, or the first `main_pipe` inline contents
        declare. The route passes the entry pipe of a method tree, so the graph shows the pipe a
        selector-less run of that method executes.

        `method_dir` is the directory a method tree the request carries was written as, by `files` or
        fetched by `method_ref`: the validation loads it whole, with this runner's `methods_dirs`, in
        place of `mthds_contents`, which is then None, and its refusals are the method's verdict.

        This runner's `read_scope` is handed to the validator as the scope of the blob store a dispatched
        arm hands the method's trees to its worker through. The route builds a validating runner with the
        `read_scope` its request names, `None` when it names none, and never with the caller's id a run
        would fall back to: nothing lists or erases what a validation would leave under that prefix.

        `request_id` is the id of the request being served, which the route reads with `request_id_of`, handed to the
        validator as a run's request id is put on its metadata: the in-process validator binds it for the sweep, and a
        validator dispatching to a worker carries it there, so the worker's lines for this validation carry it too. It
        is required, `None` meaning the request has none, so a route cannot leave it out by accident.

        The method's trees are listed once for the request: the requirements check lists them, and the validation is
        called with that listing in scope (`scoped_tree_listing`), which the in-process validator loads the trees from,
        while a validator dispatching to a worker never reads it.
        """
        # Resolve the effective mode FIRST — a per-request override the deployment policy forbids
        # is refused (422) here, before any validator dispatch / library load. Mirrors start().
        api_config = get_api_config()
        orchestration_mode = resolve_orchestration_mode(requested_orchestration_mode, config=api_config)
        validator = get_bundle_validator_registry().get_optional(mode=orchestration_mode)
        if validator is None:
            raise _missing_bundle_validator_error(mode=orchestration_mode, api_config=api_config)
        library_dirs = [Path(library_dir) for library_dir in self.library_dirs] if self.library_dirs else None
        # The method's requirements.txt is judged here, on the runner, which holds the method's files and the package set
        # its PipeFunc steps run with, before any dispatch, so a refusal reaches the caller whichever validator runs. A
        # worker a method tree's validation is dispatched to never reads these directories: it receives the method's
        # trees through its method file store and judges their requirements again as it loads them. A refusal is the
        # method's invalid verdict, the same one a run of it is refused with before its files load.
        tree_listing = MethodTreeListing()
        try:
            await self._ensure_served_method_requirements_met(tree_listing=tree_listing)
        except ValidateBundleError as invalid_method:
            return BundleValidationFailure(
                problem=invalid_method.to_problem(view=ProblemView.OPERATOR),
                validation_errors=invalid_method.validation_error_items(),
            )
        # The validator seam takes no listing: the one the requirements check made is in scope around the call, so the
        # in-process validator loads the trees it checked without listing them again.
        with scoped_tree_listing(tree_listing=tree_listing):
            verdict = await validator.validate_bundles(
                mthds_contents=mthds_contents,
                mthds_sources=mthds_sources,
                allow_signatures=allow_signatures,
                # A method directory is the whole method: no library directory loads beside it.
                library_dirs=None if method_dir is not None else library_dirs,
                method_dir=method_dir,
                methods_dirs=self.methods_dirs if method_dir is not None else None,
                # A validation is not a run, but its dry runs and its `pipe_dry_run` event are still
                # done for the caller this runner was built for — the user and groups a run would state.
                caller_identity=self.caller_identity,
                graph_pipe_code=graph_pipe_code,
                # The files submitted with the contents, which the validation's dry run reads, the template check included.
                submitted_files=self.submitted_files,
                # The scope the host named, under which a dispatched validator's worker reads the method's trees.
                read_scope=self.read_scope,
                # The request's id, which a dispatched validator carries to its worker for the lines written there.
                request_id=request_id,
                # The request's maximum declared item count, which a dispatched validator carries to its worker.
                max_declared_item_count=self.max_declared_item_count,
            )
        # The core seam types its valid arm at the protocol-level ValidationReport (a leaf type)
        # to stay import-acyclic in core; every registered validator in fact produces the canonical
        # PipelexValidationReport. Recover the precise type here — the single narrowing point — so
        # the route's `isinstance(verdict, BundleValidationFailure)` yields the report on the else arm.
        return cast("PipelexValidationReport | BundleValidationFailure", verdict)


# The object keys a kajson decoder reads as class markers: `__class__` and `__module__` name a class to
# import and instantiate, and kajson reserves every key starting with `__kajson` for itself. The same set
# the hosted platform refuses before it forwards a run body.
_RESERVED_OBJECT_KEYS = frozenset({"__class__", "__module__"})
_RESERVED_OBJECT_KEY_PREFIX = "__kajson"


def _find_reserved_object_key(payload: object) -> str | None:
    """Return the first reserved object key found at any depth of a parsed JSON value, or `None`.

    Walks every object key at every depth with an explicit stack, so a deeply nested body cannot
    exhaust the interpreter's recursion budget here. Values are never inspected: a string that
    merely contains `__class__` is data, not a marker.
    """
    stack: list[object] = [payload]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, value in cast("dict[str, object]", current).items():
                if key in _RESERVED_OBJECT_KEYS or key.startswith(_RESERVED_OBJECT_KEY_PREFIX):
                    return key
                stack.append(value)
        elif isinstance(current, list):
            stack.extend(cast("list[object]", current))
    return None


def _decode_body(body: bytes) -> dict[str, Any]:
    """Parse the run body as plain JSON and confirm it is an object. Raises 422 if not.

    The body is parsed as plain JSON by `decode_json_body`, never with kajson. kajson reads a
    `{"__class__": ..., "__module__": ...}` object as an order to import that module and
    instantiate that class, so decoding a caller's body with it let any caller run code on the
    server (`subprocess.Popen` included) before a single field was validated. The MTHDS Protocol
    wire is plain JSON, and no client sends class markers.

    Parsing as plain data is not enough on its own: a marker accepted as an ordinary dict comes
    back to life the moment the runtime round-trips the inputs through kajson. So the caller,
    `_parse_request`, refuses a key a kajson decoder treats as a marker at any depth with a 422
    `pipelex.security.reserved_key` (`_refuse_reserved_object_keys`), once the run's extras are bound
    for the security event that refusal logs.

    The parse is `decode_json_body`'s, so its failures are caller mistakes answered with a 422
    `request.malformed` rather than a sanitized 500: a body nested deeper than `MAX_JSON_NESTING_DEPTH`,
    refused before it is parsed whatever the interpreter and its stack, a body that is not UTF-8,
    and one that is not JSON. A body that parses to anything but an object is a 422 `request.invalid`.
    """
    decoded = decode_json_body(body)
    if not isinstance(decoded, dict):
        msg = "Request body must be a JSON object"
        raise RunnerRequestError(msg, field=WHOLE_BODY_FIELD)
    return cast("dict[str, Any]", decoded)


def _refuse_reserved_object_keys(request_data: dict[str, Any]) -> None:
    """Refuse a body holding an object key a kajson decoder reads as a class marker, at any depth, with a 422.

    The refusal is a security rule's, `pipelex.security.reserved_key`, so it logs a security event, which names the
    kind of thing refused and never the key. The problem's `keys` parameter names the key the caller sent, bounded as
    the correlation fields are.
    """
    reserved_key = _find_reserved_object_key(request_data)
    if reserved_key is not None:
        # The key is the caller's, as long as the body allows (any `__kajson…` key matches): echo it bounded.
        shown_key = reserved_key if len(reserved_key) <= _MAX_CORRELATION_FIELD_LEN else f"{reserved_key[:_MAX_CORRELATION_FIELD_LEN]}…"
        msg = (
            f"Request body contains the reserved object key '{shown_key}'. A run request is plain JSON: "
            f"no object in it may carry a '__class__' or '__module__' key, or a key starting with '{_RESERVED_OBJECT_KEY_PREFIX}'."
        )
        raise ReservedObjectKeyError(msg, keys=[shown_key])


_ExtrasT = TypeVar("_ExtrasT", bound=PipelineApiExtras)


def _validate_extras(request_data: dict[str, Any], *, extras_model: type[_ExtrasT]) -> _ExtrasT:
    """Validate the API-server-only fields `extras_model` declares, read straight off the body.

    `/execute` validates against `PipelineApiExtras` and `/start` against `PipelineApiStartExtras`, which adds the fields
    only `/start` reads, so a start-only field sent to `/execute` is an undeclared key, ignored as any other.

    The whole body is validated rather than a hand-copied subset of its keys: the model
    ignores keys it does not declare, so a field added to it is read off the wire with no
    second list to keep in step. Such a list would drop a forgotten key SILENTLY, and for
    `storage_scope` that is worse than an error: the run falls back to the caller's own id
    and writes to the wrong prefix while reporting success.

    A field the model refuses is a 422 `request.invalid` with one item per refused field (`refused_request_error`),
    except a callback URL the SSRF rules refuse, which is answered as its own security refusal,
    `security.input_url_refused`, whatever else failed (`callback_url_refusal_in`).
    """
    try:
        return extras_model.model_validate(request_data)
    except ValidationError as exc:
        faults = exc.errors()
        raise (callback_url_refusal_in(faults=faults) or refused_request_error(faults=faults, located_by_request_part=False)) from exc


# Per-field bound applied at the request.state binding site so an oversized
# caller-supplied `pipe_code` cannot blow up the size of every record the request emits.
# `RunRequest.pipe_code` carries no Pydantic `max_length`; this is the
# narrow cap that protects the structured error log without changing the
# upstream type contract. 256 covers any realistic pipe code (kebab-case
# identifier, typically tens of chars) with headroom.
_MAX_CORRELATION_FIELD_LEN = 256


def _coerce_correlation_field(value: Any) -> str | None:
    """Normalize a body-derived correlation identifier for `request.state` binding.

    Returns `None` when the value is missing, empty, or non-string — so the
    handler's `_pipe_code_of` / `_pipeline_run_id_of` getters see a uniform
    `None` and the error record carries no attribute at all, rather than an
    empty string a downstream query would read as a real value. Truncates
    oversized strings to `_MAX_CORRELATION_FIELD_LEN` so a caller cannot
    inflate every error record the request emits by sending a megabyte-long
    pipe_code.
    """
    if not isinstance(value, str) or not value:
        return None
    return value[:_MAX_CORRELATION_FIELD_LEN]


class _ParsedRunRequest(NamedTuple):
    """An `/execute` request's body as the route reads it: the typed request, its extras, and its raw bytes."""

    run_request: RunRequest
    extras: PipelineApiExtras
    body: bytes
    """The raw body, which a method sent as `files` is read from, keeping what only the JSON text holds."""


class _ParsedStartRequest(NamedTuple):
    """A `/start` request's body as the route reads it: the typed request, its start extras, and its raw bytes."""

    run_request: RunRequest
    extras: PipelineApiStartExtras
    body: bytes
    """The raw body, which a method sent as `files` is read from, keeping what only the JSON text holds."""


async def _parse_request(request: Request) -> _ParsedRunRequest:
    """Parse and validate an `/execute` request's body (`_parse_body`)."""
    run_request, extras, body = await _parse_body(request, extras_model=PipelineApiExtras)
    return _ParsedRunRequest(run_request=run_request, extras=extras, body=body)


async def _parse_start_request(request: Request) -> _ParsedStartRequest:
    """Parse and validate a `/start` request's body (`_parse_body`), its start-only extras included."""
    run_request, extras, body = await _parse_body(request, extras_model=PipelineApiStartExtras)
    return _ParsedStartRequest(run_request=run_request, extras=extras, body=body)


async def _parse_body(request: Request, *, extras_model: type[_ExtrasT]) -> tuple[RunRequest, _ExtrasT, bytes]:
    """Parse and validate the request body.

    Splits the body into:
      1. The upstream `RunRequest` (pipe_code, mthds_contents, inputs, …),
         parsed as plain JSON by `_decode_body`, then refused by `_refuse_reserved_object_keys` if it carries a class marker.
      2. `extras_model`, `PipelineApiExtras` or `/start`'s `PipelineApiStartExtras` (pipeline_run_id, callback_urls,
         orchestration_mode, storage_scope, analytics_groups, …) validated by Pydantic — callback_urls
         are checked for scheme + private/loopback hosts to harden against SSRF.

    Body size is capped upstream by `request_body_size_middleware`.
    """
    body = await request.body()
    request_data = _decode_body(body)
    # The run's opaque extras, read before anything else is refused, so that the security event a refusal of this request
    # logs before any run carries them, a reserved object key or a callback URL, still names whose request it was.
    bind_run_extras(request=request, body=request_data)
    _refuse_reserved_object_keys(request_data)
    # Bind body-derived correlation identifiers onto `request.state` as soon as
    # the raw dict is in hand — before `_validate_extras` or `from_body`, so a
    # later validation failure (a rejected callback URL, a Pydantic coercion
    # error on a sibling field) still rides the identifiers the caller named.
    # `_coerce_correlation_field` normalizes empty / non-string / oversized.
    # Mirrors the `_set_request_user` pattern in `pipelex_api.security` (binding the
    # earliest known identity onto the request).
    request.state.pipe_code = _coerce_correlation_field(request_data.get("pipe_code"))
    request.state.pipeline_run_id = _coerce_correlation_field(request_data.get("pipeline_run_id"))
    extras = _validate_extras(request_data, extras_model=extras_model)
    try:
        run_request = RunRequest.from_body(request_data)
    except ValidationError as exc:
        # A body whose fields fail Pydantic coercion is a caller mistake, not a server fault, so it maps to
        # a 422 `request.invalid`, one item per refused field, rather than escaping to the generic-500 fallback.
        # A body naming its run source wrongly, or none, is refused by `from_body` as a `PipelexRequestError`
        # instead, which needs no catch here: it is a `PipelexError` carrying `request.invalid` or
        # `request.unsupported`, and the global handler answers it with its code.
        raise refused_request_error(faults=exc.errors(), located_by_request_part=False) from exc
    return run_request, extras, body


class _ResolvedRunSource(NamedTuple):
    """What the run routes hand the runner, whatever the request's source form was."""

    mthds_contents: list[str] | None
    library_dirs: list[str] | None
    library_dirs_are_callers: bool
    """Whether `library_dirs` hold the caller's own method, so a refusal while loading them is the caller's (a 422)."""
    methods_dirs: list[Path] | None
    pipe_code: str | None
    method_provenance: MethodProvenance | None
    submitted_files: dict[str, bytes] | None
    """The files `resources` sends beside `mthds_contents`; beside a method tree they join the tree instead."""


async def _request_method_of(
    *, run_request: RunRequest, body: bytes, blob_store: RunnerBlobStore, caller_identity: CallerIdentity
) -> RequestMethod | None:
    """The method a run request carries as a tree, `files` or `bundle_b64`, read in full, or None when it carries none.

    The files `resources` sends join the tree. Every tree is recorded in the blob store once the Python gate passed.
    """
    if run_request.bundle_b64 is not None and run_request.files is not None:
        msg = "Provide either bundle_b64 or files, not both"
        raise RunnerRequestError(msg, field=BUNDLE_FIELD)
    request_method: RequestMethod | None
    if run_request.bundle_b64 is not None:
        request_method = await read_archive_method(bundle_b64=run_request.bundle_b64)
    elif run_request.files is not None or run_request.dependencies is not None:
        # Only a body sending a tree is parsed again, keeping its pairs; an inline run never pays a second parse.
        request_method = await read_request_method(documents=tree_documents_of(body=body), blob_store=blob_store)
    else:
        request_method = None
    if request_method is None:
        return None
    request_method = with_resources(request_method=request_method, resources=decode_bundle_resources(resources=run_request.resources))
    ensure_method_holds_a_bundle(request_method=request_method, label="This method")
    await ensure_python_allowed_async(
        request_method=request_method, label="This method", origin=CustomCodeOrigin.BUNDLE, caller_identity=caller_identity
    )
    await record_request_method(request_method=request_method, blob_store=blob_store)
    return request_method


@asynccontextmanager
async def _run_source(
    *, run_request: RunRequest, body: bytes, blob_scope: str, caller_identity: CallerIdentity, selects_entry: bool = True
) -> AsyncGenerator[_ResolvedRunSource, None]:
    """Resolve the request's run source: a method tree (`files`, `bundle_b64` or a `method_ref`), or the inline contents.

    A method tree is written into a temporary directory in a worker thread and held as written, then handed to the runner as its one
    library directory, the caller's own, with the dependency trees it carries as `methods_dirs`: the load reads the
    tree whole, its `.mthds` files as the method's bundles and every other file as one a step may read, such as a
    `PipeDocGen` template or a `PipeFunc` module, and names each by its tree path. A refusal while loading it is the
    caller's invalid method, a 422. With no `pipe_code`, the run starts at the protocol's entry pipe
    (`select_tree_entry`): the `main_pipe` of the manifest at the tree's root, in a domain exporting it, or, in a
    method with no manifest, the one `main_pipe` its bundles declare. A `method_ref` is fetched and read
    from its commit's git objects (`pipelex_api.method_source`), its provenance riding back so the routes can put it on
    the response, and is fetched for `caller_identity`, the caller of the request (`get_request_caller_identity`): it is counted
    against its user (`MethodFetches`), and the work policy is told it.
    The directory is removed when the run returns. `selects_entry` False leaves `pipe_code` as the caller named it, None
    included, for a route that loads nothing, `/start`, whose worker selects the entry pipe as it loads the method.

    Inline `mthds_contents` keep their path: the contents load as strings, and the files `resources` sends travel as
    the runtime's `submitted_files`.

    Security gate: a method shipping custom Python (`.py`) is only honored on a sandbox-hosted deployment, refused with
    a 501 before anything is written, on every request shape: `ensure_python_allowed` for a method tree,
    `ensure_submitted_python_allowed` for the files the inline path's `resources` sends.
    """
    method_provenance: MethodProvenance | None = None
    method_label = REQUEST_METHOD_LABEL
    if run_request.method_ref is not None:
        fetched = await fetched_method_async(method_ref=run_request.method_ref, caller_identity=caller_identity)
        request_method: RequestMethod | None = fetched.request_method
        ensure_method_holds_a_bundle(request_method=fetched.request_method, label=f"Method package {fetched.label}")
        await ensure_python_allowed_async(
            request_method=fetched.request_method,
            label=f"Method package {fetched.label}",
            origin=CustomCodeOrigin.PACKAGE,
            caller_identity=caller_identity,
        )
        method_provenance = fetched.provenance
        method_label = fetched.label
    else:
        request_method = await _request_method_of(
            run_request=run_request,
            body=body,
            blob_store=RunnerBlobStore.make_for_scope(scope=blob_scope),
            caller_identity=caller_identity,
        )
    if request_method is None:
        submitted_files = decode_bundle_resources(resources=run_request.resources)
        await ensure_submitted_python_allowed_async(submitted_files=submitted_files, label="This method", caller_identity=caller_identity)
        yield _ResolvedRunSource(
            mthds_contents=run_request.mthds_contents,
            library_dirs=None,
            library_dirs_are_callers=False,
            methods_dirs=None,
            pipe_code=run_request.pipe_code,
            method_provenance=None,
            submitted_files=submitted_files,
        )
        return
    pipe_code = run_request.pipe_code
    if not pipe_code and selects_entry:
        # Reading the entry pipe parses every bundle, so it runs as a method load: off the event loop, its pattern
        # searches charged to one method load's budget.
        with scoped_caller_identity(caller_identity=caller_identity):
            entry = await run_method_load(select_tree_entry, tree=request_method.tree, method_label=method_label)
        pipe_code = entry.pipe_ref
    async with written_method_async(request_method=request_method, caller_identity=caller_identity) as written:
        yield _ResolvedRunSource(
            mthds_contents=None,
            library_dirs=[str(written.method_dir)],
            library_dirs_are_callers=True,
            methods_dirs=written.methods_dirs,
            pipe_code=pipe_code,
            method_provenance=method_provenance,
            submitted_files=None,
        )


@router.post(
    "/execute",
    # Documented 200 = the run result with the WIRE-shaped `pipe_output`: the handler returns a
    # `JSONResponse` built from a trimmed dump, so FastAPI never serializes through this model —
    # it is purely what the artifact publishes, and it must match `apply_tokens_usage_wire_shape`.
    response_model=PipelexApiExecuteResponse,
    # On top of the composite router's shared 401/413/422/500: a `read_scope` outside the caller's own (403), the
    # `method_ref` package-not-found 404, the provider rate-limit passthrough (429) — `/execute` is the only route that runs inference, so
    # it is the only one that can be rate-limited upstream — or a caller past its share of `method_ref` fetches (429) and a fetch
    # past its deadline (503), an upstream service failing the run (502) or not answering in time (504), the 409 of a
    # client-supplied `pipeline_run_id` still registered for an in-flight run, as on `/start`, and the custom-code sandbox
    # gate's 501 on a bundle or a fetched package. Its 500 names, beside the shared one's codes, a damaged blob a `files`
    # map names by hash.
    responses={
        403: PROBLEM_403_READ_SCOPE,
        404: PROBLEM_404_METHOD_PACKAGE,
        409: PROBLEM_409_DUPLICATE_RUN,
        429: PROBLEM_429,
        500: PROBLEM_500_HELD_BLOBS,
        501: PROBLEM_501_RUN_POLICY,
        502: PROBLEM_502_EXECUTE,
        503: PROBLEM_503_METHOD_FETCH,
        504: PROBLEM_504_PROVIDER_TIMEOUT,
    },
    # Documented body = the protocol's RunRequest plus THIS server's own extensions:
    # `pipeline_run_id`, `callback_urls` and `orchestration_mode` (a policy-gated per-request override). The
    # body is read through the raw Request (plain JSON with the reserved-key
    # refusal — see `_parse_request`), so FastAPI cannot infer a typed body parameter;
    # document it explicitly so the committed OpenAPI artifact (and protocol
    # conformance tooling) publishes the request schema. `responses=` and
    # `openapi_extra` touch different members of the operation object, so both land.
    openapi_extra={
        "x-mthds-protocol": True,
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": PipelexApiExecuteRequest.model_json_schema()}},
        },
    },
)
async def execute(request: Request) -> JSONResponse:
    """Execute a method synchronously and return its full output (MTHDS Protocol `POST /execute`).

    The backend is selected by the resolved `orchestration_mode` (deployment default + optional
    policy-gated per-request override via the `orchestration_mode` extra), symmetric with `/start` —
    not by `boot_orchestrator`. `/execute` is synchronous, so it dispatches with `BLOCKING` delivery
    regardless of backend (wait-semantics is endpoint-set, never requestable). Pipelex domain
    failures propagate untouched: the global `PipelexError` handler in `pipelex_api.exception_handlers`
    turns them into an RFC 7807 problem response.

    A client-supplied `pipeline_run_id` is honored as `/start` honors it. Each of the `callback_urls` receives the run's
    signed `run.finished` event before the response is sent; their delivery never changes the response.
    """
    run_request, extras, body = await _parse_request(request)
    # Webhooks this runner cannot sign are refused before the method is fetched or written.
    ensure_caller_webhooks_signable(caller_urls=caller_webhook_urls(callback_urls=extras.callback_urls))
    scopes = _resolve_run_scopes(request, extras=extras)
    blob_scope = resolve_blob_scope(request, read_scope=scopes.read_scope)
    # A binding names a file by hash: one the caller's own blobs do not hold is refused before the method is fetched.
    await require_bound_templates_held(blob_scope=blob_scope, template_bindings=extras.template_bindings)
    async with _run_source(run_request=run_request, body=body, blob_scope=blob_scope, caller_identity=get_request_caller_identity(request)) as source:
        runner = ApiRunner(
            user_id=get_request_user_id(request),
            storage_scope=scopes.storage_scope,
            read_scope=scopes.read_scope,
            extras=extras.analytics_groups,
            method_id=extras.method_key,
            method_address=source.method_provenance.address if source.method_provenance is not None else None,
            capture_pipe_codes=extras.capture_pipe_codes,
            max_declared_item_count=extras.max_declared_item_count,
            max_loop_turns=extras.max_loop_turns,
            template_bindings=extras.template_bindings,
            library_dirs=source.library_dirs,
            library_dirs_are_callers=source.library_dirs_are_callers,
            methods_dirs=source.methods_dirs,
            submitted_files=source.submitted_files,
        )
        response = await runner.execute(
            pipe_code=source.pipe_code,
            mthds_contents=source.mthds_contents,
            inputs=run_request.inputs,
            output_name=run_request.output_name,
            output_multiplicity=run_request.output_multiplicity,
            dynamic_output_concept_ref=run_request.dynamic_output_concept_ref,
            request_id=request_id_of(request),
            pipeline_run_id=extras.pipeline_run_id,
            callback_urls=extras.callback_urls,
            requested_orchestration_mode=extras.orchestration_mode,
        )
    # The response dump carries the full internal usage models on
    # `pipe_output.tokens_usages`; the client boundary gets the trimmed
    # `TokensUsageRecord` wire shape instead (pipelex owns the shape authority).
    response_dump = response.model_dump(mode="json", serialize_as_any=True, by_alias=True)
    apply_tokens_usage_wire_shape(response_dump, pipe_output=response.pipe_output)
    # The notes on the parts the run could not build, in the reader's view, as every problem this server answers is.
    apply_run_notes_view(pipe_output_dump=response_dump["pipe_output"], view=problem_view_of(request), pipeline_run_id=response.pipeline_run_id)
    # Provenance of a `method_ref` run (address, tag, resolved commit SHA, tree digest, the manifest's
    # display name) — attached only when the run was selected by reference, so the classic response
    # stays byte-identical.
    if source.method_provenance is not None:
        response_dump["method_provenance"] = source.method_provenance.model_dump(mode="json")
    return JSONResponse(content=response_dump)


@router.post(
    "/start",
    response_model=PipelexApiStartResponse,
    status_code=202,
    # On top of the composite router's shared 401/413/422/500. `/start` is fire-and-forget, so
    # its extra failures are all about the backend's ability to honor that and about the
    # client-supplied run id it (alone) accepts:
    #   403 — a `read_scope` that does not lie under the caller's own id, on a `jwt` deployment.
    #   404 — a `method_ref` whose repository holds no matching package.
    #   409 — the submitted `pipeline_run_id` is still registered for an in-flight run.
    #   429 — the caller already has `MAX_METHOD_FETCHES_PER_CALLER` `method_ref` fetches running or waiting.
    #   500 — beside the shared one's codes, a damaged blob a `files` map names by hash.
    #   501 — the resolved orchestrator is blocking-only (the in-process `direct` base), or the
    #         deployment's async execution is not enabled: refuse honestly rather than block-and-ack,
    #         use `/execute`; or the custom-code sandbox gate on a bundle or a fetched package.
    #   503 — the `method_ref` fetch did not end within `METHOD_FETCH_DEADLINE_SECONDS`.
    responses={
        403: PROBLEM_403_READ_SCOPE,
        404: PROBLEM_404_METHOD_PACKAGE,
        409: PROBLEM_409_DUPLICATE_RUN,
        429: PROBLEM_429_METHOD_FETCHES,
        500: PROBLEM_500_HELD_BLOBS,
        501: PROBLEM_501_START,
        503: PROBLEM_503_METHOD_FETCH,
    },
    # Documented body = the protocol's StartRequest plus THIS server's own
    # extensions (callback_urls) — the protocol model no longer advertises
    # implementation extensions, so the server documents what it implements.
    # Raw-Request parsing prevents FastAPI from inferring it — see the
    # /execute note.
    openapi_extra={
        "x-mthds-protocol": True,
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": PipelexApiStartRequest.model_json_schema()}},
        },
    },
)
async def start(
    request: Request,
    parsed: Annotated[_ParsedStartRequest, Depends(_parse_start_request)],
) -> PipelexApiStartResponse:
    """Start a method run and return its pipeline_run_id with a 202 ack (MTHDS Protocol `POST /start`).

    Answers `202 Accepted` with a `StartAck`. A client-supplied `pipeline_run_id` is
    honored (the protocol lets an implementation decline it; this runner accepts it, and
    `StartAck.pipeline_run_id` is always authoritative). Pipelex domain failures propagate untouched: the global
    `PipelexError` handler in `pipelex_api.exception_handlers` turns them into an
    RFC 7807 problem response.

    Fire-and-forget is a property of THIS endpoint (its delivery axis), honored only by an
    async-capable backend. A deployment configures the backend (`orchestration_mode`) once; `/start`
    sets `FIRE_AND_FORGET` delivery and checks the resolved orchestrator can honor it. A Temporal
    deployment (`orchestration_mode = "temporal"`) enqueues the run and returns immediately with a
    `workflow_id`. On the orchestrator-agnostic base (`orchestration_mode = "direct"`, the default)
    the in-process orchestrator is blocking-only, so `/start` is HONEST: it refuses with a `501`
    (`runtime.unsupported`) — use `/execute` — rather than silently blocking and acking.
    The run's delivery (its results stored, the deployment's completion target, the caller's `callback_urls`) runs on the
    async path when the run ends.
    """
    run_request, extras, body = parsed
    # The worker shapes the inputs once it has loaded the method, so they travel as the caller sent them: a value that is
    # not a JSON object cannot be a run's inputs, and is the caller's mistake, refused before anything else.
    # The field is declared as `PipelineInputs` and never validated (`SkipValidation`), so it holds whatever JSON was sent.
    raw_inputs = cast("object", run_request.inputs)
    if raw_inputs is not None and not isinstance(raw_inputs, dict):
        msg = f"inputs must be a JSON object mapping each input's name to its value, not a JSON {_json_kind(raw_inputs)}."
        raise PipelexRequestError(msg, field="inputs")
    # Webhooks this runner cannot sign, the caller's or the completion target's, are refused before the method is
    # fetched or written.
    ensure_caller_webhooks_signable(
        caller_urls=start_caller_webhook_urls(callback_urls=extras.callback_urls, pipeline_run_id=extras.pipeline_run_id),
    )
    ensure_completion_target_configured()
    scopes = _resolve_run_scopes(request, extras=extras)
    blob_scope = resolve_blob_scope(request, read_scope=scopes.read_scope)
    # A binding names a file by hash: one the caller's own blobs do not hold is refused before the method is fetched.
    await require_bound_templates_held(blob_scope=blob_scope, template_bindings=extras.template_bindings)
    # The run source is written out only until the dispatch: the runner loads nothing, it hands the orchestrator an order
    # naming the run and the method's place in this process, and the orchestrator hands the method to its worker before
    # its `start` returns (`OrchestratorProtocol`), so the temporary directory a tree was written into is removed once
    # it has. No entry pipe is selected here, which would parse every bundle: the worker selects it as it loads the method.
    async with _run_source(
        run_request=run_request, body=body, blob_scope=blob_scope, caller_identity=get_request_caller_identity(request), selects_entry=False
    ) as source:
        if source.library_dirs is None and not source.mthds_contents:
            # A pipe code sent alone names a pipe registered in this process's library, which `/execute` runs; a started
            # run is loaded by its worker, which holds only the method the request hands it, so it needs that method. An
            # empty `mthds_contents` carries no method either.
            if source.mthds_contents is not None:
                msg = "mthds_contents holds no bundle: /start runs the method the request carries, so send at least one."
                raise PipelexRequestError(msg, field="mthds_contents")
            msg = (
                "/start runs the method the request carries: send it in files, bundle_b64, method_ref or mthds_contents. "
                "A pipe_code sent alone names a pipe registered on this server, which only /execute runs."
            )
            raise PipelexRequestError(msg, field="pipe_code")
        runner = ApiRunner(
            user_id=get_request_user_id(request),
            storage_scope=scopes.storage_scope,
            read_scope=scopes.read_scope,
            extras=extras.analytics_groups,
            method_id=extras.method_key,
            method_address=source.method_provenance.address if source.method_provenance is not None else None,
            capture_pipe_codes=extras.capture_pipe_codes,
            max_declared_item_count=extras.max_declared_item_count,
            max_loop_turns=extras.max_loop_turns,
            template_bindings=extras.template_bindings,
            library_dirs=source.library_dirs,
            library_dirs_are_callers=source.library_dirs_are_callers,
            methods_dirs=source.methods_dirs,
            submitted_files=source.submitted_files,
        )
        start_result = await runner.start(
            pipe_code=source.pipe_code,
            mthds_contents=source.mthds_contents,
            inputs=run_request.inputs,
            output_name=run_request.output_name,
            output_multiplicity=run_request.output_multiplicity,
            dynamic_output_concept_ref=run_request.dynamic_output_concept_ref,
            pipeline_run_id=extras.pipeline_run_id,
            callback_urls=extras.callback_urls,
            request_id=request_id_of(request),
            requested_orchestration_mode=extras.orchestration_mode,
            validated_runtime_version=extras.validated_runtime_version,
        )
    # The ack plus this server's provenance extension: `(address, tag, commit_sha, tree_digest,
    # display_name)` for a `method_ref` run, null otherwise — the caller (and, on hosted, the
    # platform's Run row) learns exactly what was fetched, at which commit, and what the package
    # calls itself.
    return PipelexApiStartResponse(
        **dict(start_result),
        method_provenance=source.method_provenance,
    )
