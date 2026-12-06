import asyncio

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.tools.misc.exceptions import RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri import uri_text as uri_text_module
from pipelex.tools.uri.exceptions import UriTextNotUtf8Error, UriTextRunBudgetError, UriTextTooLargeError
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_text import load_text_from_any_uri, load_texts_from_any_uris
from pipelex.tools.uri.url_text_budget import get_scoped_run_url_text_tally, scoped_run_url_text_budget

READ_SCOPE = "org_abc"
PAGE_KEY = "org_abc/mt_1/run_9/generated/0123abcd/page.txt"
OTHER_KEY = "org_abc/mt_1/run_9/generated/4567cdef/other.txt"


def _storage(*, page_text: str, other_text: str = "") -> InMemoryStorageProvider:
    storage = InMemoryStorageProvider()
    storage.root[PAGE_KEY] = page_text.encode("utf-8")
    storage.root[OTHER_KEY] = other_text.encode("utf-8")
    return storage


def _references(*, key: str, count: int) -> list[UriReference]:
    return [UriReference(uri=f"pipelex-storage://{key}", position=f"page {index_page}", input_name="pages") for index_page in range(count)]


def _limits(mocker: MockerFixture, *, read_cap: int, run_budget: int) -> None:
    mocker.patch.object(uri_text_module, "fetch_max_bytes", return_value=read_cap)
    mocker.patch.object(uri_text_module, "run_url_text_max_bytes", return_value=run_budget)


