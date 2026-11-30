from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.plugins.orchestrator_registry import OrchestratorRegistry
from pipelex.runtime_bridge.payloads import PipelexPipeDispatchAck, PipelexPipeRunOutput
from pipelex.runtime_bridge.serialization import serialize_completed_output
from pipelex.system.template_bindings import TemplateBinding
from pytest_mock import MockerFixture

from pipelex_api.api_config import ApiConfig
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router
from tests.unit._constants import VALID_MTHDS
from tests.unit._problems import assert_problem

if TYPE_CHECKING:
    from pipelex.system.job_metadata import RunMetadata

_PIPELINE_NS = "pipelex_api.routes.pipelex.pipeline"
_MODE = "temporal"
_ROUTES = ["/v1/execute", "/v1/start"]
_SUCCESS_STATUS = {"/v1/execute": 200, "/v1/start": 202}
_SHA = "d" * 64


class _RecordingOrchestrator:
    """Records the `RunMetadata` of every job it is handed, on either arm."""

    supports_fire_and_forget = True

    def __init__(self) -> None:
        self.run_metadatas: list[RunMetadata] = []

    async def execute(self, *, pipe_job: PipeJob, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeRunOutput:  # noqa: ARG002
        self.run_metadatas.append(pipe_job.job_metadata.run_metadata)
        working_memory = pipe_job.get_working_memory()
        working_memory.set_alias(alias=MAIN_STUFF_NAME, target=next(iter(working_memory.root)))
        return serialize_completed_output(
            pipe_output=PipeOutput(working_memory=working_memory, pipeline_run_id=pipe_job.job_metadata.run_metadata.pipeline_run_id),
            workflow_id=None,
        )

    async def start(self, *, pipe_job: PipeJob, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeDispatchAck:  # noqa: ARG002
        self.run_metadatas.append(pipe_job.job_metadata.run_metadata)
        return PipelexPipeDispatchAck(pipeline_run_id=pipe_job.job_metadata.run_metadata.pipeline_run_id, workflow_id="wf-template-bindings")


def _build_client(mocker: MockerFixture) -> tuple[TestClient, _RecordingOrchestrator]:
    config = ApiConfig(orchestration_mode=_MODE, allow_request_orchestration_mode_override=False)
    mocker.patch(f"{_PIPELINE_NS}.get_api_config", return_value=config)
    orchestrator = _RecordingOrchestrator()
    mocker.patch(f"{_PIPELINE_NS}.get_orchestrator_registry", return_value=OrchestratorRegistry({_MODE: orchestrator}))
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app), orchestrator


def _run_body(**extras: Any) -> dict[str, Any]:
    return {"pipe_code": "echo", "mthds_contents": [VALID_MTHDS], "inputs": {"text": "hello"}, **extras}


class TestTemplateBindingsReachTheRun:
    @pytest.mark.parametrize("route", _ROUTES)
    def test_the_bindings_reach_the_run_metadata(self, mocker: MockerFixture, route: str) -> None:
        client, orchestrator = _build_client(mocker)

        response = client.post(route, json=_run_body(template_bindings=[{"role_key": "letterhead", "format": "docx", "sha256": _SHA}]))

        assert response.status_code == _SUCCESS_STATUS[route], response.text
        (run_metadata,) = orchestrator.run_metadatas
        assert run_metadata.template_bindings == [TemplateBinding(role_key="letterhead", format=DocGenFormat.DOCX, sha256=_SHA)]
        # The method names no template role, so setup has nothing to check.
        assert run_metadata.template_binding_checks == []

    @pytest.mark.parametrize("route", _ROUTES)
    def test_a_run_binding_nothing_carries_no_bindings(self, mocker: MockerFixture, route: str) -> None:
        client, orchestrator = _build_client(mocker)

        response = client.post(route, json=_run_body())

        assert response.status_code == _SUCCESS_STATUS[route], response.text
        (run_metadata,) = orchestrator.run_metadatas
        assert run_metadata.template_bindings == []

    @pytest.mark.parametrize("route", _ROUTES)
    @pytest.mark.parametrize(
        "bad_bindings",
        [
            pytest.param([{"role_key": "letterhead", "format": "pdf", "sha256": _SHA}], id="pdf"),
            pytest.param([{"role_key": "letterhead", "format": "docx", "sha256": "not-a-hash"}], id="bad-hash"),
            pytest.param([{"role_key": "letterhead", "format": "docx"}], id="no-hash"),
            pytest.param([{"role_key": "letter\nhead", "format": "docx", "sha256": _SHA}], id="newline"),
            pytest.param(
                [
                    {"role_key": "letterhead", "format": "docx", "sha256": _SHA},
                    {"role_key": "Letterhead", "format": "docx", "sha256": "e" * 64},
                ],
                id="two-files-for-one-role",
            ),
            pytest.param([{"role_key": "letterhead", "format": "docx", "sha256": _SHA, "kit_id": "k"}], id="unknown-field"),
            pytest.param({"letterhead": _SHA}, id="not-a-list"),
        ],
    )
    def test_malformed_bindings_are_a_422_naming_the_field(self, mocker: MockerFixture, route: str, bad_bindings: Any) -> None:
        client, orchestrator = _build_client(mocker)

        response = client.post(route, json=_run_body(template_bindings=bad_bindings))

        body = assert_problem(response, status=422, code="request.invalid")
        # The field, or a path into it naming the binding and its refused key.
        refused_field = body["params"]["field"]
        assert refused_field == "template_bindings" or refused_field.startswith("template_bindings."), body
        assert orchestrator.run_metadatas == []
