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
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.problem import ProblemView
from pipelex.pipe_machinery import received_file_formats
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_router import PipeRouter
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.entry_file_reads import entry_file_url_digest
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

# The address each branch fetches is in no item and in no value the branch is given: the branch composes it. The entry
# sequence holds the file at that address, which it received itself, to CSV.
_COMPOSED_ADDRESS_BUNDLE = """
domain      = "composed_address"
description = "Read tables whose addresses are composed from their names"
main_pipe   = "check_reference"

[concept.Score]
description = "One team's score"
[concept.Score.structure]
team = { type = "text", required = true, description = "The team" }

[pipe.check_reference]
type        = "PipeSequence"
description = "Note the reference table, then read every named table"
inputs      = { reference = { concept = "Document", file_formats = ["csv"] }, names = "Text[]" }
output      = "Text[]"
steps       = [{ pipe = "note_reference", result = "note" }, { pipe = "read_every_name", result = "descriptions" }]

[pipe.note_reference]
type        = "PipeCompose"
description = "Note which table is the reference"
inputs      = { reference = "Document" }
output      = "Text"
template    = "{{ reference.filename }}"

[pipe.read_every_name]
type             = "PipeBatch"
description      = "Read each named table"
inputs           = { names = "Text[]" }
output           = "Text[]"
branch_pipe_code = "read_named_table"
input_list_name  = "names"
input_item_name  = "name"

[pipe.read_named_table]
type        = "PipeSequence"
description = "Compose a table's address, then read it"
inputs      = { name = "Text" }
output      = "Text"
steps       = [
  { pipe = "compose_table", result = "table" },
  { pipe = "read_table", result = "scores" },
  { pipe = "describe_scores", result = "description" },
]

[pipe.compose_table]
type        = "PipeCompose"
description = "Compose a table's address from its name"
inputs      = { name = "Text" }
output      = "Document"

[pipe.compose_table.construct]
url       = { template = "https://example.com/$name" }
mime_type = "text/csv"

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

# Every branch reads its table and is given the whole list of tables too.
_WHOLE_LIST_BUNDLE = """
domain      = "whole_list"
description = "Read each table beside the list it comes from"
main_pipe   = "read_every_table"

[pipe.read_every_table]
type             = "PipeBatch"
description      = "Name each table"
inputs           = { tables = { concept = "Document[]", file_formats = ["csv"] } }
output           = "Text[]"
branch_pipe_code = "describe_table"
input_list_name  = "tables"
input_item_name  = "table"

[pipe.describe_table]
type        = "PipeCompose"
description = "Name a table and the tables it stands among"
inputs      = { table = "Document", tables = "Document[]" }
output      = "Text"
template    = "{{ table.url }} among {% for other in tables %}{{ other.url }} {% endfor %}"
"""

# The step reads one of the two files the sequence receives.
_TWO_FILES_BUNDLE = """
domain      = "two_files"
description = "Read one of two tables"
main_pipe   = "read_first"

[concept.Score]
description = "One team's score"
[concept.Score.structure]
team = { type = "text", required = true, description = "The team" }

[pipe.read_first]
type        = "PipeSequence"
description = "Name the second table and read the first"
inputs      = { second = { concept = "Document", file_formats = ["csv"] }, first = { concept = "Document", file_formats = ["csv", "xlsx"] } }
output      = "Score[]"
steps       = [{ pipe = "name_second", result = "second_name" }, { pipe = "read_table", result = "scores" }]

[pipe.name_second]
type        = "PipeCompose"
description = "Name the second table"
inputs      = { second = "Document" }
output      = "Text"
template    = "{{ second.url }}"

