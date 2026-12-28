"""The turns taken by the PDFs that one process has read, so that only a few are open, and fewer pages worked on, at once."""

import asyncio
import os
import threading
from collections import Counter, deque
from collections.abc import AsyncGenerator, Callable, Generator
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from typing import NamedTuple

from pipelex.tools.misc.async_utils import loop_takes_callbacks_from_other_threads


class _AskedTurn(NamedTuple):
    caller_id: str | None
    given: "Future[None]"


class HeldTurn:
    """A turn while it is held, which may be given back before the block that holds it ends."""

    def __init__(self, *, give_back: Callable[[], None] | None) -> None:
        self._give_back = give_back

    def give_back(self) -> None:
        """Give the turn back, once: the calls after the first do nothing."""
        give_back, self._give_back = self._give_back, None
        if give_back is not None:
            give_back()

    @contextmanager
    def given_back_after(self, *, seconds: float) -> Generator[None, None, None]:
        """Give the turn back, for good, if the block lasts longer than that."""
        if self._give_back is None:
            yield
            return
        timer = asyncio.get_running_loop().call_later(seconds, self.give_back)
        try:
            yield
        finally:
            timer.cancel()


class ReadingTurns:
    """At most `max_turns` turns held at once, one of them always left to other callers by a caller who is known.

    Turns are given in the order they are asked for, but for those of a caller who holds all it may, which are passed over
    meanwhile. They may be asked for from several event loops. On one that takes no callbacks from other threads, such as the
    deterministic loop that runs Temporal workflow code, blocking calls run inline, one after the other, and no turn is taken:
    waiting for one could hold up the very reading that is to give it back.
    """

    def __init__(self, *, max_turns: int) -> None:
        self.max_turns = max_turns
        self._forget_turns()
        if hasattr(os, "register_at_fork"):
            # A forked process reads none of the documents its parent does.
            os.register_at_fork(after_in_child=self._forget_turns)

    def _forget_turns(self) -> None:
        self._lock = threading.Lock()
        self._nb_held = 0
        self._caller_turn_counts: Counter[str] = Counter()
        self._waiting: deque[_AskedTurn] = deque()

    @asynccontextmanager
    async def turn(self, *, caller_id: str | None) -> AsyncGenerator[HeldTurn, None]:
        """Hold a turn for the block, waiting for it first."""
        if not loop_takes_callbacks_from_other_threads(loop=asyncio.get_running_loop()):
            yield HeldTurn(give_back=None)
            return
        asked = _AskedTurn(caller_id=caller_id, given=Future())
        with self._lock:
            self._waiting.append(asked)
        self._give_turns()
        held = HeldTurn(give_back=partial(self._give_back, asked=asked))
        try:
            await asyncio.wrap_future(asked.given)
            yield held
        finally:
            held.give_back()

    def _may_hold_one_more(self, *, caller_id: str | None) -> bool:
        return caller_id is None or self._caller_turn_counts[caller_id] < max(self.max_turns - 1, 1)

    def _give_turns(self) -> None:
        given: list[_AskedTurn] = []
        with self._lock:
            for asked in list(self._waiting):
                if self._nb_held >= self.max_turns:
                    break
                if not self._may_hold_one_more(caller_id=asked.caller_id):
                    continue
                self._waiting.remove(asked)
                # False when whoever asked has stopped waiting, which its own block then settles.
                if not asked.given.set_running_or_notify_cancel():
                    continue
                self._nb_held += 1
                if asked.caller_id is not None:
                    self._caller_turn_counts[asked.caller_id] += 1
                given.append(asked)
        for asked in given:
            asked.given.set_result(None)

    def _give_back(self, *, asked: _AskedTurn) -> None:
        with self._lock:
            if asked in self._waiting:
                self._waiting.remove(asked)
                return
            if asked.given.cancelled():
                return
            self._nb_held -= 1
            if asked.caller_id is not None:
                self._caller_turn_counts[asked.caller_id] -= 1
                if not self._caller_turn_counts[asked.caller_id]:
                    del self._caller_turn_counts[asked.caller_id]
        self._give_turns()
