"""A `pipeline_run_id` a caller chooses names a run only among that caller's own runs.

While one caller has a run in flight under an id, the same caller is refused the id with a 409
`pipelex.run.already_exists`, and another caller may run under it: the response, the run and its job carry the id
exactly as each caller sent it. A deployment that identifies no caller attributes every request to one caller, so there
every request shares one set of run ids.
"""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import get_pipeline_manager
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipeline.ordered_run_setup import ordered_run_setup
from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.plugins.orchestrator_registry import OrchestratorRegistry
from pipelex.runtime_bridge.payloads import PipelexPipeDispatchAck, PipelexPipeRunOutput
from pipelex.runtime_bridge.serialization import serialize_completed_output
from pipelex.system.storage_scope import SINGLE_TENANT_USER_ID
from pytest_mock import MockerFixture

from pipelex_api.api_config import ApiConfig
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router
from pipelex_api.security import RequestUser
from tests.unit._constants import VALID_MTHDS
from tests.unit._problems import ClientResponse, assert_problem

_PIPELINE_NS = "pipelex_api.routes.pipelex.pipeline"
_RUN_ID = "order-1001"
_FIRST_CALLER = "user_a"
_SECOND_CALLER = "user_b"
# The header this test's app reads the caller from, standing in for what an auth mode binds.
_TEST_CALLER_HEADER = "x-test-caller"


class _EchoOrchestrator:
    """A blocking orchestrator that answers each job with its own input, and records the jobs it ran."""

    supports_fire_and_forget = False

    def __init__(self) -> None:
        self.jobs: list[PipeJob] = []

    async def execute(self, *, pipe_job: PipeJob, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeRunOutput:
        del delivery_assignment
        self.jobs.append(pipe_job)
        working_memory = pipe_job.get_working_memory()
        working_memory.set_alias(alias=MAIN_STUFF_NAME, target=next(iter(working_memory.root)))
        pipe_output = PipeOutput(working_memory=working_memory, pipeline_run_id=pipe_job.job_metadata.run_metadata.pipeline_run_id)
        return serialize_completed_output(pipe_output=pipe_output, workflow_id=None)

    async def start(self, *, order: PipeRunOrder, method: OrderedMethod, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeDispatchAck:
        # The worker's setup, run in this process: the job a worker builds from the order is what this test reads.
        async with ordered_run_setup(order=order, method=method) as pipe_job:
            del pipe_job, delivery_assignment
            msg = "This blocking orchestrator takes no fire-and-forget run."
            raise AssertionError(msg)


def _client(mocker: MockerFixture, *, binds_callers: bool) -> tuple[TestClient, _EchoOrchestrator]:
    orchestrator = _EchoOrchestrator()
    mocker.patch(
        f"{_PIPELINE_NS}.get_api_config", return_value=ApiConfig(orchestration_mode="direct", allow_request_orchestration_mode_override=False)
    )
    mocker.patch(f"{_PIPELINE_NS}.get_orchestrator_registry", return_value=OrchestratorRegistry({"direct": orchestrator}))
    app = FastAPI()
    if binds_callers:

        async def _bind_user(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
            request.state.user = RequestUser(user_id=request.headers[_TEST_CALLER_HEADER])
            return await call_next(request)

        app.middleware("http")(_bind_user)
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app), orchestrator


def _execute(client: TestClient, *, caller: str | None = None) -> ClientResponse:
    headers = {_TEST_CALLER_HEADER: caller} if caller is not None else {}
    body = {"pipe_code": "echo", "mthds_contents": [VALID_MTHDS], "inputs": {"text": "hello"}, "pipeline_run_id": _RUN_ID}
    return client.post("/v1/execute", json=body, headers=headers)


class TestRunIdPerCaller:
    def test_another_caller_runs_under_an_id_a_run_in_flight_holds(self, mocker: MockerFixture) -> None:
        client, orchestrator = _client(mocker, binds_callers=True)
        manager = get_pipeline_manager()
        manager.add_new_pipeline(pipe_code=None, user_id=_FIRST_CALLER, pipeline_run_id=_RUN_ID)
        try:
            response = _execute(client, caller=_SECOND_CALLER)
        finally:
            manager.remove_pipeline(user_id=_FIRST_CALLER, pipeline_run_id=_RUN_ID)

        assert response.status_code == 200, response.text
        assert response.json()["pipeline_run_id"] == _RUN_ID
        run_metadata = orchestrator.jobs[0].job_metadata.run_metadata
        assert run_metadata.pipeline_run_id == _RUN_ID
        assert run_metadata.user_id == _SECOND_CALLER
        assert manager.get_optional_pipeline(user_id=_SECOND_CALLER, pipeline_run_id=_RUN_ID) is None

    def test_the_same_caller_is_refused_its_own_id_in_flight(self, mocker: MockerFixture) -> None:
        client, orchestrator = _client(mocker, binds_callers=True)
        manager = get_pipeline_manager()
        manager.add_new_pipeline(pipe_code=None, user_id=_FIRST_CALLER, pipeline_run_id=_RUN_ID)
        try:
            response = _execute(client, caller=_FIRST_CALLER)
        finally:
            manager.remove_pipeline(user_id=_FIRST_CALLER, pipeline_run_id=_RUN_ID)

        problem = assert_problem(response, status=409, code=PipelexErrorCode.RUN_ALREADY_EXISTS)
        assert problem["params"] == {"pipeline_run_id": _RUN_ID}
        assert orchestrator.jobs == []

    def test_a_deployment_that_identifies_no_caller_shares_one_set_of_ids(self, mocker: MockerFixture) -> None:
        client, orchestrator = _client(mocker, binds_callers=False)
        manager = get_pipeline_manager()
        manager.add_new_pipeline(pipe_code=None, user_id=SINGLE_TENANT_USER_ID, pipeline_run_id=_RUN_ID)
        try:
            response = _execute(client)
        finally:
            manager.remove_pipeline(user_id=SINGLE_TENANT_USER_ID, pipeline_run_id=_RUN_ID)

        assert_problem(response, status=409, code=PipelexErrorCode.RUN_ALREADY_EXISTS)
        assert orchestrator.jobs == []
