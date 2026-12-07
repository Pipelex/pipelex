"""`/v1/validate` stops the dry runs of a validation at the deployment's deadline, and answers the invalid verdict naming it."""

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipelex.config import get_config
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router

_DEADLINE_CODE = "pipelex.deployment.validation_deadline_exceeded"


def _outline_bundle(*, depth: int) -> str:
    """An invented outline whose every level writes the level below twice, so its dry run starts 2^(depth+1) - 1 pipe runs."""
    levels: list[str] = ['domain = "invented_outline"\ndescription = "An invented outline"\nmain_pipe = "level_0"\n']
    for index_level in range(depth):
        levels.append(
            f"""
[pipe.level_{index_level}]
type = "PipeSequence"
description = "Writes the level below twice"
output = "Text"
steps = [
  {{ pipe = "level_{index_level + 1}", result = "first" }},
  {{ pipe = "level_{index_level + 1}", result = "second" }},
]
"""
        )
    levels.append(
        f"""
[pipe.level_{depth}]
type = "PipeCompose"
description = "Writes out a line of the outline"
output = "Text"
template = "An invented line"
"""
    )
    return "".join(levels)


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


def _deadline_params(*, errors: list[dict[str, Any]]) -> list[Any]:
    return [error.get("params") for error in errors if error.get("code") == _DEADLINE_CODE]


class TestValidateDeadline:
    def test_dry_runs_past_the_deadline_answer_the_invalid_verdict_naming_it(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.001)

        response = _build_client().post("/v1/validate", json={"mthds_contents": [_outline_bundle(depth=8)]})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["is_valid"] is False, body
        assert _deadline_params(errors=body["errors"]) == [{"limit": 0.001}]

    def test_a_method_validating_within_the_deadline_is_valid(self) -> None:
        response = _build_client().post("/v1/validate", json={"mthds_contents": [_outline_bundle(depth=3)]})

        assert response.status_code == 200, response.text
        assert response.json()["is_valid"] is True, response.text
