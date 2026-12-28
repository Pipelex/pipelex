"""The bytes of text one run loads from the URLs its values carry, held to one total, `[runtime.network] max_run_url_text_bytes`.

A `Text`, `Markdown`, `Html` or `JSON` value may be given as a URL (`pipelex.core.stuffs.stored_value_content`), read
when a step first reads it and kept on its content for the rest of the run. Each read is capped by `[runtime.network]
max_fetch_bytes`, and the run's texts together by this budget, so that a list naming many URLs cannot make one run hold
more text than the deployment allows.

**One tally per run.** A run opens the scope (:func:`scoped_run_url_text_budget`) around its execution and its
delivery, and every context copied from it, the concurrent branches of a batch included, shares the one
:class:`RunUrlTextTally` it holds, a mutable object rather than a number. A loader outside any run's scope, such as a
host's activity, opens a tally of its own for its call. The tally lives in one process and one event loop: a load on
another loop opens a tally of its own.

**Each URL read once per run.** The tally keeps the text of every URL it read, so a URL that several values, several
steps or the branches of a batch name is read once, counted once and shared as one string. A read that fails is
forgotten, so a later read of the same URL tries again. The texts the tally keeps are the ones the budget counts, so
what it holds never passes the budget, and it is dropped with the run.

**Reserved before the read.** A read reserves the bytes it may load before it starts, the smaller of the per-read cap
and what the run has left, and settles to what it loaded when it ends, so reads running at once never hold more than
the budget between them. A read that would get less than it could once the reads in flight settle waits for them rather
than reading under a smaller limit: only the bytes actually loaded ever make a read smaller, never another read's
reservation.

**What the run holds is totalled beside it.** The tally also adds up the values and the characters the run keeps, those its
steps give and those it reads from URLs, and states them to the work policy as `run_memory` (:meth:`RunUrlTextTally.ask_to_hold`).
The bytes of the budget are those of the stored texts, which say little of the memory a parsed tree or a decoded text takes.

**A read nobody waits for is cancelled.** Callers asking for one URL share its read, which goes on when one of them is
cancelled and is cancelled with the last.

This module reads no configuration: its caller passes the budget and the cap (`pipelex.tools.uri.uri_text`).
"""

import asyncio
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable

_ReadOutcomeT = TypeVar("_ReadOutcomeT")


