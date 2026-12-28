"""The turns the document prints of one process take: a few work at once, and one waiting for a file leaves its turn to another.

An engine prints in a thread, which waits while the event loop reads a file its document names. A print that waits so does
no work, so when the file is slow to come it gives its turn up until the file is read, then takes one back before any print
that has not started. It keeps its thread meanwhile, so others start while the pool the threads come from has one left.
Nothing is refused here: how many prints a caller has working or waiting is stated on each turn, for the work policy to be
asked about.
"""

import threading
from collections import Counter, deque
from collections.abc import Generator
from concurrent.futures import CancelledError, Future
from contextlib import contextmanager
from typing import Any


class PrintTurn:
    """One print's turn: asked for, then worked in, then ended.

    Attributes:
        caller_id: The caller the document is printed for.
        caller_print_count: How many prints the caller had working or waiting when this one was asked for, it included.
        thread_future: The engine's work in its thread, once it is submitted: the print counts until that ends.
        is_working: Whether the print holds one of the turns given at once.
        has_begun: Whether the engine's work has begun.
        is_over: Whether the print needs no turn any more.
        nb_reads: How many files are being read for the print.
    """

    def __init__(self, *, caller_id: str | None, caller_print_count: int) -> None:
        self.caller_id = caller_id
        self.caller_print_count = caller_print_count
        self.thread_future: Future[Any] | None = None
        self.is_working = False
        self.has_begun = False
        self.is_over = False
        self.nb_reads = 0


class PrintTurns:
    """The turns of the process, at most `max_working` held at once."""

    def __init__(self, *, max_working: int) -> None:
        self.max_working = max_working
        self._condition = threading.Condition()
        self._nb_working = 0
        # The threads waiting for a turn, those of the prints whose file came served before those of the prints to start.
        self._resuming: deque[object] = deque()
        self._starting: deque[object] = deque()
        self._caller_print_counts: Counter[str | None] = Counter()

    @property
    def nb_waiting(self) -> int:
        """How many threads wait for a turn."""
        with self._condition:
            return len(self._resuming) + len(self._starting)

    @contextmanager
    def asked_for(self, *, caller_id: str | None) -> Generator[PrintTurn, None, None]:
        """Count a print among its caller's for the block, and until the thread it started in the block has ended."""
        with self._condition:
            self._caller_print_counts[caller_id] += 1
            turn = PrintTurn(caller_id=caller_id, caller_print_count=self._caller_print_counts[caller_id])
        try:
            yield turn
        finally:
            with self._condition:
                if not turn.has_begun:
                    # The caller stopped waiting: a thread waiting for this print's turn gives it up.
                    turn.is_over = True
                    self._condition.notify_all()
            if turn.thread_future is None:
                self._stop_counting(turn=turn)
            else:
                turn.thread_future.add_done_callback(lambda _: self._stop_counting(turn=turn))

    def _stop_counting(self, *, turn: PrintTurn) -> None:
        with self._condition:
            self._caller_print_counts[turn.caller_id] -= 1
            if not self._caller_print_counts[turn.caller_id]:
                del self._caller_print_counts[turn.caller_id]

    @contextmanager
    def working(self, *, turn: PrintTurn) -> Generator[None, None, None]:
        """Hold a turn for the block, in the engine's thread, which waits for one first.

        Raises:
            CancelledError: The print was given up while its thread waited.
        """
        with self._condition:
            self._take(turn=turn, goes_first=False)
            if not turn.is_working:
                raise CancelledError
            turn.has_begun = True
        try:
            yield
        finally:
            with self._condition:
                turn.is_over = True
                self._give_up(turn=turn)

    @contextmanager
    def reading(self, *, turn: PrintTurn) -> Generator[None, None, None]:
        """Give the print's turn up while it waits for a file, whichever of the engine's threads asked, and take one back after.

        A read that ends once the print is over, such as one its engine stopped waiting for, takes no turn back.
        """
        with self._condition:
            turn.nb_reads += 1
            self._give_up(turn=turn)
        try:
            yield
        finally:
            with self._condition:
                turn.nb_reads -= 1
                if not turn.nb_reads:
                    self._take(turn=turn, goes_first=True)

    def _give_up(self, *, turn: PrintTurn) -> None:
        if turn.is_working:
            turn.is_working = False
            self._nb_working -= 1
        self._condition.notify_all()

    def _take(self, *, turn: PrintTurn, goes_first: bool) -> None:
        """Wait for a turn and take it, unless the print is over, has taken one meanwhile, or waits for another read, which takes it."""
        place = object()
        line = self._resuming if goes_first else self._starting
        line.append(place)

        def is_settled() -> bool:
            return turn.is_over or turn.is_working or turn.nb_reads > 0

        def can_go_on() -> bool:
            return is_settled() or ((self._resuming or self._starting)[0] is place and self._nb_working < self.max_working)

        try:
            self._condition.wait_for(can_go_on)
        finally:
            line.remove(place)
            # The next print waiting may be the first in line now.
            self._condition.notify_all()
        if not is_settled():
            turn.is_working = True
            self._nb_working += 1