@pytest.mark.asyncio(loop_scope="class")
class TestRunUrlTextBudget:
    async def test_references_to_one_url_are_read_once_and_share_the_text(self, mocker: MockerFixture) -> None:
        _limits(mocker, read_cap=100, run_budget=1000)
        read_spy = mocker.spy(uri_text_module, "load_bytes_from_any_uri")

        texts = await load_texts_from_any_uris(
            uri_references=_references(key=PAGE_KEY, count=5), read_scope=READ_SCOPE, storage_provider=_storage(page_text="one page")
        )

        assert texts == ["one page"] * 5
        assert read_spy.call_count == 1

    async def test_references_past_the_run_budget_are_refused_as_too_large(self, mocker: MockerFixture) -> None:
        _limits(mocker, read_cap=100, run_budget=15)
        uri_references = _references(key=PAGE_KEY, count=1) + _references(key=OTHER_KEY, count=1)

        with pytest.raises(UriTextRunBudgetError) as exc_info:
            await load_texts_from_any_uris(
                uri_references=uri_references, read_scope=READ_SCOPE, storage_provider=_storage(page_text="ten bytes!", other_text="ten bytes!")
            )

        assert exc_info.value.error_code == CoreCode.INPUT_TOO_LARGE
        assert exc_info.value.limit == 15
        assert exc_info.value.size > 15
        assert exc_info.value.input_name == "pages"
        user_action = exc_info.value.user_action
        assert user_action is not None
        assert "max_run_url_text_bytes" in user_action.detail

    async def test_a_text_past_the_read_cap_keeps_its_own_refusal(self, mocker: MockerFixture) -> None:
        _limits(mocker, read_cap=5, run_budget=1000)

        with pytest.raises(UriTextTooLargeError) as exc_info:
            await load_texts_from_any_uris(
                uri_references=_references(key=PAGE_KEY, count=1), read_scope=READ_SCOPE, storage_provider=_storage(page_text="ten bytes!")
            )

        assert not isinstance(exc_info.value, UriTextRunBudgetError)
        assert exc_info.value.limit == 5

    async def test_a_text_past_the_read_cap_is_refused_by_the_cap_when_the_run_has_less_left(self, mocker: MockerFixture) -> None:
        """A text the read cap refuses on its own is refused by the cap, whatever the run had left, so its advice holds."""
        _limits(mocker, read_cap=20, run_budget=25)
        storage = _storage(page_text="ten bytes!", other_text="thirty bytes, past the cap!!!!")

        with scoped_run_url_text_budget():
            await load_texts_from_any_uris(uri_references=_references(key=PAGE_KEY, count=1), read_scope=READ_SCOPE, storage_provider=storage)
            with pytest.raises(UriTextTooLargeError) as exc_info:
                await load_texts_from_any_uris(uri_references=_references(key=OTHER_KEY, count=1), read_scope=READ_SCOPE, storage_provider=storage)

        assert not isinstance(exc_info.value, UriTextRunBudgetError)
        assert exc_info.value.limit == 20

    async def test_the_loads_of_one_run_share_its_budget(self, mocker: MockerFixture) -> None:
        _limits(mocker, read_cap=100, run_budget=15)
        storage = _storage(page_text="ten bytes!", other_text="ten bytes!")

        with scoped_run_url_text_budget() as tally:
            await load_texts_from_any_uris(uri_references=_references(key=PAGE_KEY, count=1), read_scope=READ_SCOPE, storage_provider=storage)
            with pytest.raises(UriTextRunBudgetError):
                await load_text_from_any_uri(f"pipelex-storage://{OTHER_KEY}", read_scope=READ_SCOPE, position="a page", storage_provider=storage)

        assert tally.loaded == 10

    async def test_outside_a_run_each_call_has_a_budget_of_its_own(self, mocker: MockerFixture) -> None:
        _limits(mocker, read_cap=100, run_budget=15)
        storage = _storage(page_text="ten bytes!")

        for _ in range(3):
            texts = await load_texts_from_any_uris(uri_references=_references(key=PAGE_KEY, count=1), read_scope=READ_SCOPE, storage_provider=storage)
            assert texts == ["ten bytes!"]
        assert get_scoped_run_url_text_tally() is None

    async def test_a_nested_scope_joins_the_open_tally(self) -> None:
        with scoped_run_url_text_budget() as outer_tally, scoped_run_url_text_budget() as inner_tally:
            assert inner_tally is outer_tally
            assert get_scoped_run_url_text_tally() is outer_tally

    async def test_branches_reading_one_url_share_one_read_and_count_it_once(self, mocker: MockerFixture) -> None:
        """Branches of one run, each in its own copy of the context, share the run's read of a URL and its text."""
        _limits(mocker, read_cap=100, run_budget=25)
        storage = _storage(page_text="ten bytes!", other_text="ten bytes!")
        read_spy = mocker.spy(uri_text_module, "load_bytes_from_any_uri")

        async def branch(*, key: str) -> list[str]:
            return await load_texts_from_any_uris(uri_references=_references(key=key, count=1), read_scope=READ_SCOPE, storage_provider=storage)

        with scoped_run_url_text_budget() as tally:
            outcomes = await asyncio.gather(branch(key=PAGE_KEY), branch(key=OTHER_KEY), branch(key=PAGE_KEY), branch(key=PAGE_KEY))

        assert outcomes == [["ten bytes!"]] * 4
        assert read_spy.call_count == 2
        assert tally.loaded == 20

    async def test_concurrent_branches_load_within_one_budget(self, mocker: MockerFixture) -> None:
        """Reads running at once each read within what the run has left, and the one that would pass the budget is refused."""
        _limits(mocker, read_cap=100, run_budget=15)
        storage = _storage(page_text="ten bytes!", other_text="ten bytes!")

        async def branch(*, key: str) -> list[str]:
            return await load_texts_from_any_uris(uri_references=_references(key=key, count=1), read_scope=READ_SCOPE, storage_provider=storage)

        with scoped_run_url_text_budget() as tally:
            outcomes = await asyncio.gather(branch(key=PAGE_KEY), branch(key=OTHER_KEY), return_exceptions=True)

        refusals = [outcome for outcome in outcomes if isinstance(outcome, UriTextRunBudgetError)]
        assert len(refusals) == 1
        assert tally.loaded == 10

    async def test_a_shared_refusal_names_each_caller_s_own_input(self) -> None:
        """Two inputs naming one URL whose bytes are not UTF-8 share its read, and each refusal names its own input."""
        storage = InMemoryStorageProvider()
        storage.root[PAGE_KEY] = b"\xff\xfe not utf-8"
        uri = f"pipelex-storage://{PAGE_KEY}"

        with scoped_run_url_text_budget():
            refusals = await asyncio.gather(
                load_text_from_any_uri(uri, read_scope=READ_SCOPE, position="the input 'first'", storage_provider=storage, input_name="first"),
                load_text_from_any_uri(uri, read_scope=READ_SCOPE, position="the input 'second'", storage_provider=storage, input_name="second"),
                return_exceptions=True,
            )

        assert [type(refusal) for refusal in refusals] == [UriTextNotUtf8Error, UriTextNotUtf8Error]
        assert [refusal.input_name for refusal in refusals if isinstance(refusal, UriTextNotUtf8Error)] == ["first", "second"]
        assert "'second'" in str(refusals[1])

    async def test_a_remote_text_past_the_read_cap_keeps_the_fetch_s_refusal(self, mocker: MockerFixture) -> None:
        """A body whose decoded size passes the read cap is the fetch's refusal, never its own cause, whatever the run had left."""
        _limits(mocker, read_cap=20, run_budget=25)
        storage = _storage(page_text="ten bytes!")
        fetch_refusal = RemoteFileTooLargeError("too large", limit=15, size=40, bound=RemoteFileSizeBound.DECODED)

        with scoped_run_url_text_budget():
            await load_texts_from_any_uris(uri_references=_references(key=PAGE_KEY, count=1), read_scope=READ_SCOPE, storage_provider=storage)
            mocker.patch.object(uri_text_module, "load_bytes_from_any_uri", side_effect=fetch_refusal)
            with pytest.raises(RemoteFileTooLargeError) as exc_info:
                await load_text_from_any_uri("https://files.example/page.txt", read_scope=None, position="a page")

        assert exc_info.value is fetch_refusal
        assert exc_info.value.__cause__ is not exc_info.value
