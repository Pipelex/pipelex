"""The limits on a method sent inline in `mthds_contents`: the same count, the same size and the same refusal on every route."""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipelex.libraries.library_manager import LibraryManager
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.limits import MAX_BUNDLE_FILES, MAX_MTHDS_FILE_BYTES, MAX_MTHDS_FILES_PER_REQUEST
from pipelex_api.routes import router as api_router
from tests.unit._problems import assert_problem

_RUN_ROUTES = ["/v1/execute", "/v1/start"]

# A bundle whose pipe calls no model, so a run of it completes on a server with no provider key.
_COMPOSE_MTHDS = """\
domain = "smoke"
main_pipe = "echo"

[pipe.echo]
type = "PipeCompose"
description = "Echo"
inputs = { text = "Text" }
output = "Text"
template = "$text"
"""


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


def _padded_to(*, size: int) -> str:
    """The valid bundle, padded with a comment to exactly `size` bytes."""
    padding = size - len(_COMPOSE_MTHDS.encode()) - len("\n#")
    return f"{_COMPOSE_MTHDS}\n#{'a' * padding}"


def _files(*, count: int) -> list[str]:
    """`count` bundles that load together: the valid one, then bundles declaring a domain of their own."""
    return [_COMPOSE_MTHDS, *(f'domain = "part_{index}"\n' for index in range(1, count))]


def _refusal(*, path: str, contents: list[str]) -> dict[str, Any]:
    body: dict[str, Any] = {"mthds_contents": contents}
    if path in _RUN_ROUTES:
        body |= {"pipe_code": "echo", "inputs": {"text": "hello"}}
    return assert_problem(_build_client().post(path, json=body), status=422, code="request.invalid", field="mthds_contents")


class TestInlineMthdsLimits:
    def test_an_inline_method_takes_as_many_files_as_an_archive(self):
        assert MAX_MTHDS_FILES_PER_REQUEST == MAX_BUNDLE_FILES

    @pytest.mark.parametrize("path", _RUN_ROUTES)
    @pytest.mark.parametrize(
        "contents",
        [
            pytest.param(_files(count=MAX_MTHDS_FILES_PER_REQUEST + 1), id="one_file_too_many"),
            pytest.param([_padded_to(size=MAX_MTHDS_FILE_BYTES + 1)], id="one_file_one_byte_too_large"),
        ],
    )
    def test_a_run_past_a_limit_is_refused_as_a_validation_is(self, mocker: MockerFixture, path: str, contents: list[str]):
        load = mocker.spy(LibraryManager, "load_from_blueprints")

        body = _refusal(path=path, contents=contents)

        assert body == _refusal(path="/v1/validate", contents=contents)
        load.assert_not_called()

    def test_a_single_content_is_held_to_the_same_size(self):
        """`mthds_content`, the singular spelling the run routes also read, is the one file of `mthds_contents`."""
        response = _build_client().post(
            "/v1/execute", json={"pipe_code": "echo", "mthds_content": _padded_to(size=MAX_MTHDS_FILE_BYTES + 1), "inputs": {"text": "hello"}}
        )

        assert_problem(response, status=422, code="request.invalid", field="mthds_contents")

    @pytest.mark.parametrize(
        "contents",
        [
            pytest.param(_files(count=MAX_MTHDS_FILES_PER_REQUEST), id="as_many_files_as_allowed"),
            pytest.param([_padded_to(size=MAX_MTHDS_FILE_BYTES)], id="one_file_at_the_size_limit"),
        ],
    )
    def test_a_method_at_a_limit_still_runs(self, contents: list[str]):
        response = _build_client().post("/v1/execute", json={"pipe_code": "echo", "mthds_contents": contents, "inputs": {"text": "hello"}})

        assert response.status_code == 200, response.text
        assert response.json()["state"] == "COMPLETED"
