"""A file a host binds to a template role is printed only when the caller's own blobs hold it.

A bound file is read through the method file store, whose process-wide index serves a file by its hash whichever library
of this process holds it. These tests run the real route, the runner's method file store and its blob store over memory:
a binding held only in another tenant's blobs, or only in that index, is refused before the run, and the same binding
held in the caller's own blobs is checked by run setup and read by the print.
"""

import io
import zipfile
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mthds.method_tree.digest import sha256_hex
from pipelex.cogt.content_generation.doc_gen_bound_template import read_bound_template
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.template_check import TemplateCheckRequest, TemplateFinding
from pipelex.cogt.doc_gen.template_field_reads import TemplateFieldReads
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, HeldFile
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.pipe_operators.doc_gen.pipe_doc_gen import PipeDocGen
from pipelex.pipe_operators.doc_gen.template_role_choice import choose_template_for_role
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipeline.ordered_run_setup import ordered_run_setup
from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.plugins.orchestrator_registry import OrchestratorRegistry
from pipelex.runtime_bridge.payloads import PipelexPipeDispatchAck, PipelexPipeRunOutput
from pipelex.runtime_bridge.serialization import serialize_completed_output
from pipelex.runtime_hub import get_method_file_store, get_runtime_hub
from pipelex.system.template_bindings import TemplateBindingCheck, TemplateBindingVerdict
from pytest_mock import MockerFixture

from pipelex_api.api_config import ApiConfig
from pipelex_api.blob_store import RunnerBlobStore
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router
from pipelex_api.runner_method_file_store import RunnerMethodFileStore, install_runner_method_file_store
from tests.unit._problems import assert_problem

if TYPE_CHECKING:
    from pipelex.system.job_metadata import RunMetadata

_PIPELINE_NS = "pipelex_api.routes.pipelex.pipeline"
_MODE = "temporal"
_ROUTES = ["/v1/execute", "/v1/start"]
_SUCCESS_STATUS = {"/v1/execute": 200, "/v1/start": 202}
_CALLER_SCOPE = "org_acme"
_OTHER_SCOPE = "org_other"
_OTHER_HOLDER = "another-tenant-library"
_ROLE = "Letterhead"
_PIPE_REF = "bound_letters.print_letter"

_LETTER_MTHDS = """
domain = "bound_letters"
description = "Printing a letter on the host's letterhead"
main_pipe = "print_letter"

[pipe.print_letter]
type          = "PipeDocGen"
description   = "Print the letter"
inputs        = { body = "Text" }
output        = "Document"
format        = "docx"
template_role = "Letterhead"
"""


