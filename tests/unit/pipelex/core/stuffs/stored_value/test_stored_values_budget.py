import json
import string
import threading
from typing import Any

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from pydantic import ValidationError
from pytest_mock import MockerFixture

from pipelex.core.stuffs.exceptions import StoredValuesBudgetError
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_loader import StoredValuesBudget, count_json_values, load_stored_values
from pipelex.core.stuffs.stored_value_walker import find_unloaded_stored_values
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri.exceptions import UriReadRefusedError, UriTextTooLargeError
from tests.unit.pipelex.core.stuffs.stored_value.cases import FOREIGN_URL, JSON_KEY, JSON_URL, READ_SCOPE, STORED_JSON_OBJ, TEXT_KEY, TEXT_URL
from tests.unit.pipelex.tools.misc.served_response import served_response

AMPLE = 1_000_000
STORED_JSON = json.dumps(STORED_JSON_OBJ, ensure_ascii=False)
# The object, its title, its list, the list's three numbers, its nested object and that object's text.
NB_JSON_VALUES = 8


def _storage(**texts_by_name: str) -> InMemoryStorageProvider:
    storage = InMemoryStorageProvider()
    for name, text in texts_by_name.items():
        storage.root[f"{READ_SCOPE}/{name}.txt"] = text.encode("utf-8")
    storage.root[TEXT_KEY] = b"0123456789"
    storage.root[JSON_KEY] = STORED_JSON.encode("utf-8")
    return storage


async def _load(*, roots: dict[str, Any], storage: InMemoryStorageProvider, max_bytes: int = AMPLE, max_json_values: int = AMPLE) -> None:
    await load_stored_values(
        stored_values=find_unloaded_stored_values(roots=roots),
        read_scope=READ_SCOPE,
        storage_provider=storage,
        budget=StoredValuesBudget(max_bytes=max_bytes, max_json_values=max_json_values),
    )


