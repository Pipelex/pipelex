"""What a fetched file is held to crosses a process boundary as data."""

import pickle  # ruff: ignore[suspicious-pickle-import]

import kajson
import pytest

from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobConfig, LLMJobParams
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_report import LLMTokenCostReport
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint, joined_constraints
from pipelex.system.job_metadata import JobMetadata, RunMetadata

SCORES_URL = "https://example.com/scores?sig=a&exp=1"
ANNEX_URL = "https://example.com/annex"


def _constraint(*, url: str = SCORES_URL, pipe_code: str = "read_scores") -> FetchedFileConstraint:
    return FetchedFileConstraint(
        url_digest=entry_file_url_digest(url=url),
        pipe_code=pipe_code,
        slot_name="table",
        mime_type_path="claim.mime_type",
        formats=("csv", "xlsx"),
        declared_mime_type="text/csv",
        file_name="scores.csv",
        is_recording=False,
        concept_ref="native.Document",
        is_callers=True,
    )


ON_SCORES = _constraint()
ON_ANNEX = _constraint(url=ANNEX_URL)


def _job_metadata(*constraints: FetchedFileConstraint) -> JobMetadata:
    return JobMetadata(
        run_metadata=RunMetadata(storage_scope="org_abc/mt_1/run_1", read_scope="org_abc", user_id="user", pipeline_run_id="run"),
        fetched_file_constraints=constraints,
    )


class TestFetchedFileConstraints:
    def test_the_constraints_survive_every_way_a_call_crosses_a_process(self):
        job_metadata = _job_metadata(ON_SCORES, ON_ANNEX)

        assert JobMetadata.model_validate_json(job_metadata.model_dump_json()).fetched_file_constraints == (ON_SCORES, ON_ANNEX)
        assert JobMetadata.model_validate(job_metadata.model_dump(mode="json")).fetched_file_constraints == (ON_SCORES, ON_ANNEX)
        assert pickle.loads(pickle.dumps(job_metadata)).fetched_file_constraints == (ON_SCORES, ON_ANNEX)  # ruff: ignore[suspicious-pickle-usage]
        decoded: JobMetadata = kajson.loads(kajson.dumps(job_metadata))
        assert decoded.fetched_file_constraints == (ON_SCORES, ON_ANNEX)

    def test_the_constraint_names_the_file_by_its_digest_alone(self):
        assert "example.com" not in _job_metadata(ON_SCORES).model_dump_json()

    def test_a_job_with_no_constraint_dumps_as_one_that_never_heard_of_them(self):
        dumped = _job_metadata().model_dump()
        assert "fetched_file_constraints" not in dumped
        assert JobMetadata.model_validate(dumped).fetched_file_constraints == ()

    def test_a_deep_copy_of_a_job_s_metadata_shares_its_constraints(self):
        """Every pipe start makes one, so a run over many files must not rebuild a constraint per file at each."""
        job_metadata = _job_metadata(ON_SCORES, ON_ANNEX)
        for copied in (job_metadata.model_copy(deep=True), job_metadata.copy_with_update(otel_context=None)):
            assert copied is not job_metadata
            assert all(
                copy is original for copy, original in zip(copied.fetched_file_constraints, job_metadata.fetched_file_constraints, strict=True)
            )

    @pytest.mark.parametrize("deep", [False, True])
    def test_an_updated_copy_of_a_constraint_leaves_the_constraint_as_it_was(self, deep: bool):
        constraint = _constraint()
        updated = constraint.model_copy(update={"slot_name": "other"}, deep=deep)
        assert (updated.slot_name, constraint.slot_name) == ("other", "table")

    def test_joining_keeps_the_enclosing_first_and_each_once(self):
        enclosing = _constraint(pipe_code="main")
        assert joined_constraints(enclosing=(enclosing,), added=(ON_SCORES,)) == (enclosing, ON_SCORES)
        assert joined_constraints(enclosing=(enclosing, ON_SCORES), added=(ON_SCORES, ON_ANNEX)) == (enclosing, ON_SCORES, ON_ANNEX)
        already = (enclosing, ON_SCORES)
        assert joined_constraints(enclosing=already, added=(ON_SCORES,)) is already

    def test_an_inference_job_leaves_the_constraints_out_of_what_it_reports(self):
        """A job's metadata goes on into every usage record and cost row, where the run's file constraints have no place."""
        job_metadata = _job_metadata(ON_SCORES)
        llm_job = LLMJob(
            job_metadata=job_metadata,
            llm_prompt=LLMPrompt(user_text="Hi"),
            job_params=LLMJobParams(temperature=0.5, max_tokens=None, seed=None),
            job_config=LLMJobConfig(schema_reask_max_attempts=1),
        )
        assert llm_job.job_metadata.fetched_file_constraints == ()
        assert job_metadata.fetched_file_constraints == (ON_SCORES,)
        row = LLMTokenCostReport(
            job_metadata=llm_job.job_metadata,
            inference_model_name="some-llm",
            platform_model_id="some-llm",
            nb_tokens_by_category={},
            costs_by_token_category={},
        ).as_flat_dictionary()
        assert "fetched_file_constraints" not in row
