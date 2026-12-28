import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.inputs.input_contract_check import InputContractVerdict
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.exceptions import StoredValueUnreadableError
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.stored_value_ops import check_input_contracts_through_leaf, load_stored_values_through_leaf
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri.exceptions import UriTextRunBudgetError
from pipelex.tools.uri.url_text_budget import scoped_run_url_text_budget

STORED_JSON_URL = "pipelex-storage://org_abc/uploads/payload/value.json"
STORED_NOTE_URL = "pipelex-storage://org_abc/uploads/notes/note.txt"
STORED_BRIEF_URL = "pipelex-storage://org_abc/uploads/notes/brief.txt"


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
        content_generator.load_stored_texts = mocker.AsyncMock(return_value=[stored_text])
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

    async def test_values_naming_one_url_ask_for_its_text_once_and_all_keep_it(self, mocker: MockerFixture, job_metadata: JobMetadata) -> None:
        """The leaf answers each text once, whatever number of values name its URL, and the reference names the first of them."""
        content_generator = mocker.MagicMock()
        content_generator.load_stored_texts = mocker.AsyncMock(return_value=["A note.", "A brief."])
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        notes = [TextContent(url=url) for url in (STORED_NOTE_URL, STORED_BRIEF_URL, STORED_NOTE_URL, STORED_NOTE_URL)]
        summary = TextContent(url=STORED_BRIEF_URL)

        nb_loaded = await load_stored_values_through_leaf(
            roots={"notes": ListContent(items=notes), "summary": summary},
            read_paths=None,
            job_metadata=job_metadata,
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
        )

        assert nb_loaded == 5
        assert [note.require_text() for note in notes] == ["A note.", "A brief.", "A note.", "A note."]
        assert summary.require_text() == "A brief."
        assert content_generator.load_stored_texts.await_args is not None
        uri_references = content_generator.load_stored_texts.await_args.kwargs["uri_references"]
        assert [(uri_reference.uri, uri_reference.input_name) for uri_reference in uri_references] == [
            (STORED_NOTE_URL, "notes"),
            (STORED_BRIEF_URL, "notes"),
        ]
        assert uri_references[0].position != uri_references[1].position

    async def test_the_input_check_asks_for_each_stored_text_once(self, mocker: MockerFixture, job_metadata: JobMetadata) -> None:
        content_generator = mocker.MagicMock()
        content_generator.check_input_contracts = mocker.AsyncMock(return_value=InputContractVerdict(texts=["A note."]))
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        notes = [TextContent(url=STORED_NOTE_URL) for _ in range(3)]

        contract_break = await check_input_contracts_through_leaf(
            roots={"notes": ListContent(items=notes)},
            constrained_specs={"notes": StuffSpec(concept=ConceptFactory.make_native_concept(NativeConceptCode.TEXT))},
            job_metadata=job_metadata,
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
        )

        assert contract_break is None
        assert content_generator.check_input_contracts.await_args is not None
        input_contract_check = content_generator.check_input_contracts.await_args.kwargs["input_contract_check"]
        assert [uri_reference.uri for uri_reference in input_contract_check.uri_references] == [STORED_NOTE_URL]
        assert len(input_contract_check.slots["notes"].values) == len(notes)
        assert [note.require_text() for note in notes] == ["A note."] * len(notes)
