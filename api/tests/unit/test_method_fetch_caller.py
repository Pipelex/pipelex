"""Every route that fetches a `method_ref` package says whom it fetches it for: the request's user and the labels its body names.

The fetch runs before the run or the validation it is for exists, so nothing else states the caller yet: a route that
left it out would have the work policy asked about nobody's work, and nothing in the answer would show it.
"""

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from mthds.protocol.problem.registry import CoreCode, MethodDependencyMissingKind, MethodDependencyMissingReason
from pipelex.libraries.exceptions import MethodRequirementsNotMetError
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.methods.exceptions import MethodFetchError
from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.method_source import FetchedMethod
from pipelex_api.routes import router as api_router
from pipelex_api.security import RequestUser
from tests.unit._constants import STUB_METHOD_ADDRESS

_CALLER = CallerIdentity(user_id="user_42", extras={"organization": "org_acme"})
_METHOD_REF = f"{STUB_METHOD_ADDRESS}@v0.1.0"
_FETCHING_ROUTES: list[tuple[str, dict[str, str]]] = [
    ("/v1/execute", {}),
    ("/v1/start", {}),
    ("/v1/validate", {}),
    ("/v1/resolve", {}),
    ("/v1/codegen", {"kind": "types", "target": "ts-zod"}),
    ("/v1/pipe-io", {}),
]


def _build_client() -> TestClient:
    app = FastAPI()

    async def authenticate(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request.state.user = RequestUser(user_id=_CALLER.user_id)
        return await call_next(request)

    app.middleware("http")(authenticate)
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


class TestMethodFetchCaller:
    @pytest.mark.parametrize(("path", "body"), _FETCHING_ROUTES)
    def test_the_package_is_fetched_for_the_request_s_caller(self, mocker: MockerFixture, path: str, body: dict[str, str]) -> None:
        fetched_for: list[CallerIdentity] = []

        def fetch(method_ref: str, *, caller_identity: CallerIdentity) -> FetchedMethod:
            fetched_for.append(caller_identity)
            msg = "The clone failed."
            raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=method_ref)

        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=fetch)

        response = _build_client().post(path, json={**body, "method_ref": _METHOD_REF, "analytics_groups": dict(_CALLER.extras)})

        assert response.status_code == 502, response.text
        assert fetched_for == [_CALLER]

    @pytest.mark.parametrize("path", ["/v1/execute", "/v1/validate", "/v1/pipe-io"])
    def test_a_refused_fetch_is_answered_422_with_the_advice(self, mocker: MockerFixture, path: str) -> None:
        """One route per place a refusal is handled: the run's fetch, the validation's fetch, and the pipe I/O route's own handling."""
        refusal = WorkRefusedError(
            "The repository is large. Use a smaller one.",
            place="method_repository_clone",
            reason="The repository is large.",
            advice="Use a smaller one.",
        )
        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=refusal)

        response = _build_client().post(path, json={"method_ref": _METHOD_REF})

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "pipelex.deployment.work_refused"
        assert response.json()["params"]["advice"] == "Use a smaller one."

    @pytest.mark.usefixtures("sandbox_hosted_mode")
    def test_the_requirements_are_judged_for_the_request_s_caller(self, mocker: MockerFixture, install_method_package: Callable[..., Path]) -> None:
        judged_for: list[CallerIdentity | None] = []

        def refuse_after_noting_the_caller(*, library_dirs: Sequence[Path], tree_listing: MethodTreeListing) -> None:  # noqa: ARG001
            judged_for.append(get_current_caller_identity())
            msg = "The method needs Python packages."
            raise MethodRequirementsNotMetError(msg, items=[]).with_params(
                kind=MethodDependencyMissingKind.REQUIREMENT, name="pandas", reason=MethodDependencyMissingReason.NOT_FOUND
            )

        mocker.patch("pipelex_api.routes.pipelex.pipeline.ensure_served_method_requirements_met", side_effect=refuse_after_noting_the_caller)
        install_method_package(files={"main.mthds": 'domain = "smoke"\n'})

        _build_client().post("/v1/validate", json={"method_ref": _METHOD_REF, "analytics_groups": dict(_CALLER.extras)})

        assert judged_for == [_CALLER]
