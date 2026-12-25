import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipelex.config import get_config
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router

_OVER_BUDGET = "pipelex.deployment.needed_inputs_walk_budget_exceeded"

# A text written, then reviewed by a condition that may ask for it to be written again.
_REVIEWED_TEXT_MTHDS = """
domain = "reviewed_text"
description = "A text written until its review keeps it"
main_pipe = "write_and_review"

[pipe.write_and_review]
type = "PipeSequence"
description = "Writes a text and has it reviewed"
inputs = { topic = "Text" }
output = "Text"
steps = [{ pipe = "write", result = "draft" }, { pipe = "review", result = "reviewed" }]

[pipe.write]
type = "PipeCompose"
description = "Writes a text"
inputs = { topic = "Text" }
output = "Text"
template = "About $topic"

[pipe.review]
type = "PipeCondition"
description = "Keeps the text or has it written again"
inputs = { topic = "Text", draft = "Text" }
output = "Text"
expression = "draft.text"
outcomes = { again = "write_and_review" }
default_outcome = "keep"

[pipe.keep]
type = "PipeCompose"
description = "Keeps the text"
inputs = { draft = "Text" }
output = "Text"
template = "$draft"
"""


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


class TestNeededInputsWalkBudget:
    @pytest.mark.parametrize(("budget", "is_valid"), [(None, True), (5, False)])
    def test_a_validation_answers_the_budget_as_its_verdict_on_the_method(self, mocker: MockerFixture, budget: int | None, is_valid: bool) -> None:
        if budget is not None:
            mocker.patch.object(get_config().interpreter.method_limits, "max_needed_inputs_walk_steps", budget)

        response = _build_client().post("/v1/validate", json={"mthds_contents": [_REVIEWED_TEXT_MTHDS]})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["is_valid"] is is_valid, body
        if not is_valid:
            assert [(error["code"], error["params"]) for error in body["errors"]] == [(_OVER_BUDGET, {"budget": budget})]

    def test_a_run_of_a_method_past_the_budget_is_refused_before_it_starts(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_needed_inputs_walk_steps", 5)

        response = _build_client().post("/v1/execute", json={"mthds_contents": [_REVIEWED_TEXT_MTHDS], "inputs": {"topic": "rivers"}})

        assert response.status_code == 422, response.text
        assert _OVER_BUDGET in response.text