class RunUrlTextTally:
    """The bytes of text one run has loaded from URLs, and the text of each URL it read.

    Every change happens between two awaits on the tally's one event loop, so no lock is needed.
    """

    def __init__(self) -> None:
        # Bound to the loop the run's scope opened it on, so a load on another loop never joins it.
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._loaded = 0
        self._reserved = 0
        self._settled = asyncio.Event()
        self._reads: dict[str, asyncio.Task[Any]] = {}
        self._waiters: dict[asyncio.Task[Any], int] = {}
        # The values of the trees the run parsed from stored JSON texts, counted only when the work policy is asked about them.
        self.parsed_json_values = 0
        # What the run keeps in memory, counted only when the work policy is asked about it.
        self._held_values = 0
        self._held_characters = 0

    @property
    def loaded(self) -> int:
        """The bytes of text the run has loaded so far."""
        return self._loaded

    def ask_to_hold(self, *, values: int, characters: int) -> None:
        """Add what the run is about to keep to what it holds, and ask the work policy about the totals.

        Raises:
            WorkRefusedError: The policy refuses what the run would hold in all.
        """
        if not is_work_policy_askable():
            return
        self._held_values += values
        self._held_characters += characters
        check_work(place=WorkPlace.RUN_MEMORY, amounts={WorkMeasure.VALUES: self._held_values, WorkMeasure.CHARACTERS: self._held_characters})

    def belongs_to_running_loop(self) -> bool:
        """Whether the tally serves the running event loop: the one it was opened on, or first read on when opened outside one."""
        return self._loop is None or self._loop is asyncio.get_running_loop()

    async def reserve(self, *, cap: int, budget: int) -> int:
        """Reserve what one read may load and return its limit: the smaller of ``cap`` and the run's remaining budget.

        While the reads in flight hold part of what this read could get, it waits for one of them to settle. A limit of
        zero means the budget is spent: the read loads nothing past an empty text.

        Returns:
            The most bytes the read may load, which the caller settles once the read ends.
        """
        while True:
            limit = max(0, min(cap, budget - self._loaded))
            if self._loaded + self._reserved + limit <= budget:
                self._reserved += limit
                return limit
            # Reads in flight hold what this one could get: wait for one of them to settle, then look again.
            await self._settled.wait()

    def settle(self, *, reserved: int, loaded: int) -> None:
        """Release a read's reservation and count what it loaded, none when it failed, then wake the reads waiting for room."""
        self._reserved -= reserved
        self._loaded += loaded
        settled = self._settled
        self._settled = asyncio.Event()
        settled.set()

    async def read_once(self, *, uri: str, read: Callable[[], Coroutine[Any, Any, _ReadOutcomeT]]) -> _ReadOutcomeT:
        """The outcome of reading ``uri``, read by ``read`` the first time the run asks for it, and shared by every later ask.

        The read runs as a task of its own, so a caller cancelled while it waits leaves it to finish for the others, and the
        last caller to leave cancels it. A read that fails is forgotten, and every caller waiting for it receives its error.

        Args:
            uri: The URL whose text to read.
            read: Reads the text and counts it against the tally, called only when the tally has no read of ``uri``. Its
                outcome is kept for the run, so a refusal it returns, rather than raises, is shared as well.

        Returns:
            The read's outcome.
        """
        self._loop = self._loop or asyncio.get_running_loop()
        task = self._reads.get(uri)
        if task is None:
            task = asyncio.ensure_future(read())
            self._reads[uri] = task
            task.add_done_callback(self._forget_failed_read)
        self._waiters[task] = self._waiters.get(task, 0) + 1
        try:
            return await asyncio.shield(task)
        finally:
            self._waiters[task] -= 1
            if self._waiters[task] == 0:
                del self._waiters[task]
                if not task.done():
                    # The last caller left: nobody needs the text any more.
                    task.cancel()

    def _forget_failed_read(  # kw-only: ignore — an asyncio done callback, which asyncio calls with the task, positionally
        self, task: "asyncio.Task[Any]"
    ) -> None:
        """Drop a read that failed or was cancelled, so a later ask reads the URL again."""
        if not task.cancelled() and task.exception() is None:
            return
        for uri, kept_task in list(self._reads.items()):
            if kept_task is task:
                del self._reads[uri]


_scoped_run_url_text_tally: ContextVar[RunUrlTextTally | None] = ContextVar("scoped_run_url_text_tally", default=None)


@contextmanager
def scoped_run_url_text_budget() -> Generator[RunUrlTextTally, None, None]:
    """Count the URL text the block loads against one tally: the one a scope around it opened, else a new one.

    A nested scope joins the open tally, so a run's pipes, the branches of its batches, its delivery and each load they
    make spend one budget. A tally that serves another event loop is not joined: the block counts on a tally of its own.
    """
    open_tally = _scoped_run_url_text_tally.get()
    if open_tally is not None and open_tally.belongs_to_running_loop():
        yield open_tally
        return
    tally = RunUrlTextTally()
    token = _scoped_run_url_text_tally.set(tally)
    try:
        yield tally
    finally:
        _scoped_run_url_text_tally.reset(token)


def get_scoped_run_url_text_tally() -> RunUrlTextTally | None:
    """The tally a run's scope opened in this context and on this event loop, or ``None`` outside every one."""
    open_tally = _scoped_run_url_text_tally.get()
    if open_tally is None or not open_tally.belongs_to_running_loop():
        return None
    return open_tally
