"""The server holds a package it fetches on a miss to the rule it holds a request's Python to.

The calling method is sent as `files`, its bundle calling the invented probe package by address, which nothing ships and
no store holds, so the server fetches it on a miss, the fetch mocked to a local copy of the package. The process is the
API server's for each test (`IntegrationMode.FASTAPI`), and PipeFunc runs in-process, the shipped default. The installed
store is an empty temporary directory, and nothing reaches the network.
"""

import json
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mthds.package.manifest.parser import parse_methods_toml
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.methods.fetching import FetchedMethodPackage
from pipelex.methods.method_ref import parse_method_ref
from pipelex.runtime_hub import get_runtime_hub
from pipelex.system.runtime import IntegrationMode
from pytest_mock import MockerFixture

from pipelex_api.api_config import ApiConfig
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router
from tests.unit._constants import (
    UNRESOLVED_PACKAGE_MTHDS,
    VENDORED_PROBE_ADDRESS,
    VENDORED_PROBE_MANIFEST,
    VENDORED_PROBE_MARKER,
    VENDORED_PROBE_MTHDS,
)
from tests.unit._problems import assert_problem

_PIPELINE_NS = "pipelex_api.routes.pipelex.pipeline"

_HELPER_MODULE = "def weight() -> float:\n    return 1.0\n"


@pytest.fixture(name="as_the_api_server")
def as_the_api_server_fixture() -> Generator[None, None, None]:
    runtime_hub = get_runtime_hub()
    booted_as = runtime_hub.get_integration_mode()
    runtime_hub.set_integration_mode(integration_mode=IntegrationMode.FASTAPI)
    yield
    runtime_hub.set_integration_mode(integration_mode=booted_as)


def _client_fetching_the_probe(mocker: MockerFixture, *, tmp_path: Path, with_python: bool) -> TestClient:
    """The routes behind the production handlers, fetch-on-miss on, a fetch of the probe served from a local copy."""
    package_dir = tmp_path / "fetched-probe"
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(VENDORED_PROBE_MANIFEST, encoding="utf-8")
    (package_dir / "probe.mthds").write_text(VENDORED_PROBE_MTHDS, encoding="utf-8")
    if with_python:
        (package_dir / "helpers.py").write_text(_HELPER_MODULE, encoding="utf-8")
    fetched = FetchedMethodPackage(
        ref=parse_method_ref(VENDORED_PROBE_ADDRESS),
        full_address=VENDORED_PROBE_ADDRESS,
        commit_sha="c" * 40,
        clone_dir=tmp_path,
        package_dir=package_dir,
        manifest=parse_methods_toml(VENDORED_PROBE_MANIFEST),
    )
    mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=fetched)
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", tmp_path / "global-methods")
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    mocker.patch("pipelex.methods.fetch_on_miss.get_pipelex_home_dir", return_value=tmp_path / "pipelex-home")
    mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
    mocker.patch(
        f"{_PIPELINE_NS}.get_api_config", return_value=ApiConfig(orchestration_mode="direct", allow_request_orchestration_mode_override=False)
    )
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


@pytest.mark.usefixtures("as_the_api_server")
class TestFetchedDependencyPython:
    @pytest.mark.parametrize("route", ["/v1/execute", "/v1/validate"])
    def test_a_fetched_package_shipping_python_is_refused_as_a_request_s_python_is(self, mocker: MockerFixture, tmp_path: Path, route: str):
        client = _client_fetching_the_probe(mocker, tmp_path=tmp_path, with_python=True)
        payload: dict[str, object] = {"files": {"bundle.mthds": UNRESOLVED_PACKAGE_MTHDS}}
        if route == "/v1/execute":
            payload["inputs"] = {"text": "hello"}

        response = client.post(route, json=payload)

        body = assert_problem(response, status=501, code=PipelexErrorCode.DEPLOYMENT_CUSTOM_CODE_REQUIRES_SANDBOX)
        assert body["params"] == {"origin": "package"}
        assert str(tmp_path) not in json.dumps(body)

    def test_a_fetched_package_without_python_runs(self, mocker: MockerFixture, tmp_path: Path):
        client = _client_fetching_the_probe(mocker, tmp_path=tmp_path, with_python=False)

        response = client.post("/v1/execute", json={"files": {"bundle.mthds": UNRESOLVED_PACKAGE_MTHDS}, "inputs": {"text": "hello"}})

        assert response.status_code == 200, response.text
        assert f"{VENDORED_PROBE_MARKER}: hello" in json.dumps(response.json()["pipe_output"]["working_memory"])
