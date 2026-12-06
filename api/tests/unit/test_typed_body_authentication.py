"""A route with a typed body authenticates its request from the headers before it reads the body.

`JsonBodyRoute` reads, checks and parses a typed body before FastAPI solves the route's dependencies, the authentication
dependency among them. It therefore runs that authentication first, from the headers alone, so a request whose credential
is missing or refused is answered with the same refusal, its body never scanned, parsed or bound. These tests pin that
under each authentication mode, that an authenticated request is answered as before, and that a dependency the app
overrides is left to FastAPI.
"""

from typing import Any

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture

from pipelex_api import json_body
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router
from pipelex_api.security import TRUST_FORWARDED_IDENTITY_HEADERS_ENV, no_auth, verify_api_key, verify_jwt
from tests.unit._constants import VALID_MTHDS
from tests.unit._problems import assert_problem

API_KEY = "typed-body-test-key"
JWT_SECRET = "typed-body-test-secret-long-enough-for-hs256"
USER_ID = "22222222-2222-4222-2222-222222222222"

# The steps of `pipelex_api.json_body` that read the body, which a refused request must never reach.
_BODY_STEPS = ("ensure_json_nesting_within_limit", "parse_typed_json_body", "bind_run_extras")

# Typed-body routes of the composite router, each with a body it accepts.
_TYPED_ROUTES = (
    ("/v1/lint", {"content": VALID_MTHDS}),
    ("/v1/format", {"content": "a = 1\n"}),
)


def _client(*, auth_dependency: Any) -> TestClient:
    app = FastAPI()
    app.include_router(api_router, prefix="/v1", dependencies=[Depends(auth_dependency)])
    register_exception_handlers(app)
    return TestClient(app)


def _spy_body_steps(mocker: MockerFixture) -> list[Any]:
    return [mocker.spy(json_body, step) for step in _BODY_STEPS]


class TestTypedBodyAuthentication:
    @pytest.mark.parametrize(("route", "body"), _TYPED_ROUTES)
    @pytest.mark.parametrize("authorization", [None, "Bearer not-the-key"])
    def test_api_key_refusal_reads_no_body(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, Any], authorization: str | None
    ) -> None:
        monkeypatch.setenv("API_KEY", API_KEY)
        spies = _spy_body_steps(mocker)
        headers = {"Authorization": authorization} if authorization else {}

        response = _client(auth_dependency=verify_api_key).post(route, json=body, headers=headers)

        expected_code = "auth.missing_credential" if authorization is None else "auth.invalid_credential"
        assert_problem(response, status=401, code=expected_code)
        assert response.headers["WWW-Authenticate"] == "Bearer"
        for spy in spies:
            spy.assert_not_called()

    @pytest.mark.parametrize(("route", "body"), _TYPED_ROUTES)
    def test_jwt_refusal_reads_no_body(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, Any]) -> None:
        monkeypatch.setenv("JWT_SECRET_KEY", JWT_SECRET)
        spies = _spy_body_steps(mocker)
        wrong_token = jwt.encode({"user_id": USER_ID}, "another-secret-long-enough-for-hs256-too", algorithm="HS256")

        response = _client(auth_dependency=verify_jwt).post(route, json=body, headers={"Authorization": f"Bearer {wrong_token}"})

        assert_problem(response, status=401, code="auth.invalid_credential")
        for spy in spies:
            spy.assert_not_called()

    def test_missing_forwarded_identity_reads_no_body(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(TRUST_FORWARDED_IDENTITY_HEADERS_ENV, "true")
        spies = _spy_body_steps(mocker)

        response = _client(auth_dependency=no_auth).post("/v1/lint", json={"content": VALID_MTHDS})

        assert_problem(response, status=401, code="auth.missing_credential")
        for spy in spies:
            spy.assert_not_called()

    def test_a_refused_request_with_a_malformed_body_is_answered_as_unauthenticated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("API_KEY", API_KEY)

        response = _client(auth_dependency=verify_api_key).post(
            "/v1/lint", content=b"[" * 1000 + b"]" * 1000, headers={"content-type": "application/json"}
        )

        assert_problem(response, status=401, code="auth.missing_credential")

    @pytest.mark.parametrize(("route", "body"), _TYPED_ROUTES)
    def test_an_authenticated_request_is_answered_as_before(self, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, Any]) -> None:
        monkeypatch.setenv("API_KEY", API_KEY)

        response = _client(auth_dependency=verify_api_key).post(route, json=body, headers={"Authorization": f"Bearer {API_KEY}"})

        assert response.status_code == 200, response.text

    def test_an_authenticated_request_with_a_malformed_body_is_still_the_caller_s_malformed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("JWT_SECRET_KEY", JWT_SECRET)
        token = jwt.encode({"user_id": USER_ID}, JWT_SECRET, algorithm="HS256")

        response = _client(auth_dependency=verify_jwt).post(
            "/v1/lint", content=b"{not json", headers={"content-type": "application/json", "Authorization": f"Bearer {token}"}
        )

        assert_problem(response, status=422, code="request.malformed")

    def test_an_overridden_authentication_is_left_to_fastapi(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("API_KEY", API_KEY)
        app = FastAPI()
        app.include_router(api_router, prefix="/v1", dependencies=[Depends(verify_api_key)])
        register_exception_handlers(app)

        async def _let_through() -> None:
            return None

        app.dependency_overrides[verify_api_key] = _let_through

        response = TestClient(app).post("/v1/lint", json={"content": VALID_MTHDS})

        assert response.status_code == 200, response.text
