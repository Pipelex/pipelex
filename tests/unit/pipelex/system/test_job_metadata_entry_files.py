"""The record of the files the caller gave, which every pipe of a run carries and looks its own files up in."""

import pickle  # ruff: ignore[suspicious-pickle-import]

import kajson
import pytest

from pipelex.system.entry_file_reads import EntryFileRead, entry_file_url_digest
from pipelex.system.job_metadata import JobMetadata, RunMetadata

BRIEF_URL = "https://example.com/brief.pdf"
ANNEX_URL = "https://example.com/annex.pdf"
BRIEF_READ = EntryFileRead(url_digest=entry_file_url_digest(url=BRIEF_URL), is_read=False)
ANNEX_READ = EntryFileRead(url_digest=entry_file_url_digest(url=ANNEX_URL), is_read=True, media_type="application/pdf")


def _job_metadata(entry_file_reads: list[EntryFileRead] | None) -> JobMetadata:
    return JobMetadata(
        run_metadata=RunMetadata(
            storage_scope="org_abc/mt_1/run_1", read_scope="org_abc", user_id="user", pipeline_run_id="run", entry_file_reads=entry_file_reads
        )
    )


class TestJobMetadataEntryFiles:
    def test_every_copy_made_for_a_pipe_shares_the_record_and_its_lookup(self) -> None:
        """Every pipe start copies its job's metadata, so a run over many files must neither copy nor index them again at each."""
        parent = _job_metadata([BRIEF_READ, ANNEX_READ])

        for child in (parent.copy_with_update(otel_context=None, pipe_code="read_brief"), parent.model_copy(deep=True)):
            assert child.run_metadata is not parent.run_metadata
            assert child.run_metadata.entry_file_reads is parent.run_metadata.entry_file_reads
            assert child.run_metadata.entry_files is parent.run_metadata.entry_files
            assert child.run_metadata == parent.run_metadata

    def test_the_lookup_finds_the_callers_files(self) -> None:
        entry_files = _job_metadata([BRIEF_READ, ANNEX_READ]).run_metadata.entry_files
        assert entry_files.read_of(url=ANNEX_URL) == ANNEX_READ
        assert entry_files.is_callers(url=BRIEF_URL)
        assert not entry_files.is_callers(url="https://example.com/made-by-a-step.pdf")
        # A run whose setup recorded nothing takes every file for the caller's.
        assert _job_metadata(None).run_metadata.entry_files.is_callers(url="https://example.com/made-by-a-step.pdf")

    @pytest.mark.parametrize("deep", [False, True])
    def test_the_lookup_follows_an_update_of_the_record(self, deep: bool) -> None:
        run_metadata = _job_metadata([BRIEF_READ]).run_metadata

        updated = run_metadata.model_copy(update={"entry_file_reads": [ANNEX_READ]}, deep=deep)

        assert (updated.entry_files.is_callers(url=ANNEX_URL), updated.entry_files.is_callers(url=BRIEF_URL)) == (True, False)
        assert (run_metadata.entry_files.is_callers(url=ANNEX_URL), run_metadata.entry_files.is_callers(url=BRIEF_URL)) == (False, True)

    @pytest.mark.parametrize("entry_file_reads", [None, [], [BRIEF_READ, ANNEX_READ]])
    def test_the_record_survives_every_way_a_call_crosses_a_process_and_its_lookup_is_made_there(
        self, entry_file_reads: list[EntryFileRead] | None
    ) -> None:
        job_metadata = _job_metadata(entry_file_reads)
        dumped = job_metadata.model_dump_json()
        assert "entry_files" not in job_metadata.model_dump()["run_metadata"]

        decoded_by_kajson: JobMetadata = kajson.loads(kajson.dumps(job_metadata))
        for received in (
            JobMetadata.model_validate_json(dumped),
            decoded_by_kajson,
            pickle.loads(pickle.dumps(job_metadata)),  # ruff: ignore[suspicious-pickle-usage]
        ):
            assert received.run_metadata == job_metadata.run_metadata
            assert received.run_metadata.entry_files.read_of(url=ANNEX_URL) == (ANNEX_READ if entry_file_reads else None)
