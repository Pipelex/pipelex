"""A file fetched in another process than the step's is judged on the constraints carried there, as in the step's own."""

from contextvars import Context

import pytest

from pipelex.pipe_machinery.received_file_formats import checking_fetched_files
from pipelex.pipeline.exceptions import PipelineInputFileFormatError, PipeReceivedFileFormatError
from pipelex.system.entry_file_reads import EntryFileReads
from pipelex.system.fetched_file_constraints import FetchedFileConstraints
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.tools.misc.fetched_file_checks import fetched_file_constraints_in_force
from tests.unit.pipelex.pipe_machinery.received_table import CALLERS_TABLE, PRODUCED_TABLE, XLSX_BYTES, fetch_workbook, table_constraints


def _carried_to_another_process(*, constraints: FetchedFileConstraints) -> FetchedFileConstraints:
    """The constraints as another process reads them from the job's metadata a call carried there."""
    run_metadata = RunMetadata(storage_scope="org_abc/mt_1/run_1", read_scope="org_abc", user_id="user", pipeline_run_id="run")
    sent = JobMetadata(run_metadata=run_metadata, fetched_file_constraints=constraints).model_dump_json()
    return JobMetadata.model_validate_json(sent).fetched_file_constraints


@pytest.mark.asyncio(loop_scope="class")
class TestFetchedInputFormatsInAnotherProcess:
    @pytest.mark.parametrize(
        ("entry_file_reads", "expected_error"),
        [
            pytest.param(CALLERS_TABLE, PipelineInputFileFormatError, id="the-caller-s-file"),
            pytest.param(PRODUCED_TABLE, PipeReceivedFileFormatError, id="a-file-a-step-produced"),
        ],
    )
    async def test_the_refusal_is_the_one_the_step_s_own_process_raises(
        self, entry_file_reads: EntryFileReads, expected_error: type[PipelineInputFileFormatError | PipeReceivedFileFormatError]
    ):
        constraints = table_constraints(entry_file_reads=entry_file_reads)
        with checking_fetched_files(constraints=constraints), pytest.raises(expected_error) as raised_here:
            await fetch_workbook()

        # Another process starts with nothing in force.
        assert Context().run(fetched_file_constraints_in_force) == ()
        assert fetched_file_constraints_in_force() == ()
        assert await fetch_workbook() == XLSX_BYTES
        carried = _carried_to_another_process(constraints=constraints)
        with checking_fetched_files(constraints=carried), pytest.raises(expected_error) as raised_there:
            await fetch_workbook()

        assert str(raised_there.value) == str(raised_here.value)
        assert raised_there.value.problem_params() == raised_here.value.problem_params()

    async def test_the_enclosing_pipe_s_constraint_is_carried_and_judged_first(self):
        """Both the inner step and the pipe enclosing it refuse the workbook: the refusal names the enclosing pipe, judged first."""
        outer = table_constraints(pipe_code="main", formats=["csv"])
        inner = table_constraints(pipe_code="read_scores", formats=["pdf"])
        with checking_fetched_files(constraints=outer), checking_fetched_files(constraints=inner):
            in_force = fetched_file_constraints_in_force()
        assert [constraint.pipe_code for constraint in in_force] == ["main", "read_scores"]
        assert fetched_file_constraints_in_force() == ()

        with (
            checking_fetched_files(constraints=_carried_to_another_process(constraints=in_force)),
            pytest.raises(PipelineInputFileFormatError, match="of pipe 'main'"),
        ):
            await fetch_workbook()

    async def test_constraints_carried_into_the_process_that_made_them_are_in_force_once(self):
        constraints = table_constraints()
        with (
            checking_fetched_files(constraints=constraints),
            checking_fetched_files(constraints=_carried_to_another_process(constraints=constraints)),
        ):
            assert fetched_file_constraints_in_force() == constraints
