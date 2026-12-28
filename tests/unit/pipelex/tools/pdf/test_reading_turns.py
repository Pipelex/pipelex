"""A few PDFs are read at once, the others waiting their turn, and one caller never holds every turn."""

import asyncio

import pytest

from pipelex.tools.pdf.reading_turns import ReadingTurns


class _Readings:
    """Readings that each hold their turn until they are told to end."""

    def __init__(self, *, max_turns: int) -> None:
        self.turns = ReadingTurns(max_turns=max_turns)
        self.started: list[str] = []
        self._ends: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    async def _read(self, *, name: str, caller_id: str | None) -> None:
        async with self.turns.turn(caller_id=caller_id):
            self.started.append(name)
            await self._ends[name].wait()

    async def ask(self, name: str, *, caller_id: str | None) -> None:
        self._ends[name] = asyncio.Event()
        self.tasks[name] = asyncio.create_task(self._read(name=name, caller_id=caller_id))
        await self.settle()

    async def end(self, name: str) -> None:
        self._ends[name].set()
        await self.tasks[name]
        await self.settle()

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)


@pytest.mark.asyncio(loop_scope="class")
class TestReadingTurns:
    async def test_a_reading_waits_for_a_turn_in_the_order_it_was_asked_for(self):
        readings = _Readings(max_turns=2)
        for name in ("first", "second", "third", "fourth"):
            await readings.ask(name, caller_id=None)
        assert readings.started == ["first", "second"]

        await readings.end("second")
        assert readings.started == ["first", "second", "third"]
        for name in ("first", "third", "fourth"):
            await readings.end(name)
        assert readings.started == ["first", "second", "third", "fourth"]

    async def test_a_caller_leaves_one_turn_to_the_others(self):
        readings = _Readings(max_turns=3)
        for name in ("a1", "a2", "a3"):
            await readings.ask(name, caller_id="a")
        await readings.ask("b1", caller_id="b")
        assert readings.started == ["a1", "a2", "b1"]

        await readings.end("b1")
        assert readings.started == ["a1", "a2", "b1"]
        await readings.end("a1")
        assert readings.started == ["a1", "a2", "b1", "a3"]
        for name in ("a2", "a3"):
            await readings.end(name)

    async def test_a_reading_given_up_gives_its_turn_or_its_place_back(self):
        readings = _Readings(max_turns=1)
        for name in ("held", "given-up", "next"):
            await readings.ask(name, caller_id="a")

        for name in ("given-up", "held"):
            readings.tasks[name].cancel()
            with pytest.raises(asyncio.CancelledError):
                await readings.tasks[name]
        await readings.settle()

        assert readings.started == ["held", "next"]
        await readings.end("next")

    async def test_two_event_loops_share_the_turns(self):
        turns = ReadingTurns(max_turns=1)
        events: list[str] = []

        async def read(*, name: str) -> None:
            async with turns.turn(caller_id=None):
                events.append(f"{name} starts")
                await asyncio.sleep(0.02)
                events.append(f"{name} ends")

        await asyncio.gather(*(asyncio.to_thread(asyncio.run, read(name=name)) for name in ("one", "two")))

        assert [event.split()[1] for event in events] == ["starts", "ends", "starts", "ends"]

    async def test_a_turn_given_back_early_is_given_back_once(self):
        readings = _Readings(max_turns=1)
        async with readings.turns.turn(caller_id=None) as held:
            with held.given_back_after(seconds=0):
                await readings.ask("second", caller_id=None)
            assert readings.started == ["second"]

        await readings.ask("third", caller_id=None)
        assert readings.started == ["second"]
        await readings.end("second")
        assert readings.started == ["second", "third"]
        await readings.end("third")