[pipe.read_table]
type        = "PipeStructure"
description = "Read the first table"
inputs      = { first = { concept = "Document", file_formats = ["csv"] } }
output      = "Score[]"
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
            sent.append(table_read_assignment)
            received = TableReadAssignment.model_validate_json(table_read_assignment.model_dump_json())
            return await Context().run(lambda: _task_of(received=received))

        def _task_of(*, received: TableReadAssignment) -> "asyncio.Task[TableRecords]":
            return asyncio.create_task(_run_elsewhere(received=received))

        mocker.patch("pipelex.cogt.content_generation.content_generator.read_table_of_document", side_effect=_send_elsewhere)
        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=httpx.MockTransport(_serve))
        return sent

    @pytest.fixture
    def branch_constraint_digests(self, mocker: MockerFixture) -> list[list[str]]:
        """The files named by the constraints of each batch branch's job, in the order the branches start."""
        handed: list[list[str]] = []
        run_batch_branch = PipeRouter.run_batch_branch

        async def _run_batch_branch(self: PipeRouter, pipe_job: PipeJob) -> PipeOutput:
            handed.append([constraint.url_digest for constraint in pipe_job.job_metadata.fetched_file_constraints])
            return await run_batch_branch(self, pipe_job)

        mocker.patch.object(PipeRouter, "run_batch_branch", _run_batch_branch)
        return handed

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

    async def test_a_leaf_carries_everything_in_force_for_its_step(self, sent_assignments: list[TableReadAssignment]):
        """The constraint on a file the leaf's assignment does not show included: no host is asked to leave anything out."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {
            "first": {"concept": "Document", "content": {"url": FIRST_URL, "mime_type": "text/csv"}},
            "second": {"concept": "Document", "content": {"url": SECOND_URL, "mime_type": "text/csv"}},
        }
        await runner.execute(mthds_contents=[_TWO_FILES_BUNDLE], inputs=inputs)

        (assignment,) = sent_assignments
        assert assignment.source_uri == FIRST_URL
        assert [
            (constraint.pipe_code, constraint.slot_name, constraint.url_digest) for constraint in assignment.job_metadata.fetched_file_constraints
        ] == [
            ("read_first", "second", entry_file_url_digest(url=SECOND_URL)),
            ("read_first", "first", entry_file_url_digest(url=FIRST_URL)),
            ("read_table", "first", entry_file_url_digest(url=FIRST_URL)),
        ]

    async def test_an_address_a_branch_composes_is_held_to_the_slot_of_the_pipe_enclosing_the_batch(
        self, sent_assignments: list[TableReadAssignment], branch_constraint_digests: list[list[str]]
    ):
        """The batch's job shows the address nowhere when it starts the branch, so the branch keeps the constraint on it."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {
            "reference": {"concept": "Document", "content": {"url": WORKBOOK_URL, "mime_type": "text/csv", "filename": "workbook.csv"}},
            "names": {"concept": "Text", "content": ["workbook.csv"]},
        }
        with pytest.raises(PipelineExecutionError) as raised:
            await runner.execute(mthds_contents=[_COMPOSED_ADDRESS_BUNDLE], inputs=inputs)
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {"input": "reference", "field": "mime_type"}
        assert "check_reference" in str(raised.value)
        assert [assignment.source_uri for assignment in sent_assignments] == [WORKBOOK_URL]
        assert branch_constraint_digests == [[entry_file_url_digest(url=WORKBOOK_URL)]]

    async def test_a_batch_s_branch_leaves_out_the_constraints_on_the_other_items_files(
        self, sent_assignments: list[TableReadAssignment], branch_constraint_digests: list[list[str]]
    ):
        """A host that runs a branch as an execution of its own hands it this metadata, once per branch."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        await runner.execute(mthds_contents=[_BUNDLE], inputs=_inputs(urls=[FIRST_URL, SECOND_URL]))

        assert branch_constraint_digests == [[entry_file_url_digest(url=FIRST_URL)], [entry_file_url_digest(url=SECOND_URL)]]
        assert len(sent_assignments) == 2

    async def test_a_branch_that_reads_the_batched_list_leaves_out_nothing(self, branch_constraint_digests: list[list[str]]):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        await runner.execute(mthds_contents=[_WHOLE_LIST_BUNDLE], inputs=_inputs(urls=[FIRST_URL, SECOND_URL]))
        both = [entry_file_url_digest(url=FIRST_URL), entry_file_url_digest(url=SECOND_URL)]
        assert branch_constraint_digests == [both, both]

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