@pytest.mark.asyncio(loop_scope="class")
class TestStoredValuesBudget:
    @pytest.mark.parametrize("stated_size", [None, 4, 5, 6])
    async def test_values_within_the_budget_load_whatever_size_their_references_state(self, stated_size: int | None):
        """The budget counts the bytes read, so a reference stating another size, or none, changes nothing."""
        storage = _storage(first="aaaaa", second="bbbbb")
        roots = {name: TextContent(url=f"pipelex-storage://{READ_SCOPE}/{name}.txt", size=stated_size) for name in ("first", "second")}

        await _load(roots=roots, storage=storage, max_bytes=10)

        assert [content.require_text() for content in roots.values()] == ["aaaaa", "bbbbb"]

    @pytest.mark.parametrize("stated_size", [None, 4, 5, 6])
    async def test_values_past_the_budget_together_are_refused(self, stated_size: int | None):
        storage = _storage(first="aaaaa", second="bbbbb")
        roots = {name: TextContent(url=f"pipelex-storage://{READ_SCOPE}/{name}.txt", size=stated_size) for name in ("first", "second")}

        with pytest.raises(StoredValuesBudgetError) as exc_info:
            await _load(roots=roots, storage=storage, max_bytes=9)

        assert exc_info.value.own_error_code == CoreCode.INPUT_TOO_LARGE
        assert exc_info.value.unit == "bytes"
        assert exc_info.value.problem_params() == {"input": exc_info.value.input_name, "limit": 9, "size": 10, "unit": InputTooLargeUnit.BYTES}
        assert exc_info.value.input_name in roots

    @pytest.mark.parametrize(("max_bytes", "is_loaded"), [(20, True), (19, False)])
    async def test_values_naming_one_url_share_its_read_and_count_each(self, mocker: MockerFixture, max_bytes: int, is_loaded: bool):
        """Each value is held inline in what the caller hands over, so each counts, though the text is read once."""
        storage = _storage()
        load_spy = mocker.spy(InMemoryStorageProvider, "load_with_metadata")
        roots = {"first": TextContent(url=TEXT_URL), "second": TextContent(url=TEXT_URL)}

        if is_loaded:
            await _load(roots=roots, storage=storage, max_bytes=max_bytes)
            assert [content.require_text() for content in roots.values()] == [string.digits, string.digits]
            assert load_spy.call_count == 1
        else:
            with pytest.raises(StoredValuesBudgetError):
                await _load(roots=roots, storage=storage, max_bytes=max_bytes)

    @pytest.mark.parametrize(("nb_contents", "max_json_values", "is_loaded"), [(1, 8, True), (1, 7, False), (2, 16, True), (2, 15, False)])
    async def test_the_values_of_a_json_are_counted_before_it_is_parsed(
        self, mocker: MockerFixture, nb_contents: int, max_json_values: int, is_loaded: bool
    ):
        parse_spy = mocker.spy(JSONContent, "accept_loaded_text")
        roots = {f"data_{index_content}": JSONContent(url=JSON_URL) for index_content in range(nb_contents)}

        if is_loaded:
            await _load(roots=roots, storage=_storage(), max_json_values=max_json_values)
            assert all(content.require_json_obj() == STORED_JSON_OBJ for content in roots.values())
        else:
            with pytest.raises(StoredValuesBudgetError) as exc_info:
                await _load(roots=roots, storage=_storage(), max_json_values=max_json_values)
            parse_spy.assert_not_called()
            assert exc_info.value.unit == "values"
            assert exc_info.value.limit == max_json_values
            # The registry lists no unit for a count of values, so the sentence gives the numbers alone.
            detail = exc_info.value.to_problem(view=ProblemView.CALLER).detail
            assert detail == f"The input 'data_0' reaches {exc_info.value.size}, past the limit of {max_json_values}."

    async def test_a_web_address_is_fetched_once_whatever_size_its_reference_states(self, mocker: MockerFixture):
        """An address may answer only once, so a reference stating too small a size costs no second request."""
        nb_requests = 0

        def serve(_request: httpx.Request) -> httpx.Response:
            nonlocal nb_requests
            nb_requests += 1
            return served_response(content=b"0123456789", headers={"Content-Type": "text/plain"})

        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=httpx.MockTransport(serve))
        content = TextContent(url="https://example.com/note.txt", size=4)

        await _load(roots={"note": content}, storage=_storage(), max_bytes=10)

        assert content.require_text() == string.digits
        assert nb_requests == 1

    @pytest.mark.parametrize("limits", [{"max_bytes": -1, "max_json_values": 1}, {"max_bytes": 1, "max_json_values": -1}])
    async def test_a_negative_budget_is_refused(self, limits: dict[str, int]):
        with pytest.raises(ValidationError):
            StoredValuesBudget(**limits)

    async def test_a_json_is_parsed_off_the_event_loop(self, mocker: MockerFixture):
        parsing_threads: list[int] = []
        accept_loaded_text = JSONContent.accept_loaded_text

        def record_thread(content: JSONContent, *, text: str) -> None:
            parsing_threads.append(threading.get_ident())
            accept_loaded_text(content, text=text)

        mocker.patch.object(JSONContent, "accept_loaded_text", autospec=True, side_effect=record_thread)
        content = JSONContent(url=JSON_URL)

        await _load(roots={"data": content}, storage=_storage())

        assert content.require_json_obj() == STORED_JSON_OBJ
        assert len(parsing_threads) == 1
        assert parsing_threads != [threading.get_ident()]

    async def test_the_runtime_s_own_refusals_stay_under_a_budget(self, mocker: MockerFixture):
        """The read scope and the read cap apply as without a budget, each refusal its own error."""
        with pytest.raises(UriReadRefusedError):
            await _load(roots={"note": TextContent(url=FOREIGN_URL)}, storage=_storage())

        mocker.patch("pipelex.tools.uri.uri_text.fetch_max_bytes", return_value=9)
        mocker.patch("pipelex.core.stuffs.stored_value_loader.fetch_max_bytes", return_value=9)
        with pytest.raises(UriTextTooLargeError) as exc_info:
            await _load(roots={"note": TextContent(url=TEXT_URL)}, storage=_storage())
        assert exc_info.value.limit == 9


class TestJsonValueCount:
    @pytest.mark.parametrize(
        ("topic", "text", "nb_values"),
        [
            ("an object, a list and their scalars", STORED_JSON, NB_JSON_VALUES),
            ("empty containers", '{"a": {}, "b": [], "c": [[], {}]}', 6),
            ("every kind of scalar", '[1, -2.5e+3, true, false, null, "x", ""]', 8),
            ("keys and texts holding quotes, backslashes and JSON", r'{"a\"b" : "c:\\", "[1,2]": "{\"k\": [1, 2]}"}', 3),
            ("a key set apart from its colon", '{"a"  \n : "b"}', 2),
            ("a text never closed", r'["a\"b\"c', 2),
            ("nothing", "", 0),
        ],
    )
    def test_every_value_counts_once_and_no_key_does(self, topic: str, text: str, nb_values: int):
        assert count_json_values(text=text, limit=AMPLE) == nb_values, topic

    @pytest.mark.parametrize("text", ["[" + "1," * 100 + "1]", "{" + '"a":' * 100 + "1}"])
    def test_the_count_stops_past_the_limit(self, text: str):
        assert count_json_values(text=text, limit=10) == 11
