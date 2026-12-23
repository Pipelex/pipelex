"""FastAPI app init, middleware, and router registration.

App construction lives here; the failure → HTTP response mapping lives in
`pipelex_api.exception_handlers` (registered against this app below). Routes
therefore no longer need to catch and shape errors themselves — anything
they raise lands in the right handler by exception class.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mthds.protocol.protocol import PROTOCOL_VERSION
from pipelex.interpreter_plugins.builtins import BUILTIN_PLUGINS, CORE_UNCONDITIONAL_PLUGIN_NAMES, ENTRY_POINT_GROUPS
from pipelex.methods.fetch_git import method_fetch_tokens
from pipelex.pipelex import Pipelex
from pipelex.plugins.discovery import build_registrar
from pipelex.plugins.registrar import HttpErrorMapperFn
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.configuration.configs import PipelexConfig
from pipelex.system.environment import get_optional_env
from pipelex.system.runtime import IntegrationMode
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from pipelex_api.api_config import get_api_config, resolve_boot_orchestrator
from pipelex_api.blob_store import ensure_storage_keeps_keys
from pipelex_api.exception_handlers import AnsweredErrorBarrier, register_exception_handlers
from pipelex_api.middleware import RequestIdMiddleware, request_body_size_middleware
from pipelex_api.openapi_schema import PipelexFastAPI
from pipelex_api.routes import router as api_router
from pipelex_api.routes.blob_upload import router as blob_upload_router
from pipelex_api.routes.health import router as health_router
from pipelex_api.routes.storage import mount_storage_routes
from pipelex_api.routes.version import router as version_router
from pipelex_api.run_webhooks import ensure_completion_target_configured
from pipelex_api.runner_method_file_store import install_runner_method_file_store
from pipelex_api.security import get_auth_dependency


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    # Resolve the deployment's orchestration mode BEFORE booting, so the process can boot
    # under the matching orchestrator. `orchestration_mode` selects the dispatch arm; a
    # non-`direct` (async/boot) orchestrator — e.g. "temporal" — must additionally claim the
    # process-global execution hub slots at boot, which the shared WorkflowExecutor requires
    # (`is_*_boot_active()`): without it, a `temporal`-mode runner resolves the Temporal
    # dispatch arm but the underlying pipe-run stack is still in-process, and dispatch fails
    # with AsyncExecutionNotEnabledError. The base `direct` mode names no orchestrator and
    # boots in-process (boot_orchestrator=None). `resolve_boot_orchestrator` derives boot from
    # the deployment config and refuses a config whose single boot can't service its own
    # per-request override policy (a `direct` default with override on) — so boot and dispatch
    # can never be set inconsistently.
    #
    # Loading `api.toml` here also fails the app fast on a malformed config / baked override
    # (the same posture as AUTH_MODE), now even before the singleton exists. The loader
    # only needs `runtime_manager.environment` (from PIPELEX_ENV), which resolves without a
    # live singleton. get_api_config() is @cache'd, so the warm here is reused everywhere.
    boot_orchestrator = resolve_boot_orchestrator(get_api_config())
    # A malformed completion target, or one without its signing secret, stops the boot too, rather than failing every
    # `/start` once the server is up. The caller-webhook secret is not checked here: a runner without one serves every
    # request but those with callback_urls.
    ensure_completion_target_configured()
    # The tokens a method fetch sends for the GitHub owners the operator names: a malformed setting stops the boot rather
    # than failing every fetch once the server is up.
    method_fetch_tokens()
    Pipelex.make(integration_mode=IntegrationMode.FASTAPI, boot_orchestrator=boot_orchestrator)
    try:
        # A storage this server cannot find its files in stops the boot too, once the runtime has built its provider.
        ensure_storage_keeps_keys()
        # A scoped run reads a blob its libraries do not hold, such as a template its host binds to a role, from its scope's blobs.
        install_runner_method_file_store()
        yield
    finally:
        Pipelex.teardown_if_needed()


def _resolve_cors_origins() -> tuple[list[str], bool]:
    """Read CORS_ALLOW_ORIGINS env var. Returns (origins, allow_credentials).

    Default: wildcard origins, credentials disabled — the only valid combination
    when origins is `*` (browsers reject credentials with wildcard). To enable
    credentials, set CORS_ALLOW_ORIGINS to a comma-separated allowlist.
    """
    raw = get_optional_env("CORS_ALLOW_ORIGINS")
    if not raw or raw.strip() == "*":
        return ["*"], False
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    if not origins:
        return ["*"], False
    return origins, True


def _resolve_http_error_mappers() -> dict[type[Exception], HttpErrorMapperFn]:
    """Resolve the orchestrator plugins' HTTP-error mappers for this deployment.

    Runs the pure, repeatable `build_registrar` against the loaded config (the same
    standalone pattern `pipelex plugins list` uses) and reads back the
    `{exc_type: to_pipelex_error}` map each installed orchestrator plugin contributed
    via `PluginRegistrar.add_http_error_mapper`. The base installs no orchestrator
    plugin, so this is an empty map and no transport-error handler is registered; a
    flavor (e.g. the Temporal one) contributes its plugin's mapper here, and only at
    this point — at app construction, where the plugin (and therefore its SDK) is by
    definition installed — is the plugin's exc-type provider thunk run. Resolved once
    at module import so a duplicate/broken plugin fails the app fast, mirroring the
    `AUTH_MODE` fail-fast below.

    Safe at import because the map is a pure function of *installed* plugins (entry
    points + `config.runtime.plugins.disabled`) — never of the `boot_orchestrator` that
    `Pipelex.make` selects at boot — so an import-time resolution yields the identical
    map a post-boot one would. `boot_orchestrator=None` is passed for exactly that
    reason: it gates only a plugin's hub-slot claims, which this throwaway registrar
    never applies, while the HTTP-error mapper a plugin contributes is unconditional.
    Naming the deployment's real orchestrator here would change nothing in the map and
    would drag `api.toml` loading onto the import path.

    `load_config_validated` rather than a load followed by a `model_validate`, because
    that is the tolerant entry point the boot itself uses: a configuration a pipelex
    schema change left behind is replayed through its migration ledger in memory and
    re-validated, so a stale-but-explainable config warns instead of stopping the boot.
    Validating the raw dict here would refuse, at import, a config the very next step
    (`Pipelex.make` in `lifespan`) accepts — the app would never start over a file
    pipelex offers to migrate.
    """
    config = config_manager.load_config_validated(config_cls=PipelexConfig)
    return build_registrar(
        config=config,
        boot_orchestrator=None,
        builtin_plugins=BUILTIN_PLUGINS,
        core_unconditional_plugin_names=CORE_UNCONDITIONAL_PLUGIN_NAMES,
        entry_point_groups=ENTRY_POINT_GROUPS,
    ).get_http_error_mappers()


HTTP_ERROR_MAPPERS = _resolve_http_error_mappers()


def _own_version() -> str:
    """This server package's version — best-effort for app metadata."""
    try:
        return package_version("pipelex-api")
    except PackageNotFoundError:
        return "0.0.0"


