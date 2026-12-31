"""The turns the document prints of one process take: a few work at once, and one waiting for a file leaves its turn to another.

An engine prints in a thread, which waits while the event loop reads a file its document names. A print that waits so does
no work, so when the file is slow to come it gives its turn up until the file is read, then takes one back before any print
that has not started. It keeps its thread meanwhile, so others start while the pool the threads come from has one left, and the
prints of one caller hold part of the pool at most, the others waiting without a thread (`PrintThreads`).
A caller alone has every turn. While the print of another caller waits, a caller who is known leaves it one: its own prints
that wait are passed over, and one at work gives its turn up at the end of its next read.
Nothing is refused here: how many prints a caller has working or waiting is stated on each turn, and what the files read for
them hold is counted, for the work policy to be asked about.
"""

import threading
from collections import Counter, deque
from collections.abc import Callable, Generator
from concurrent.futures import CancelledError, Executor, Future
from contextlib import contextmanager
from typing import Any, NamedTuple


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
        nb_file_bytes: What the files read for the print hold.
        is_counted: Whether the print is still counted among its caller's.
    """

    def __init__(self, *, caller_id: str | None, caller_print_count: int) -> None:
        self.caller_id = caller_id
        self.caller_print_count = caller_print_count
        self.thread_future: Future[Any] | None = None
        self.is_working = False
        self.has_begun = False
        self.is_over = False
        self.nb_reads = 0
        self.nb_file_bytes = 0
        self.is_counted = True


class PrintTurns:
    """The turns of the process, at most `max_working` held at once, one of them left to another caller whose print waits."""

    def __init__(self, *, max_working: int) -> None:
        self.max_working = max_working
        self._condition = threading.Condition()
        self._working: set[PrintTurn] = set()
        # The print of each thread waiting for a turn, those whose file came served before those to start.
        self._resuming: deque[PrintTurn] = deque()
        self._starting: deque[PrintTurn] = deque()
        self._caller_print_counts: Counter[str | None] = Counter()
        # What the files read for the prints of each caller hold, until each print ends.
        self._caller_file_bytes: Counter[str | None] = Counter()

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
            self.give_up(turn=turn)
            if turn.thread_future is None:
                self._stop_counting(turn=turn)
            else:
                turn.thread_future.add_done_callback(lambda _: self._stop_counting(turn=turn))

    def give_up(self, *, turn: PrintTurn) -> None:
        """Say that the caller stopped waiting: a thread waiting for the print's first turn takes none, and one at work goes on."""
        with self._condition:
            if not turn.has_begun:
                turn.is_over = True
                self._condition.notify_all()

    def _stop_counting(self, *, turn: PrintTurn) -> None:
        with self._condition:
            turn.is_counted = False
            self._caller_file_bytes[turn.caller_id] -= turn.nb_file_bytes
            self._caller_print_counts[turn.caller_id] -= 1
            if not self._caller_print_counts[turn.caller_id]:
                del self._caller_print_counts[turn.caller_id]
                del self._caller_file_bytes[turn.caller_id]

    def caller_file_bytes(self, *, caller_id: str | None) -> int:
        """What the files read for the caller's prints hold together, those of the prints that wait included."""
        with self._condition:
            return self._caller_file_bytes[caller_id]

    def count_file_bytes(self, *, turn: PrintTurn, nb_bytes: int) -> None:
        """Count a file read for a print among its caller's, until the print ends; one read after that is not kept."""
        with self._condition:
            if turn.is_counted:
                turn.nb_file_bytes += nb_bytes
                self._caller_file_bytes[turn.caller_id] += nb_bytes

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

    def is_owed_to_another(self, *, turn: PrintTurn) -> bool:
        """Whether the print holds the turn its caller leaves to the print of another, which waits for it."""
        with self._condition:
            return turn.is_working and self._leaves_one(turn=turn)

    def _leaves_one(self, *, turn: PrintTurn) -> bool:
        """Whether the other prints of the turn's caller hold all it may while the print of another caller waits: all the turns but one."""
        if turn.caller_id is None:
            return False
        nb_others_working = sum(working.caller_id == turn.caller_id for working in self._working if working is not turn)
        return nb_others_working >= max(self.max_working - 1, 1) and any(
            waiting.caller_id != turn.caller_id for waiting in (*self._resuming, *self._starting)
        )

    def _next_turn(self) -> PrintTurn | None:
        """The first print in line, but for those of a caller who leaves a turn to another."""
        return next((waiting for waiting in (*self._resuming, *self._starting) if not self._leaves_one(turn=waiting)), None)

    def _give_up(self, *, turn: PrintTurn) -> None:
        if turn.is_working:
            turn.is_working = False
            self._working.remove(turn)
        self._condition.notify_all()

    def _take(self, *, turn: PrintTurn, goes_first: bool) -> None:
        """Wait for a turn and take it, unless the print is over, has taken one meanwhile, or waits for another read, which takes it."""
        line = self._resuming if goes_first else self._starting
        line.append(turn)

        def is_settled() -> bool:
            return turn.is_over or turn.is_working or turn.nb_reads > 0

        def can_go_on() -> bool:
            return is_settled() or (len(self._working) < self.max_working and self._next_turn() is turn)

        try:
            self._condition.wait_for(can_go_on)
        finally:
            line.remove(turn)
            # The next print waiting may be the first in line now.
            self._condition.notify_all()
        if not is_settled():
            turn.is_working = True
            self._working.add(turn)


