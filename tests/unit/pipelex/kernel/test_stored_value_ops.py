import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.stuffs.exceptions import StoredValueUnreadableError
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.kernel.stored_value_ops import load_stored_values_through_leaf
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri.exceptions import UriTextRunBudgetError
from pipelex.tools.uri.url_text_budget import scoped_run_url_text_budget

STORED_JSON_URL = "pipelex-storage://org_abc/uploads/payload/value.json"


@pytest.mark.asyncio(loop_scope="class")
class TestStoredValueOps:
    async def test_a_json_value_the_leaf_read_that_is_no_object_is_refused_naming_its_input(
        self, mocker: MockerFixture, job_metadata: JobMetadata
    ) -> None:
        """The leaf returns the stored text, and the refusal to read it as a JSON object names the input, as a load in this process does."""
        content_generator = mocker.MagicMock()
        content_generator.load_stored_texts = mocker.AsyncMock(return_value=["[1, 2, 3]"])
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)

        with pytest.raises(StoredValueUnreadableError) as exc_info:
            await load_stored_values_through_leaf(
                roots={"payload": JSONContent(url=STORED_JSON_URL)},
                read_paths=None,
                job_metadata=job_metadata,
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            )

        assert exc_info.value.input_name == "payload"
        assert exc_info.value.problem_params()["input"] == "payload"
        assert exc_info.value.file_type == "json"

    async def test_each_json_value_the_leaf_read_counts_its_parsed_text_against_the_run_total(
        self, mocker: MockerFixture, job_metadata: JobMetadata
    ) -> None:
        """Inside a run's scope, each JSON value parsing a text the leaf returned counts the text's bytes before it parses."""
        stored_text = '{"title": "A document"}'
        content_generator = mocker.MagicMock()
        content_generator.load_stored_texts = mocker.AsyncMock(return_value=[stored_text, stored_text])
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        mocker.patch("pipelex.tools.uri.uri_text.run_url_text_max_bytes", return_value=len(stored_text))
        roots = {"first": JSONContent(url=STORED_JSON_URL), "second": JSONContent(url=STORED_JSON_URL)}

        with scoped_run_url_text_budget(), pytest.raises(UriTextRunBudgetError) as exc_info:
            await load_stored_values_through_leaf(
                roots=roots, read_paths=None, job_metadata=job_metadata, cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE)
            )

        assert exc_info.value.input_name == "second"
        assert roots["first"].require_json_obj() == {"title": "A document"}
        assert not roots["second"].is_loaded
