"""A completed run's notes on its missing parts, in the view of whoever reads the `/execute` response.

The orchestrator is a stub that completes the run with every note `PipeOutput` declares set, so a note added to the
runtime later is covered here with no change: a caller must read a sentence in its place, and the log must carry it.
"""

import logging
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.problem import ProblemView
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.plugins.orchestrator_registry import OrchestratorRegistry
from pipelex.runtime_bridge.payloads import PipelexPipeDispatchAck, PipelexPipeRunOutput
from pipelex.runtime_bridge.serialization import serialize_completed_output
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.problem_view import mark_operator_request
from pipelex_api.routes import router as api_router
from pipelex_api.run_notes import CALLER_SENTENCES, GENERAL_CALLER_SENTENCE, RUN_NOTE_FIELD_SUFFIX, WITHHELD_NOTES_MESSAGE, apply_run_notes_view
from tests.unit._constants import VALID_MTHDS

_PATH_IN_NOTES = "/srv/runner/traces/run-1.ndjson"
_NOTE_FIELDS = sorted(name for name in PipeOutput.model_fields if name.endswith(RUN_NOTE_FIELD_SUFFIX))
_NOTES = {name: f"{name}: [Errno 13] Permission denied: '{_PATH_IN_NOTES}'" for name in _NOTE_FIELDS}

# The text fields of `PipeOutput` that are not notes: what the run answers, never why a part of it is missing.
_TEXT_FIELDS_THAT_ARE_NOT_NOTES = {"pipeline_run_id", "result_line"}


class _IncompleteRunOrchestrator:
    """Completes a run, echoing its inputs, with the given notes set on its output."""

    supports_fire_and_forget = False

    def __init__(self, *, notes: dict[str, str]) -> None:
        self._notes = notes

    async def execute(self, *, pipe_job: PipeJob, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeRunOutput:
        _ = delivery_assignment
        working_memory = pipe_job.get_working_memory()
        working_memory.set_alias(alias=MAIN_STUFF_NAME, target=next(iter(working_memory.root)))
        pipe_output = PipeOutput(working_memory=working_memory, pipeline_run_id=pipe_job.job_metadata.run_metadata.pipeline_run_id)
        return serialize_completed_output(pipe_output=pipe_output.model_copy(update=self._notes), workflow_id=None)

    async def start(self, *, order: PipeRunOrder, method: OrderedMethod, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeDispatchAck:
        raise NotImplementedError


def _execute(mocker: MockerFixture, *, view: ProblemView, notes: dict[str, str]) -> dict[str, Any]:
    """The `pipe_output` a reader of `view` receives for a run completed with `notes`."""
    registry = OrchestratorRegistry({"direct": _IncompleteRunOrchestrator(notes=notes)})
    mocker.patch("pipelex_api.routes.pipelex.pipeline.get_orchestrator_registry", return_value=registry)
    app = FastAPI()
    match view:
        case ProblemView.OPERATOR:
            app.include_router(api_router, prefix="/v1", dependencies=[Depends(mark_operator_request)])
        case ProblemView.CALLER:
            app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    response = TestClient(app).post(
        "/v1/execute",
        json={"pipe_code": "echo", "mthds_contents": [VALID_MTHDS], "inputs": {"text": "hello"}, "pipeline_run_id": "run-1"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "COMPLETED"
    pipe_output: dict[str, Any] = response.json()["pipe_output"]
    return pipe_output


def _notes_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == WITHHELD_NOTES_MESSAGE]


class TestRunNotes:
    def test_a_caller_reads_a_sentence_and_the_log_carries_the_note(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture):
        with caplog.at_level(logging.WARNING):
            pipe_output = _execute(mocker, view=ProblemView.CALLER, notes=_NOTES)

        for name in _NOTE_FIELDS:
            assert pipe_output[name] == CALLER_SENTENCES[name]
            assert "missing" in pipe_output[name]
            assert _PATH_IN_NOTES not in pipe_output[name]
        records = _notes_records(caplog)
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert getattr(records[0], "pipeline_run_id", None) == "run-1"
        for name, note in _NOTES.items():
            assert getattr(records[0], f"pipe_output.{name}", None) == note

    def test_the_operator_reads_the_notes_as_written(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture):
        with caplog.at_level(logging.WARNING):
            pipe_output = _execute(mocker, view=ProblemView.OPERATOR, notes=_NOTES)

        assert {name: pipe_output[name] for name in _NOTE_FIELDS} == _NOTES
        # A failed description never invalidates the run: beside its note the part itself is null, never an empty one.
        assert pipe_output["pipe_io_artifacts"] is None
        assert _notes_records(caplog) == []

    def test_the_artifacts_note_alone_reaches_the_operator(self, mocker: MockerFixture):
        """A run whose graph and usage are whole still says why its I/O artifacts are missing."""
        note = _NOTES["pipe_io_artifacts_error"]

        pipe_output = _execute(mocker, view=ProblemView.OPERATOR, notes={"pipe_io_artifacts_error": note})

        assert pipe_output["pipe_io_artifacts_error"] == note
        assert pipe_output["pipe_io_artifacts"] is None

    def test_a_complete_result_carries_no_note(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture):
        with caplog.at_level(logging.WARNING):
            pipe_output = _execute(mocker, view=ProblemView.CALLER, notes={})

        assert {pipe_output[name] for name in _NOTE_FIELDS} == {None}
        assert _notes_records(caplog) == []

    def test_a_note_with_no_sentence_of_its_own_gives_a_caller_the_general_one(self):
        pipe_output_dump: dict[str, Any] = {"later_part_error": _PATH_IN_NOTES, "result_line": "Done"}

        apply_run_notes_view(pipe_output_dump=pipe_output_dump, view=ProblemView.CALLER, pipeline_run_id="run-1")

        assert pipe_output_dump == {"later_part_error": GENERAL_CALLER_SENTENCE, "result_line": "Done"}

    def test_every_text_field_of_the_output_is_a_note_with_a_sentence_or_known_not_to_be_one(self):
        """A text field added to `PipeOutput` fails here until it is named as a note, with its sentence, or listed as none."""
        text_fields = {name for name, field in PipeOutput.model_fields.items() if field.annotation in (str, str | None)}

        assert text_fields - _TEXT_FIELDS_THAT_ARE_NOT_NOTES == set(CALLER_SENTENCES)
        assert set(_NOTE_FIELDS) == set(CALLER_SENTENCES)
