import asyncio
import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pipelex.tools.misc.async_utils import WorkerThreads
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.exceptions import RunnerRequestError
from pipelex_api.limits import MAX_FORMAT_INDENT_CHARS, MAX_MTHDS_FILE_BYTES, MAX_MTHDS_TOOL_BODY_BYTES
from pipelex_api.openapi_schema import PipelexFastAPI
from pipelex_api.problem_document import PROBLEM_JSON_MEDIA_TYPE
from pipelex_api.routes import router as api_router
from pipelex_api.routes.pipelex import tools
from tests.unit._constants import VALID_MTHDS
from tests.unit._problems import assert_problem

SCHEMA_INVALID_MTHDS = """\
domain = "broken"
main_pipe = "echo"

[pipe.echo]
type = "Nope"
description = "Bad"
"""


# How long a blocked tool call waits for the test to release it, so a call admitted by mistake fails the test, not hangs it.
_RELEASE_TIMEOUT_SECONDS = 5


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


def _build_app() -> FastAPI:
    # `PipelexFastAPI`, not a bare `FastAPI`: the problem+json media type on error responses is
    # asserted by the app class's `openapi()` override (see `pipelex_api.openapi_schema`), so a schema
    # built off a stock app would not be the one this server publishes.
    app = PipelexFastAPI()
    app.include_router(api_router, prefix="/v1")
    return app


class _SmallToolRoute(tools.MthdsToolRoute):
    max_body_bytes = 64


def _build_small_body_client() -> TestClient:
    router = APIRouter(route_class=_SmallToolRoute)
    router.add_api_route("/lint", tools.lint_mthds, methods=["POST"], response_model=tools.LintResponse)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


def _chunks(body: bytes) -> Iterator[bytes]:
    for start in range(0, len(body), 16):
        yield body[start : start + 16]