fastapi_app = PipelexFastAPI(
    redirect_slashes=False,
    lifespan=lifespan,
    title="Pipelex API",
    version=_own_version(),
    summary=f"The source-available Pipelex runner — implements MTHDS Protocol v{PROTOCOL_VERSION}.",
    description=(
        f"This server implements the [MTHDS Protocol](https://mthds.ai) v{PROTOCOL_VERSION} "
        "(`POST /execute`, `POST /start`, `POST /validate`, `GET /models`, `GET /version` — "
        "marked `x-mthds-protocol: true`) plus the Pipelex API extensions: resolve and codegen "
        "(`/resolve`, `/codegen`), the pipe I/O route (`/pipe-io`), the model reference check (`/models/check`), "
        "editor tooling (`/lint`, `/format`), and the storage transport that reads back what a run stores "
        "(`/resolve-storage-url/bulk` and the signed download links of `/storage/{key}` it resolves to, not served "
        "when the server trusts forwarded identity). "
        "Contract layering: MTHDS Protocol ⊂ Pipelex API (this server) ⊂ Pipelex hosted API. "
        "All endpoints are served under the `/v1` base path; "
        "every error is an RFC 7807 `application/problem+json` problem document, documented per "
        "operation as a `ProblemDocument`."
    ),
    license_info={"name": "Elastic License 2.0", "identifier": "Elastic-2.0"},
)