def _letterhead_docx() -> bytes:
    """A Word package, which is all run setup's format judgement reads, carrying a marker telling it apart from others."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("marker/letterhead.txt", "letterhead")
        package.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Override PartName="/main.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
    return buffer.getvalue()


# Built once: a package's entries carry the time it was built, so two builds may differ by their hash.
_LETTERHEAD = _letterhead_docx()
_LETTERHEAD_SHA = sha256_hex(_LETTERHEAD)


class _PrintingOrchestrator:
    """Records each job's run metadata and reads the file its step prints on, as the print does, short of the engine."""

    supports_fire_and_forget = True

    def __init__(self) -> None:
        self.run_metadatas: list[RunMetadata] = []
        self.printed_templates: list[bytes] = []

    async def _print(self, *, pipe_job: PipeJob) -> None:
        run_metadata = pipe_job.job_metadata.run_metadata
        self.run_metadatas.append(run_metadata)
        choice = choose_template_for_role(
            role=_ROLE, doc_gen_format=DocGenFormat.DOCX, pipe_ref=_PIPE_REF, has_template_file=False, run_metadata=run_metadata
        )
        bound_file = choice.bound_template()
        if bound_file is not None:
            self.printed_templates.append(await read_bound_template(bound_file=bound_file, read_scope=run_metadata.read_scope))

    async def execute(self, *, pipe_job: PipeJob, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeRunOutput:  # noqa: ARG002
        await self._print(pipe_job=pipe_job)
        working_memory = pipe_job.get_working_memory()
        working_memory.set_alias(alias=MAIN_STUFF_NAME, target=next(iter(working_memory.root)))
        return serialize_completed_output(
            pipe_output=PipeOutput(working_memory=working_memory, pipeline_run_id=pipe_job.job_metadata.run_metadata.pipeline_run_id),
            workflow_id=None,
        )

    async def start(self, *, order: PipeRunOrder, method: OrderedMethod, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeDispatchAck:  # noqa: ARG002
        # The worker's setup, run in this process: the job a worker builds from the order is what this test reads.
        async with ordered_run_setup(order=order, method=method) as pipe_job:
            await self._print(pipe_job=pipe_job)
            return PipelexPipeDispatchAck(pipeline_run_id=pipe_job.job_metadata.run_metadata.pipeline_run_id, workflow_id="wf-bound-template")


class _EngineChecker:
    """The step's engine's template checker, which finds every file it is handed fit, reading the step's one input, and remembers the files."""

    def __init__(self) -> None:
        self.checked_templates: list[bytes] = []

    def check_template(self, *, request: TemplateCheckRequest) -> list[TemplateFinding]:
        self.checked_templates.append(request.template)
        return []

    def read_template_fields(self, *, request: TemplateCheckRequest) -> TemplateFieldReads:  # noqa: ARG002
        return TemplateFieldReads(paths=frozenset({"body"}))


@pytest.fixture(name="runner_store")
def runner_store_fixture() -> Iterator[None]:
    """Install the runner's method file store, as the server's boot does, and put the process's own back after."""
    install_runner_method_file_store()
    try:
        yield
    finally:
        get_runtime_hub().set_method_file_store(method_file_store=LOCAL_METHOD_FILES)


@pytest.fixture(name="engine_checker")
def engine_checker_fixture(mocker: MockerFixture) -> _EngineChecker:
    """Stand in for a Word engine and its template checker, which this server's deck does not configure: the plugin brings them."""
    checker = _EngineChecker()
    mocker.patch.object(PipeDocGen, "resolve_engine", return_value=DocGenSetting(model="pipelex-docx"))
    mocker.patch("pipelex.pipeline.doc_gen_template_bindings._template_checker", return_value=checker)
    return checker


@pytest.fixture(name="held_by_another_library")
def held_by_another_library_fixture() -> Iterator[None]:
    """Another tenant's library holding the file in this process's index, which serves a hash whichever library holds it."""
    LOCAL_METHOD_FILES.hold_files(holder=_OTHER_HOLDER, files={"kit/letterhead.docx": HeldFile.of_bytes(data=_LETTERHEAD)})
    try:
        yield
    finally:
        LOCAL_METHOD_FILES.release(holder=_OTHER_HOLDER)


def _build_client(mocker: MockerFixture) -> tuple[TestClient, _PrintingOrchestrator]:
    config = ApiConfig(orchestration_mode=_MODE, allow_request_orchestration_mode_override=False)
    mocker.patch(f"{_PIPELINE_NS}.get_api_config", return_value=config)
    orchestrator = _PrintingOrchestrator()
    mocker.patch(f"{_PIPELINE_NS}.get_orchestrator_registry", return_value=OrchestratorRegistry({_MODE: orchestrator}))
    app = FastAPI()
    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app), orchestrator


def _run_body() -> dict[str, Any]:
    return {
        "pipe_code": "print_letter",
        "mthds_contents": [_LETTER_MTHDS],
        "inputs": {"body": "Dear Ada"},
        "read_scope": _CALLER_SCOPE,
        "storage_scope": f"{_CALLER_SCOPE}/mt_1/run_7",
        "template_bindings": [{"role_key": "letterhead", "format": "docx", "sha256": _LETTERHEAD_SHA}],
    }


async def _store_in_scope(*, scope: str) -> None:
    await RunnerBlobStore.make_for_scope(scope=scope).store_blob(data=_LETTERHEAD)


@pytest.mark.usefixtures("runner_store")
@pytest.mark.asyncio(loop_scope="class")
class TestBoundTemplateScope:
    @pytest.mark.parametrize("route", _ROUTES)
    async def test_a_binding_held_only_in_another_read_scope_is_refused_and_never_printed(
        self, mocker: MockerFixture, engine_checker: _EngineChecker, route: str
    ) -> None:
        client, orchestrator = _build_client(mocker)
        await _store_in_scope(scope=_OTHER_SCOPE)

        response = client.post(route, json=_run_body())

        body = assert_problem(response, status=422, code="request.blobs_missing")
        assert body["params"]["missing_blobs"] == [_LETTERHEAD_SHA], body
        # Refused before the run: setup never read the file, and no job reached the print.
        assert engine_checker.checked_templates == []
        assert orchestrator.run_metadatas == []
        assert orchestrator.printed_templates == []

    @pytest.mark.usefixtures("held_by_another_library")
    @pytest.mark.parametrize("route", _ROUTES)
    async def test_a_binding_held_only_in_the_process_index_is_refused_and_never_printed(
        self, mocker: MockerFixture, engine_checker: _EngineChecker, route: str
    ) -> None:
        client, orchestrator = _build_client(mocker)
        # Without the refusal, the run's read would be served from another tenant's library.
        assert isinstance(get_method_file_store(), RunnerMethodFileStore)
        assert await get_method_file_store().read_blob(sha256=_LETTERHEAD_SHA, read_scope=_CALLER_SCOPE) == _LETTERHEAD

        response = client.post(route, json=_run_body())

        body = assert_problem(response, status=422, code="request.blobs_missing")
        assert body["params"]["missing_blobs"] == [_LETTERHEAD_SHA], body
        assert engine_checker.checked_templates == []
        assert orchestrator.run_metadatas == []
        assert orchestrator.printed_templates == []

    @pytest.mark.parametrize("route", _ROUTES)
    async def test_a_binding_held_in_the_callers_own_scope_prints(self, mocker: MockerFixture, engine_checker: _EngineChecker, route: str) -> None:
        client, orchestrator = _build_client(mocker)
        await _store_in_scope(scope=_CALLER_SCOPE)

        response = client.post(route, json=_run_body())

        assert response.status_code == _SUCCESS_STATUS[route], response.text
        # Run setup read the caller's file and found it fit the step.
        assert engine_checker.checked_templates == [_LETTERHEAD]
        (run_metadata,) = orchestrator.run_metadatas
        assert run_metadata.read_scope == _CALLER_SCOPE
        assert run_metadata.template_binding_checks == [
            TemplateBindingCheck(pipe_ref=_PIPE_REF, sha256=_LETTERHEAD_SHA, verdict=TemplateBindingVerdict.FITS)
        ]
        # The step prints on the bound file, read from the caller's own blobs.
        assert orchestrator.printed_templates == [_LETTERHEAD]
