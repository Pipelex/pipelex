"""`[api]` deployment config — the default orchestration mode + the per-request override policy.

The orchestrator-agnostic base reads WHICH backend a top-level run dispatches to from a packaged
`api.toml` (`ApiConfig`), and gates per-request overrides behind a deployment policy. `orchestration_mode`
is an OPEN string token (core owns `"direct"`; each plugin owns its own); the delivery axis is
endpoint-set, never configured. These tests pin the packaged default (`direct`, override off) and the
resolver's policy: the default wins, a caller may only change the backend when the deployment opted in,
and a forbidden override is a 403 — asserted both at the resolver and end-to-end on `POST /start`.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pipelex_api.api_config import ApiConfig, get_api_config, resolve_boot_orchestrator, resolve_orchestration_mode
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.exceptions import ApiBootConfigError, OrchestrationOverrideForbiddenError
from pipelex_api.middleware import RequestIdMiddleware
from pipelex_api.routes.pipelex.pipeline import router as pipeline_router
from tests.unit._constants import VALID_MTHDS
from tests.unit._problems import assert_problem, problem_of


def _temporal_locked_config() -> ApiConfig:
    """A hosted-style config: the `temporal` backend, override OFF.

    `orchestration_mode` names only the backend; the delivery axis (blocking vs fire-and-forget) is
    endpoint-set, never configured, so there is no fire-and-forget token to reject here.
    """
    return ApiConfig(orchestration_mode="temporal", allow_request_orchestration_mode_override=False)


class TestApiConfigDefault:
    def test_packaged_default_is_direct_no_override(self):
        # The source-available base names no orchestrator: it ships `direct` and refuses overrides.
        config = get_api_config()
        assert config.orchestration_mode == "direct"
        assert config.allow_request_orchestration_mode_override is False


class TestResolveOrchestrationMode:
    def test_none_request_uses_deployment_default(self):
        assert resolve_orchestration_mode(None, config=_temporal_locked_config()) == "temporal"

    def test_request_equal_to_default_is_honored(self):
        # A no-op override (same as the default) is always accepted, override policy or not.
        config = _temporal_locked_config()
        assert resolve_orchestration_mode("temporal", config=config) == "temporal"

    def test_forbidden_override_is_refused(self):
        # A caller must not be able to force `direct` on a locked-down distributed runner.
        with pytest.raises(OrchestrationOverrideForbiddenError) as exc_info:
            resolve_orchestration_mode("direct", config=_temporal_locked_config())
        problem = problem_of(exc_info.value)
        assert problem["status"] == 422
        assert problem["code"] == "pipelex.deployment.orchestration_override_forbidden"
        assert problem["params"] == {"requested_mode": "direct"}

    def test_allowed_override_is_honored(self):
        config = ApiConfig(orchestration_mode="temporal", allow_request_orchestration_mode_override=True)
        assert resolve_orchestration_mode("direct", config=config) == "direct"


class TestResolveBootOrchestrator:
    """`resolve_boot_orchestrator` derives the single orchestrator the process boots under from the
    deployment config, and refuses a config whose single boot can't service its own override policy.
    """

    @pytest.mark.parametrize(
        ("mode", "is_override_allowed", "expected"),
        [
            # The base `direct` mode names no orchestrator: it boots in-process (None)
            pytest.param("direct", False, None, id="direct_boots_in_process"),
            pytest.param("temporal", False, "temporal", id="non_direct_boots_under_its_orchestrator"),
            # Coherent: the async hub is claimed at boot, so a per-request `direct` override still runs
            # in-process while `temporal` requests use the claimed hub
            pytest.param("temporal", True, "temporal", id="non_direct_with_override_boots_under_its_orchestrator"),
        ],
    )
    def test_the_boot_orchestrator_follows_the_default_mode(self, mode: str, is_override_allowed: bool, expected: str | None):
        config = ApiConfig(orchestration_mode=mode, allow_request_orchestration_mode_override=is_override_allowed)
        assert resolve_boot_orchestrator(config) == expected

    def test_direct_default_with_override_is_refused_at_boot(self):
        # Incoherent: a `direct` boot claims no async hub, so a request overriding to a non-direct mode
        # would fail at dispatch. Fail loud at boot instead of on the first overriding request.
        config = ApiConfig(orchestration_mode="direct", allow_request_orchestration_mode_override=True)
        with pytest.raises(ApiBootConfigError):
            resolve_boot_orchestrator(config)


class TestStartOverridePolicyEndToEnd:
    def _client(self) -> TestClient:
        app = FastAPI()
        app.include_router(pipeline_router, prefix="/v1")
        register_exception_handlers(app)
        return TestClient(RequestIdMiddleware(app))

    def test_forbidden_per_request_mode_on_start_is_422(self):
        # The base config is `direct` with override off, so a caller forcing a different backend on
        # `POST /start` is refused with a 422 BEFORE any library load / dispatch — the policy gate
        # is the first thing `ApiRunner.start` checks.
        response = self._client().post(
            "/v1/start",
            json={"pipe_code": "echo", "mthds_contents": [VALID_MTHDS], "orchestration_mode": "temporal"},
        )
        body = assert_problem(response, status=422, code="pipelex.deployment.orchestration_override_forbidden")
        assert body["params"] == {"requested_mode": "temporal"}