# Order matters: Starlette's `add_middleware` PREPENDS (see
# `user_middleware.insert(0, ...)` in `starlette.applications`), so the LAST
# `add_middleware` call becomes the OUTERMOST wrapper. Body-size is registered
# first so CORS ends up wrapping it: a 413 short-circuit from the body-size
# middleware still passes back through CORSMiddleware on the way out, so a
# cross-origin browser POST sees the RFC 7807 413 with the
# `Access-Control-Allow-Origin` header it needs — not a generic CORS error
# that swallows the response.
fastapi_app.add_middleware(BaseHTTPMiddleware, dispatch=request_body_size_middleware)

cors_origins, cors_allow_credentials = _resolve_cors_origins()
fastapi_app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=cors_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["*"],
)

fastapi_app.include_router(health_router)

# `GET /v1/version` is the protocol handshake — ALWAYS public, mounted without
# the auth dependency exactly like `/health` (clients call it for feature
# detection before they have credentials).
fastapi_app.include_router(version_router, prefix="/v1")

# `PUT /v1/blobs/{sha256}` is authorized by the signed query of the upload target `POST /v1/blobs/missing` names
# (`pipelex_api.blob_upload`), so a sender uploads with exactly the headers that target names: it mounts without the
# auth dependency, and only a caller who passed it on `POST /v1/blobs/missing` holds a target.
fastapi_app.include_router(blob_upload_router, prefix="/v1")

# Register all other routes WITH authentication, the dependency selected by the AUTH_MODE env var. An
# unrecognized AUTH_MODE raises `InvalidAuthModeError` here and the app fails to boot, the same fail-fast
# posture as a broken plugin above: a mistyped mode must never serve these routes unauthenticated.
# The API mounts at `/v1` — the SDKs compose `{MTHDS_BASE_URL}/v1/{endpoint}` (master D10); no `/api/v1`
# mount and no alias remain.
auth_dependency = get_auth_dependency()
fastapi_app.include_router(api_router, prefix="/v1", dependencies=[Depends(auth_dependency)])

# `POST /v1/resolve-storage-url/bulk` behind the same authentication, and `GET /v1/storage/{key}` without it, since the
# signed query of the link the first hands out authorizes the second (`pipelex_api.routes.storage`). Neither is mounted
# when the runner trusts forwarded identity: its host's platform serves the route, for the organization the runner
# cannot see.
mount_storage_routes(app=fastapi_app, auth_dependency=auth_dependency)


class ServiceIdentity(BaseModel):
    """Body of `GET /` — the service identity banner."""

    message: str = Field(..., description="Name of the service answering on this origin.")


@fastapi_app.get("/", summary="Service identity banner", tags=["health"])
async def root() -> ServiceIdentity:
    """Identify the service answering on this origin. No auth required.

    A human-facing banner for someone who lands on the bare origin — not a
    liveness probe (that is `GET /health`) and not the protocol handshake
    (`GET /v1/version`). It reads nothing and can only succeed.
    """
    return ServiceIdentity(message="Pipelex API")


register_exception_handlers(fastapi_app, http_error_mappers=HTTP_ERROR_MAPPERS)


# RequestIdMiddleware wraps the *entire* FastAPI app — including Starlette's
# ServerErrorMiddleware, which `add_middleware` could only ever nest inside.
# This is what makes it genuinely outermost: the request-id contextvars are
# bound, and `X-Request-ID` is echoed, on every response — the catch-all 500
# included. Between the two, AnsweredErrorBarrier stops the exception
# ServerErrorMiddleware raises again after the catch-all answered it, which the
# server would otherwise log with its traceback, the exception's text included.
# `app` is the ASGI entrypoint (uvicorn loads `pipelex_api.main:app`).
app = RequestIdMiddleware(AnsweredErrorBarrier(fastapi_app))