class TestToolsRoutes:
    def test_valid_content_returns_no_diagnostics(self):
        response = _build_client().post("/v1/lint", json={"content": VALID_MTHDS})

        assert response.status_code == 200, response.text
        assert response.json() == {"diagnostics": []}

    def test_syntax_error_returns_200_with_diagnostic(self):
        response = _build_client().post("/v1/lint", json={"content": "key = "})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["diagnostics"]
        assert body["diagnostics"][0]["kind"] == "syntax"
        assert body["diagnostics"][0]["range"]["start_line"] == 1

    def test_schema_error_returns_200_with_diagnostic(self):
        response = _build_client().post("/v1/lint", json={"content": SCHEMA_INVALID_MTHDS, "source": "broken.mthds"})

        assert response.status_code == 200, response.text
        diagnostics = response.json()["diagnostics"]
        assert diagnostics
        assert any(diagnostic["kind"] == "schema" for diagnostic in diagnostics)

    def test_oversized_content_returns_rfc7807_422(self):
        response = _build_client().post("/v1/lint", json={"content": "a" * (MAX_MTHDS_FILE_BYTES + 1)})

        assert_problem(response, status=422, code="request.invalid", field="content")

    def test_unformatted_valid_content_returns_changed_output(self):
        response = _build_client().post("/v1/format", json={"content": "a=1"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body == {"formatted": "a = 1\n", "changed": True, "diagnostics": []}

    def test_already_formatted_content_returns_unchanged_output(self):
        response = _build_client().post("/v1/format", json={"content": "a = 1\n"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["formatted"] == "a = 1\n"
        assert body["changed"] is False
        assert body["diagnostics"] == []

    def test_syntax_error_returns_200_with_unchanged_content_and_diagnostic(self):
        response = _build_client().post("/v1/format", json={"content": "key = "})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["formatted"] == "key = "
        assert body["changed"] is False
        assert body["diagnostics"]
        assert body["diagnostics"][0]["kind"] == "syntax"

    def test_malformed_options_return_rfc7807_422(self):
        response = _build_client().post("/v1/format", json={"content": "a = 1\n", "options": {"column_width": "wide"}})

        assert_problem(response, status=422, code="request.invalid", field="options")

    def test_tools_routes_are_not_mthds_protocol_tagged(self):
        schema = _build_app().openapi()

        assert "x-mthds-protocol" not in schema["paths"]["/v1/lint"]["post"]
        assert "x-mthds-protocol" not in schema["paths"]["/v1/format"]["post"]

    def test_tools_routes_advertise_problem_json_422(self):
        schema = _build_app().openapi()

        for path in ("/v1/lint", "/v1/format"):
            error_content = schema["paths"][path]["post"]["responses"]["422"]["content"]
            assert set(error_content) == {PROBLEM_JSON_MEDIA_TYPE}

    @pytest.mark.parametrize("indent", ["", "\t", "    ", " " * MAX_FORMAT_INDENT_CHARS])
    def test_a_short_whitespace_indent_is_taken(self, indent: str):
        response = _build_client().post("/v1/format", json={"content": "[t]\na=1", "options": {"indent_string": indent, "indent_entries": True}})

        assert response.status_code == 200, response.text
        assert response.json()["formatted"] == f"[t]\n{indent}a = 1\n"

    @pytest.mark.parametrize("indent", [" " * (MAX_FORMAT_INDENT_CHARS + 1), "--", 4, None])
    def test_an_indent_other_than_a_short_whitespace_run_is_refused(self, indent: Any):
        response = _build_client().post("/v1/format", json={"content": "a = 1\n", "options": {"indent_string": indent}})

        assert_problem(response, status=422, code="request.invalid", field="options")

    def test_a_formatted_file_past_the_limit_is_refused(self, mocker: MockerFixture):
        mocker.patch.object(tools, "MAX_FORMATTED_MTHDS_BYTES", 4)

        response = _build_client().post("/v1/format", json={"content": "a=1"})

        body = assert_problem(response, status=413, code="request.too_large")
        assert body["params"]["limit"] == 4
        assert body["params"]["size"] == 5

    def test_content_answered_unchanged_past_the_limit_is_refused(self, mocker: MockerFixture):
        mocker.patch.object(tools, "MAX_FORMATTED_MTHDS_BYTES", 4)
        content = "a = [1,\n" * 3

        response = _build_client().post("/v1/format", json={"content": content})

        body = assert_problem(response, status=413, code="request.too_large")
        assert body["params"]["limit"] == 4
        assert body["params"]["size"] == len(content)

    def test_the_formatter_is_given_the_limit_as_its_budget(self, mocker: MockerFixture):
        format_spy = mocker.spy(tools.pipelex_tools, "format_mthds")

        response = _build_client().post("/v1/format", json={"content": "a=1"})

        assert response.status_code == 200, response.text
        assert format_spy.call_args.kwargs["max_output_bytes"] == tools.MAX_FORMATTED_MTHDS_BYTES

    @pytest.mark.parametrize(("route", "payload"), [("/v1/lint", {"content": VALID_MTHDS}), ("/v1/format", {"content": "a=1"})])
    def test_a_tool_call_with_no_thread_and_no_room_to_wait_is_refused(self, mocker: MockerFixture, route: str, payload: dict[str, str]):
        full = tools.MthdsToolCalls(threads=WorkerThreads(name="test-full-tools", max_workers=1), max_waiting=0)
        mocker.patch.object(full, "_in_flight", 1)
        mocker.patch.object(tools, "MTHDS_TOOL_CALLS", full)

        response = _build_client().post(route, json=payload)

        assert_problem(response, status=503, code="runtime.unavailable")

    def test_tools_routes_advertise_the_busy_503(self):
        schema = _build_app().openapi()

        for path in ("/v1/lint", "/v1/format"):
            assert set(schema["paths"][path]["post"]["responses"]["503"]["content"]) == {PROBLEM_JSON_MEDIA_TYPE}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_tool_calls_past_the_waiting_bound_are_refused_until_one_ends(self):
        release = threading.Event()

        def wait_for_release() -> bool:
            return release.wait(_RELEASE_TIMEOUT_SECONDS)

        calls = tools.MthdsToolCalls(threads=WorkerThreads(name="test-waiting-tools", max_workers=1), max_waiting=1)
        running = asyncio.create_task(calls.run(wait_for_release))
        waiting = asyncio.create_task(calls.run(wait_for_release))
        await asyncio.sleep(0)
        try:
            with pytest.raises(RunnerRequestError):
                await calls.run(wait_for_release)
        finally:
            release.set()

        assert await running is True
        assert await waiting is True
        assert await calls.run(wait_for_release) is True

    @pytest.mark.parametrize(("route", "payload"), [("/v1/lint", {"content": VALID_MTHDS}), ("/v1/format", {"content": "a=1"})])
    def test_tools_run_in_their_worker_threads(self, mocker: MockerFixture, route: str, payload: dict[str, str]):
        run_spy = mocker.spy(tools.MTHDS_TOOL_THREADS, "run")

        response = _build_client().post(route, json=payload)

        assert response.status_code == 200, response.text
        assert run_spy.call_count == 1

    def test_the_body_bound_fits_a_file_at_the_limit_written_with_every_byte_escaped(self):
        body = json.dumps({"content": "\x00" * MAX_MTHDS_FILE_BYTES, "source": "method.mthds"}).encode()

        tool_routes = [route for route in api_router.routes if isinstance(route, APIRoute) and route.path in {"/lint", "/format"}]
        assert {route.path for route in tool_routes} == {"/lint", "/format"}
        assert all(getattr(route, "max_body_bytes", None) == MAX_MTHDS_TOOL_BODY_BYTES for route in tool_routes)
        assert len(body) <= MAX_MTHDS_TOOL_BODY_BYTES

    @pytest.mark.parametrize("is_chunked", [False, True])
    def test_a_body_past_the_route_bound_is_refused(self, is_chunked: bool):
        body = json.dumps({"content": "a = 1\n" * 20}).encode()

        response = _build_small_body_client().post(
            "/v1/lint", content=_chunks(body) if is_chunked else body, headers={"content-type": "application/json"}
        )

        problem = assert_problem(response, status=413, code="request.too_large")
        assert problem["params"]["limit"] == 64

    def test_a_body_within_the_route_bound_is_read(self):
        response = _build_small_body_client().post("/v1/lint", json={"content": "a = 1\n"})

        assert response.status_code == 200, response.text
