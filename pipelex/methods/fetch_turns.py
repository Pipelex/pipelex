"""The turns the fetches on a miss of one process take, a few running at once, shared out between their callers.

A fetch asks for a turn, waits until it is given one, and ends it. When a turn frees, it goes to the waiting caller with the
fewest fetches running, among equals to the one given a turn the longest ago, and then to the one that asked first: a caller
with many fetches waiting takes its turns between those of the others, never all of them first. Nothing is refused here: how many a caller has running or waiting is
stated on each turn, for the work policy to be asked about.
"""

import asyncio
import threading
from collections import Counter
from concurrent.futures import Future, wait


class FetchTurn:
    """One fetch's turn: asked for, then given or not, then ended.

    Attributes:
        caller_id: The caller the fetch is made for, None when the host stated none.
        caller_fetch_count: How many fetches the caller had running or waiting when this one was asked for, it included.
    """

    def __init__(self, *, caller_id: str | None, caller_fetch_count: int) -> None:
        self.caller_id = caller_id
        self.caller_fetch_count = caller_fetch_count
        # Done once the turn is given. Never cancelled: a turn is given up by ending it.
        self._given: Future[None] = Future()

    @property
    def is_given(self) -> bool:
        return self._given.done()

    def give(self) -> None:
        self._given.set_result(None)

    def wait(self, *, timeout_seconds: float) -> bool:
        """Block the calling thread until the turn is given, `timeout_seconds` at most; whether it was given."""
        wait([self._given], timeout=timeout_seconds)
        return self.is_given

    async def wait_async(self, *, timeout_seconds: float) -> bool:
        """`wait` for a coroutine: the event loop goes on meanwhile."""
        await asyncio.wait({asyncio.wrap_future(self._given)}, timeout=timeout_seconds)
        return self.is_given


class FetchTurns:
    """The turns of the process, at most `max_running` given at once."""

    def __init__(self, *, max_running: int) -> None:
        self.max_running = max_running
        self._lock = threading.Lock()
        self._running: list[FetchTurn] = []
        # In the order they were asked for.
        self._waiting: list[FetchTurn] = []
        self._given_count = 0
        # For each caller with a fetch running or waiting, which turn of the process, counted from 1, it was last given.
        self._last_given: dict[str | None, int] = {}

    def ask(self, *, caller_id: str | None) -> FetchTurn:
        """Ask for a turn, given at once when one is free. Whoever asks ends it, whether or not it was given."""
        with self._lock:
            caller_fetch_count = 1 + sum(turn.caller_id == caller_id for turn in (*self._running, *self._waiting))
            turn = FetchTurn(caller_id=caller_id, caller_fetch_count=caller_fetch_count)
            self._waiting.append(turn)
            self._give_free_turns()
        return turn

    def end(self, *, turn: FetchTurn) -> None:
        """End a turn, or stop waiting for it, and give the turn it frees to the next fetch."""
        with self._lock:
            if turn in self._running:
                self._running.remove(turn)
            elif turn in self._waiting:
                self._waiting.remove(turn)
            self._give_free_turns()
            present_callers = {turn.caller_id for turn in (*self._running, *self._waiting)}
            self._last_given = {caller_id: given for caller_id, given in self._last_given.items() if caller_id in present_callers}

    def _give_free_turns(self) -> None:
        while self._waiting and len(self._running) < self.max_running:
            running_counts = Counter(turn.caller_id for turn in self._running)
            # `min` keeps the first of equals, which asked first.
            next_turn = min(self._waiting, key=lambda turn: (running_counts[turn.caller_id], self._last_given.get(turn.caller_id, 0)))
            self._given_count += 1
            self._last_given[next_turn.caller_id] = self._given_count
            self._waiting.remove(next_turn)
            self._running.append(next_turn)
            next_turn.give()
