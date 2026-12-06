"""The bytes of text one run loads from the URLs its values carry, held to one total, `[runtime.network] max_run_url_text_bytes`.

A `Text`, `Markdown`, `Html` or `JSON` value may be given as a URL (`pipelex.core.stuffs.stored_value_content`), read
when a step first reads it and kept on its content for the rest of the run. Each read is capped by `[runtime.network]
max_fetch_bytes`, and the run's reads together by this budget, so that a list repeating a URL, or naming many, cannot
make one run hold more text than the deployment allows.

**One tally per run.** A run's router opens the scope (:func:`scoped_run_url_text_budget`) around the run, and every
context copied from it, the concurrent branches of a batch included, shares the one :class:`RunUrlTextTally` it holds,
a mutable object rather than a number. A loader outside any run's scope, such as a host's activity, opens a tally of its
own for its call. The tally lives in one process and one event loop: a load on another loop opens a tally of its own.

**Reserved before the read.** A read reserves the bytes it may load before it starts, the smaller of the per-read cap
and what the run has left, and settles to what it loaded when it ends, so reads running at once never load more than
the budget between them. A read that would get less than it could once the reads in flight settle waits for them rather
than reading under a smaller limit: only the bytes actually loaded ever make a read smaller, never another read's
reservation.

This module reads no configuration: its caller passes the budget and the cap (`pipelex.tools.uri.uri_text`).
"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar


class RunUrlTextTally:
    """The bytes of text one run has loaded from URLs, and those its reads in flight have reserved.

    Every change happens between two awaits on the tally's one event loop, so no lock is needed.
    """

    def __init__(self) -> None:
        self._loaded = 0
        self._reserved = 0
        self._settled = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def loaded(self) -> int:
        """The bytes of text the run has loaded so far."""
        return self._loaded

    def belongs_to_running_loop(self) -> bool:
        """Whether the tally serves the running event loop: the one it first reserved on, or any before its first reservation."""
        return self._loop is None or self._loop is asyncio.get_running_loop()

    async def reserve(self, *, cap: int, budget: int, copies: int = 1) -> int:
        """Reserve what one read may load, for a text kept ``copies`` times, and return the read's own limit.

        The limit is the smaller of ``cap`` and the run's remaining budget shared by the copies, so the copies together
        never pass the budget. While the reads in flight hold part of what this read could get, it waits for them to
        settle. A limit of zero means the budget is spent: the read loads nothing past an empty text.

        Args:
            cap: The most bytes one read loads, whatever the budget.
            budget: The most bytes of text the run loads in all.
            copies: How many contents keep the text the read loads, each counted against the budget.

        Returns:
            The most bytes the read may load. The caller settles ``limit * copies`` reserved bytes once it ends.
        """
        self._loop = self._loop or asyncio.get_running_loop()
        while True:
            limit = max(0, min(cap, (budget - self._loaded) // copies))
            if self._loaded + self._reserved + limit * copies <= budget:
                self._reserved += limit * copies
                return limit
            # Reads in flight hold what this one could get: wait for one of them to settle, then look again.
            await self._settled.wait()

    def settle(self, *, reserved: int, loaded: int) -> None:
        """Release a read's reservation and count what it loaded, then wake the reads waiting for room.

        Args:
            reserved: The bytes the read reserved, its limit times its copies.
            loaded: The bytes it loaded, times its copies, none when it failed.
        """
        self._reserved -= reserved
        self._loaded += loaded
        settled = self._settled
        self._settled = asyncio.Event()
        settled.set()


_scoped_run_url_text_tally: ContextVar[RunUrlTextTally | None] = ContextVar("scoped_run_url_text_tally", default=None)


@contextmanager
def scoped_run_url_text_budget() -> Generator[RunUrlTextTally, None, None]:
    """Count the URL text the block loads against one tally: the one a scope around it opened, else a new one.

    A nested scope joins the open tally, so a run's pipes, the branches of its batches and each load they make spend one
    budget. A tally that serves another event loop is not joined: the block counts on a tally of its own.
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
