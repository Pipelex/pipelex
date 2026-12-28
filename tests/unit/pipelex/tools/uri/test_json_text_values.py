"""The question asked before a stored JSON text is parsed: how many values the run's parsed trees hold."""

import json

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_loader import load_stored_value
from pipelex.kernel.stored_value_ops import load_stored_values_through_leaf
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri import json_text_values
from pipelex.tools.uri.json_text_values import ask_to_parse_json
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_text import load_texts_from_any_uris
from pipelex.tools.uri.url_text_budget import scoped_run_url_text_budget
from tests.helpers.recording_work_policy import recording_work_policy

_KEY = "org_abc/uploads/payload/value.json"
_URL = f"pipelex-storage://{_KEY}"
_PLACE = WorkPlace.STORED_JSON_PARSE
# The object, its list and the three numbers: the key does not count.
_TEXT = '{"scores": [1, 2, 3]}'
_NB_VALUES = 5


def _storage() -> InMemoryStorageProvider:
    storage = InMemoryStorageProvider()
    storage.root[_KEY] = _TEXT.encode("utf-8")
    return storage


@pytest.mark.asyncio(loop_scope="class")
class TestJsonTextValues:
    async def test_each_parsed_value_adds_to_what_the_run_parsed(self) -> None:
        with recording_work_policy() as policy, scoped_run_url_text_budget():
            for _ in range(2):
                content = JSONContent(url=_URL)
                await load_stored_value(content, read_scope=None, position="the payload", storage_provider=_storage())
                assert content.require_json_obj() == {"scores": [1, 2, 3]}

        amounts = policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES)
        assert amounts[-1] == 2 * _NB_VALUES
        assert sorted(set(amounts)) == [_NB_VALUES, 2 * _NB_VALUES]

    async def test_a_refused_text_is_never_parsed(self, mocker: MockerFixture) -> None:
        parse_spy = mocker.spy(JSONContent, "accept_loaded_text")
        content = JSONContent(url=_URL)

        with recording_work_policy(limits={_PLACE: _NB_VALUES - 1}), pytest.raises(WorkRefusedError):
            await load_stored_value(content, read_scope=None, position="the payload", storage_provider=_storage())

        parse_spy.assert_not_called()
        assert not content.is_loaded

    async def test_a_text_past_the_limit_is_refused_before_it_is_counted_to_its_end(self, mocker: MockerFixture) -> None:
        mocker.patch.object(json_text_values, "_VALUES_BETWEEN_QUESTIONS", new=10)
        text = json.dumps({"scores": list(range(1_000))})

        with recording_work_policy(limits={_PLACE: 15}) as policy, pytest.raises(WorkRefusedError):
            await ask_to_parse_json(text=text, tree_count=1, tally=None)

        assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES) == [10, 20]

    async def test_nothing_is_counted_when_no_plugin_answers(self, mocker: MockerFixture) -> None:
        count_spy = mocker.patch.object(json_text_values, "_count_values_asking")

        await ask_to_parse_json(text=_TEXT, tree_count=1, tally=None)

        count_spy.assert_not_called()

    async def test_the_leaf_asks_for_every_value_that_will_parse_the_text(self, mocker: MockerFixture, job_metadata: JobMetadata) -> None:
        """The reader may be workflow code, which cannot ask, so the reference tells the leaf how many values parse its text."""
        content_generator = mocker.MagicMock()
        content_generator.load_stored_texts = mocker.AsyncMock(return_value=[_TEXT])
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        roots = {"first": JSONContent(url=_URL), "second": JSONContent(url=_URL)}

        with recording_work_policy() as policy:
            await load_stored_values_through_leaf(
                roots=roots, read_paths=None, job_metadata=job_metadata, cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE)
            )
            (uri_reference,) = content_generator.load_stored_texts.call_args.kwargs["uri_references"]
            assert isinstance(uri_reference, UriReference)
            assert uri_reference.json_tree_count == 2
            assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES) == []

            await load_texts_from_any_uris(uri_references=[uri_reference], read_scope=None, storage_provider=_storage())

        assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES)[-1] == 2 * _NB_VALUES

    async def test_a_leaf_run_with_no_pipe_around_it_names_the_run_s_caller(self, job_metadata: JobMetadata) -> None:
        content_generator = ContentGenerator(generated_content_factory=GeneratedContentFactory(storage_provider=_storage()))

        with recording_work_policy() as policy:
            await content_generator.load_stored_texts(
                job_metadata=job_metadata,
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                uri_references=[UriReference(uri=_URL, position="the payload", json_tree_count=1)],
            )

        assert policy.requests
        expected = CallerIdentity.make_from_run_metadata(run_metadata=job_metadata.run_metadata)
        assert all(request.caller_identity == expected for request in policy.requests)

    async def test_a_text_no_value_parses_is_not_counted(self) -> None:
        with recording_work_policy() as policy:
            texts = await load_texts_from_any_uris(
                uri_references=[UriReference(uri=_URL, position="the note")], read_scope=None, storage_provider=_storage()
            )

        assert texts == [_TEXT]
        assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES) == []
