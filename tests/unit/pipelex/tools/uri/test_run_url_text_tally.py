import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from pipelex.tools.uri.url_text_budget import RunUrlTextTally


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

    async def test_callers_asking_for_one_url_at_once_share_one_read(self) -> None:
        tally = RunUrlTextTally()
        read_calls: list[str] = []
        release = asyncio.Event()

        async def read() -> str:
            read_calls.append("read")
            await release.wait()
            return "the text"

        waiters = [asyncio.ensure_future(tally.read_once(uri="u", read=read)) for _ in range(3)]
        await asyncio.sleep(0)
        release.set()

        assert await asyncio.gather(*waiters) == ["the text"] * 3
        assert await tally.read_once(uri="u", read=read) == "the text"
        assert read_calls == ["read"]

    async def test_a_failed_read_is_forgotten_and_read_again(self) -> None:
        tally = RunUrlTextTally()
        read_calls: list[str] = []

        async def read() -> str:
            await asyncio.sleep(0)
            read_calls.append("read")
            if len(read_calls) == 1:
                msg = "unreachable"
                raise RuntimeError(msg)
            return "the text"

        with pytest.raises(RuntimeError, match="unreachable"):
            await tally.read_once(uri="u", read=read)

        assert await tally.read_once(uri="u", read=read) == "the text"
        assert read_calls == ["read", "read"]

    async def test_a_cancelled_caller_leaves_the_read_to_the_others(self) -> None:
        tally = RunUrlTextTally()
        release = asyncio.Event()

        async def read() -> str:
            await release.wait()
            return "the text"

        cancelled_caller = asyncio.ensure_future(tally.read_once(uri="u", read=read))
        other_caller = asyncio.ensure_future(tally.read_once(uri="u", read=read))
        await asyncio.sleep(0)
        cancelled_caller.cancel()
        await asyncio.sleep(0)
        release.set()

        assert await other_caller == "the text"
        assert cancelled_caller.cancelled()

    async def test_the_last_caller_to_leave_cancels_the_read(self) -> None:
        tally = RunUrlTextTally()
        release = asyncio.Event()
        read_ended: list[str] = []

        async def read() -> str:
            try:
                await release.wait()
            except asyncio.CancelledError:
                read_ended.append("cancelled")
                raise
            return "the text"

        only_caller = asyncio.ensure_future(tally.read_once(uri="u", read=read))
        await asyncio.sleep(0)
        only_caller.cancel()
        for _ in range(3):
            await asyncio.sleep(0)

        assert read_ended == ["cancelled"]
        release.set()
        assert await tally.read_once(uri="u", read=read) == "the text"

    async def test_a_tally_serves_the_loop_it_was_opened_on_alone(self) -> None:
        tally = RunUrlTextTally()

        async def joined_from_another_loop() -> bool:
            await asyncio.sleep(0)
            return tally.belongs_to_running_loop()

        with ThreadPoolExecutor(max_workers=1) as other_thread:
            joined_elsewhere = other_thread.submit(asyncio.run, joined_from_another_loop()).result(timeout=5)

        assert tally.belongs_to_running_loop()
        assert not joined_elsewhere
