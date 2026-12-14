"""What a fetched file is held to crosses a process boundary as data, and a call carries what concerns its own files."""

import pickle  # ruff: ignore[suspicious-pickle-import]
from typing import Any

import kajson
import pytest
from pydantic import BaseModel

from pipelex.cogt.content_generation.assignment_models import SearchAssignment, SearchObjectAssignment, TableReadAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobConfig, LLMJobParams
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_report import LLMTokenCostReport
from pipelex.cogt.search.search_setting import SearchSetting
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint, constraints_on_held_files, joined_constraints
from pipelex.system.job_metadata import JobMetadata, RunMetadata, assignment_with_its_own_constraints
from pipelex.system.pipe_run_mode import PipeRunMode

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


def _memory(*, url: str) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    document = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT)
    memory.add_new_stuff(name="table", stuff=StuffFactory.make_stuff(concept=document, content=DocumentContent(url=url), name="table"))
    return memory


def _table_read(*, job_metadata: JobMetadata, source_uri: str = SCORES_URL) -> TableReadAssignment:
    return TableReadAssignment(
        job_metadata=job_metadata, cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE), source_uri=source_uri, field_names=["team"]
    )


class _Holder(BaseModel):
    value: Any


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

    def test_joining_keeps_the_enclosing_first_and_each_once(self):
        enclosing = _constraint(pipe_code="main")
        assert joined_constraints(enclosing=(enclosing,), added=(ON_SCORES,)) == (enclosing, ON_SCORES)
        assert joined_constraints(enclosing=(enclosing, ON_SCORES), added=(ON_SCORES, ON_ANNEX)) == (enclosing, ON_SCORES, ON_ANNEX)
        already = (enclosing, ON_SCORES)
        assert joined_constraints(enclosing=already, added=(ON_SCORES,)) is already

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(SCORES_URL, id="the-address"),
            pytest.param({"files": [{"url": SCORES_URL}]}, id="nested-mappings"),
            pytest.param({SCORES_URL: 1}, id="a-key"),
            pytest.param(_Holder(value=(DocumentContent(url=SCORES_URL),)), id="a-model"),
            pytest.param(_memory(url=SCORES_URL), id="a-memory"),
            pytest.param(_memory(url=SCORES_URL).dump_for_transport(), id="a-transported-memory"),
            pytest.param('<img src="https://example.com/scores?sig=a&amp;exp=1">', id="an-html-attribute"),
            pytest.param("<img src='https://example.com/scores?sig=a&exp=1'>", id="a-single-quoted-attribute"),
            pytest.param("background: url(https://example.com/scores?sig=a&exp=1);", id="a-stylesheet"),
            pytest.param("See https://example.com/scores?sig=a&exp=1.", id="a-sentence"),
        ],
    )
    def test_a_payload_keeps_the_constraints_on_the_files_it_holds(self, payload: Any):
        assert constraints_on_held_files(constraints=(ON_ANNEX, ON_SCORES), payload=payload) == (ON_SCORES,)

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(None, id="nothing"),
            pytest.param({"url": "https://example.com/other"}, id="another-address"),
            pytest.param({"url": "data:text/csv;base64,AAAA", "raw": b"https://example.com/annex"}, id="no-address"),
        ],
    )
    def test_a_payload_holding_none_of_the_files_keeps_none(self, payload: Any):
        assert constraints_on_held_files(constraints=(ON_ANNEX, ON_SCORES), payload=payload) == ()

    def test_a_payload_holding_itself_is_walked_once(self):
        payload: dict[str, Any] = {"url": SCORES_URL}
        payload["self"] = payload
        assert constraints_on_held_files(constraints=(ON_ANNEX, ON_SCORES), payload=payload) == (ON_SCORES,)

    def test_a_leaf_s_assignment_carries_the_constraints_on_its_own_file(self):
        job_metadata = _job_metadata(ON_SCORES, ON_ANNEX)
        assignment = _table_read(job_metadata=job_metadata)
        assert assignment_with_its_own_constraints(assignment=assignment).job_metadata.fetched_file_constraints == (ON_SCORES,)
        # The pipe's own metadata, which its next leaf starts from, is left as it was.
        assert assignment.job_metadata.fetched_file_constraints == (ON_SCORES, ON_ANNEX)

    def test_an_assignment_with_nothing_to_leave_out_is_returned_as_it_is(self):
        for job_metadata in (_job_metadata(), _job_metadata(ON_SCORES)):
            assignment = _table_read(job_metadata=job_metadata)
            assert assignment_with_its_own_constraints(assignment=assignment) is assignment

    def test_a_nested_assignment_that_fetches_nothing_carries_none(self):
        search = SearchAssignment(
            job_metadata=_job_metadata(ON_SCORES),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            query="best team",
            search_setting=SearchSetting(model="some-search"),
        )
        assignment = SearchObjectAssignment(output_class_name="Team", output_class_schema={}, search_assignment=search)
        sent = assignment_with_its_own_constraints(assignment=assignment)
        assert sent.search_assignment.job_metadata.fetched_file_constraints == ()
        assert sent.search_assignment.query == "best team"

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