class _AskedPrint(NamedTuple):
    """The work of a print, and the future its caller waits on."""

    future: Future[Any]
    work: Callable[[], Any]


class PrintThreads:
    """The threads of a pool, shared so that the prints of one caller hold at most `max_caller_threads` of them at once.

    A caller's further prints wait here, in the order they were given, and take a thread as its earlier ones end, so
    however long its prints wait for their files, the rest of the pool stays for the other callers.
    """

    def __init__(self, *, executor: Executor, max_caller_threads: int) -> None:
        self._executor = executor
        self._max_caller_threads = max_caller_threads
        self._lock = threading.Lock()
        self._caller_thread_counts: Counter[str | None] = Counter()
        self._waiting: dict[str | None, deque[_AskedPrint]] = {}

    def submit(self, *, caller_id: str | None, work: Callable[[], Any]) -> Future[Any]:
        """Have `work` called in a thread of the pool, once its caller may hold one more, as `Executor.submit` does."""
        asked = _AskedPrint(future=Future(), work=work)
        with self._lock:
            if self._caller_thread_counts[caller_id] >= self._max_caller_threads:
                self._waiting.setdefault(caller_id, deque()).append(asked)
                has_thread = False
            else:
                self._caller_thread_counts[caller_id] += 1
                has_thread = True
        if has_thread:
            self._executor.submit(self._run, caller_id=caller_id, asked=asked)
        else:
            # A print given up while it waits is let go at once, with all it holds.
            # A future keeps its callbacks, so this one does not hold the print's work.
            asked.future.add_done_callback(lambda future: self._stop_waiting(caller_id=caller_id, future=future))
        return asked.future

    def _stop_waiting(self, *, caller_id: str | None, future: Future[Any]) -> None:
        with self._lock:
            waiting = self._waiting.get(caller_id, deque())
            for asked in waiting:
                if asked.future is future:
                    waiting.remove(asked)
                    return

    def _run(self, *, caller_id: str | None, asked: _AskedPrint) -> None:
        try:
            if asked.future.set_running_or_notify_cancel():
                try:
                    result = asked.work()
                except BaseException as exc:  # ruff: ignore[blind-except] - as an executor does, whoever waits for the work receives it
                    asked.future.set_exception(exc)
                else:
                    asked.future.set_result(result)
        finally:
            following = self._next_of(caller_id=caller_id)
            if following is not None:
                # Behind the prints of the other callers that already wait for a thread of the pool.
                self._executor.submit(self._run, caller_id=caller_id, asked=following)

    def _next_of(self, *, caller_id: str | None) -> _AskedPrint | None:
        """The caller's next print, which takes over the thread of the one that ended, or None, which gives the thread back."""
        with self._lock:
            waiting = self._waiting.get(caller_id)
            if waiting:
                return waiting.popleft()
            self._waiting.pop(caller_id, None)
            self._caller_thread_counts[caller_id] -= 1
            if not self._caller_thread_counts[caller_id]:
                del self._caller_thread_counts[caller_id]
            return None
