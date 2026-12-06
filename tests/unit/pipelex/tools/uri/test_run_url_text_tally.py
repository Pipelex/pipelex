import asyncio

import pytest

from pipelex.tools.uri.url_text_budget import RunUrlTextTally


@pytest.mark.asyncio(loop_scope="class")
class TestRunUrlTextTally:
    async def test_a_read_is_limited_by_what_the_run_has_loaded(self) -> None:
        tally = RunUrlTextTally()
        assert tally.limit(cap=60, budget=100) == 60
        assert tally.count(size=70, budget=100)

        assert tally.limit(cap=60, budget=100) == 30
        assert tally.loaded == 70

    async def test_a_text_past_the_budget_is_not_counted(self) -> None:
        tally = RunUrlTextTally()
        assert tally.count(size=10, budget=10)

        assert not tally.count(size=1, budget=10)
        assert tally.loaded == 10
        assert tally.limit(cap=60, budget=10) == 0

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
