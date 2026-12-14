"""A leaf that fetches a file holds it to the slots of the step it serves and of every pipe enclosing it, on what its
assignment alone carries: the fetch may happen in another process than the one the pipes run in (spec: mthds-format.md,
"File Formats", the first read).
"""

import asyncio
from contextvars import Context
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.assignment_models import TableReadAssignment
from pipelex.cogt.content_generation.table_read_generate import read_table_of_document
from pipelex.errors.problem import ProblemView
from pipelex.pipe_machinery import received_file_formats
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.job_metadata import assignment_with_its_own_constraints
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.misc.fetched_file_checks import fetched_file_constraints_in_force
from tests.unit.pipelex.tools.misc.served_response import served_response

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

    from pipelex.tools.tabular.table_reader import TableRecords

CSV_BYTES = b"team\nReds\n"
XLSX_BYTES = Path("tests/data/documents/Office-Budget.xlsx").read_bytes()
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FIRST_URL = "https://example.com/first.csv"
SECOND_URL = "https://example.com/second.csv"
WORKBOOK_URL = "https://example.com/workbook.csv"

_BUNDLE = """
domain      = "fetch_elsewhere"
description = "Read the scores of several CSV tables given by their addresses"
main_pipe   = "read_every_table"

[concept.Score]
description = "One team's score"
[concept.Score.structure]
team = { type = "text", required = true, description = "The team" }

[pipe.read_every_table]
type             = "PipeBatch"
description      = "Read each table"
inputs           = { tables = { concept = "Document[]", file_formats = ["csv", "xlsx"] } }
output           = "Text[]"
branch_pipe_code = "describe_table"
input_list_name  = "tables"
input_item_name  = "table"

[pipe.describe_table]
type        = "PipeSequence"
description = "Read a table, then describe it"
inputs      = { table = { concept = "Document", file_formats = ["csv"] } }
output      = "Text"
steps       = [{ pipe = "read_table", result = "scores" }, { pipe = "describe_scores", result = "description" }]

[pipe.read_table]
type        = "PipeStructure"
description = "Read the scores table"
inputs      = { table = "Document" }
output      = "Score[]"

[pipe.describe_scores]
type        = "PipeCompose"
description = "Describe the scores"
inputs      = { scores = "Score[]" }
output      = "Text"
template    = "{{ scores }}"
"""


def _serve(request: httpx.Request) -> httpx.Response:
    if str(request.url) == WORKBOOK_URL:
        return served_response(content=XLSX_BYTES, headers={"Content-Type": XLSX_MEDIA_TYPE})
    return served_response(content=CSV_BYTES, headers={"Content-Type": "text/csv"})


def _inputs(*, urls: list[str]) -> "PipelineInputs":
    return {"tables": {"concept": "Document", "content": [{"url": url, "mime_type": "text/csv"} for url in urls]}}


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsAtFetchElsewhere:
    @pytest.fixture
    def sent_assignments(self, mocker: MockerFixture) -> list[TableReadAssignment]:
        """Run the table reader as a host runs a leaf elsewhere: on its serialized assignment, in an empty context."""
        sent: list[TableReadAssignment] = []

        async def _run_elsewhere(*, received: TableReadAssignment) -> "TableRecords":
            assert fetched_file_constraints_in_force() == ()
            with checking_fetched_files(constraints=received.job_metadata.fetched_file_constraints):
                return await read_table_of_document(table_read_assignment=received)

        async def _send_elsewhere(*, table_read_assignment: TableReadAssignment) -> "TableRecords":
            assignment = assignment_with_its_own_constraints(assignment=table_read_assignment)
            sent.append(assignment)
            received = TableReadAssignment.model_validate_json(assignment.model_dump_json())
            return await Context().run(lambda: _task_of(received=received))

        def _task_of(*, received: TableReadAssignment) -> "asyncio.Task[TableRecords]":
            return asyncio.create_task(_run_elsewhere(received=received))

        mocker.patch("pipelex.cogt.content_generation.content_generator.read_table_of_document", side_effect=_send_elsewhere)
        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=httpx.MockTransport(_serve))
        return sent

    async def test_each_leaf_carries_what_every_enclosing_pipe_holds_its_own_file_to(self, sent_assignments: list[TableReadAssignment]):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        await runner.execute(mthds_contents=[_BUNDLE], inputs=_inputs(urls=[FIRST_URL, SECOND_URL]))

        carried = {
            assignment.source_uri: [
                (constraint.pipe_code, constraint.slot_name, constraint.formats, constraint.url_digest)
                for constraint in assignment.job_metadata.fetched_file_constraints
            ]
            for assignment in sent_assignments
        }
        assert carried == {
            url: [
                ("read_every_table", "tables", ("csv", "xlsx"), entry_file_url_digest(url=url)),
                ("describe_table", "table", ("csv",), entry_file_url_digest(url=url)),
            ]
            for url in (FIRST_URL, SECOND_URL)
        }

    async def test_a_batch_s_branch_is_handed_the_constraints_on_its_own_file_alone(
        self, sent_assignments: list[TableReadAssignment], mocker: MockerFixture
    ):
        """A host that runs a branch as an execution of its own hands it this metadata, once per branch."""
        make_pipe_job = mocker.spy(PipeJobFactory, "make_pipe_job")
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        await runner.execute(mthds_contents=[_BUNDLE], inputs=_inputs(urls=[FIRST_URL, SECOND_URL]))

        handed = [
            [constraint.url_digest for constraint in call.kwargs["job_metadata"].fetched_file_constraints]
            for call in make_pipe_job.call_args_list
            if call.kwargs["pipe"].code == "describe_table"
        ]
        assert handed == [[entry_file_url_digest(url=FIRST_URL)], [entry_file_url_digest(url=SECOND_URL)]]
        assert len(sent_assignments) == 2

    async def test_an_enclosing_pipe_s_slot_refuses_the_file_fetched_elsewhere(self, sent_assignments: list[TableReadAssignment]):
        """The step reading the table takes any document; the sequence enclosing it takes CSV alone."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        with pytest.raises(PipelineExecutionError) as raised:
            await runner.execute(mthds_contents=[_BUNDLE], inputs=_inputs(urls=[WORKBOOK_URL]))
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {"input": "table", "field": "mime_type"}
        assert "describe_table" in str(raised.value)
        assert len(sent_assignments) == 1

    async def test_a_file_fetched_in_the_step_s_own_process_is_judged_once_per_slot(self, mocker: MockerFixture):
        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=httpx.MockTransport(_serve))
        judge = mocker.spy(received_file_formats, "judge_fetched_file_on")
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        await runner.execute(mthds_contents=[_BUNDLE], inputs=_inputs(urls=[FIRST_URL]))
        assert [call.kwargs["constraint"].pipe_code for call in judge.call_args_list] == ["read_every_table", "describe_table"]
