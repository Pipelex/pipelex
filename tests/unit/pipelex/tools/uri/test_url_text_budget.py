import asyncio

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri import uri_text as uri_text_module
from pipelex.tools.uri.exceptions import UriTextRunBudgetError, UriTextTooLargeError
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_text import load_text_from_any_uri, load_texts_from_any_uris
from pipelex.tools.uri.url_text_budget import RunUrlTextTally, get_scoped_run_url_text_tally, scoped_run_url_text_budget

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
        """Each reference keeps its own copy of the text, so a list repeating one URL counts it once per item."""
        _limits(mocker, read_cap=100, run_budget=50)

        with pytest.raises(UriTextRunBudgetError) as exc_info:
            await load_texts_from_any_uris(
                uri_references=_references(key=PAGE_KEY, count=6), read_scope=READ_SCOPE, storage_provider=_storage(page_text="ten bytes!")
            )

        assert exc_info.value.error_code == CoreCode.INPUT_TOO_LARGE
        assert exc_info.value.limit == 50
        assert exc_info.value.size > 50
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

    async def test_concurrent_branches_load_within_one_budget(self, mocker: MockerFixture) -> None:
        """Branches of one run, each in its own copy of the context, all count on the run's tally."""
        _limits(mocker, read_cap=100, run_budget=25)
        storage = _storage(page_text="ten bytes!", other_text="ten bytes!")

        async def branch(*, key: str) -> list[str]:
            return await load_texts_from_any_uris(uri_references=_references(key=key, count=1), read_scope=READ_SCOPE, storage_provider=storage)

        with scoped_run_url_text_budget() as tally:
            outcomes = await asyncio.gather(branch(key=PAGE_KEY), branch(key=OTHER_KEY), branch(key=PAGE_KEY), return_exceptions=True)

        refusals = [outcome for outcome in outcomes if isinstance(outcome, UriTextRunBudgetError)]
        assert len(refusals) == 1
        assert tally.loaded == 20


@pytest.mark.asyncio(loop_scope="class")
class TestRunUrlTextTally:
    async def test_a_read_waits_for_reads_in_flight_rather_than_reading_under_less(self) -> None:
        """Reservations in flight never shrink another read's limit: only bytes actually loaded do."""
        tally = RunUrlTextTally()
        first_limit = await tally.reserve(cap=60, budget=100)
        second = asyncio.ensure_future(tally.reserve(cap=60, budget=100))
        await asyncio.sleep(0)
        assert not second.done()

        tally.settle(reserved=first_limit, loaded=10)

        assert await second == 60
        assert tally.loaded == 10

    async def test_a_spent_budget_gives_a_zero_limit_at_once(self) -> None:
        tally = RunUrlTextTally()
        limit = await tally.reserve(cap=60, budget=10)
        tally.settle(reserved=limit, loaded=10)

        assert await tally.reserve(cap=60, budget=10) == 0

    async def test_copies_share_the_remaining_budget(self) -> None:
        tally = RunUrlTextTally()

        assert await tally.reserve(cap=60, budget=100, copies=4) == 25
