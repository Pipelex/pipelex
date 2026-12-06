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

**Counted once read.** A read is capped by the smaller of the per-read cap and what the run has left, and its text is
counted once it is read: a text that would take the run past the budget, because reads running at once loaded the rest,
is refused then. Reads never wait for one another, and only what the run actually loaded ever makes a read smaller.

This module reads no configuration: its caller passes the budget and the cap (`pipelex.tools.uri.uri_text`).
"""

import asyncio
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any


class RunUrlTextTally:
    """The bytes of text one run has loaded from URLs, and the text of each URL it read.

    Every change happens between two awaits on the tally's one event loop, so no lock is needed.
    """

    def __init__(self) -> None:
        self._loaded = 0
        self._reads: dict[str, asyncio.Task[str]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def loaded(self) -> int:
        """The bytes of text the run has loaded so far."""
        return self._loaded

    def belongs_to_running_loop(self) -> bool:
        """Whether the tally serves the running event loop: the one it first read on, or any before its first read."""
        return self._loop is None or self._loop is asyncio.get_running_loop()

    def limit(self, *, cap: int, budget: int) -> int:
        """The most bytes the next read may load: the smaller of ``cap`` and what the run has left, zero once it is spent."""
        return max(0, min(cap, budget - self._loaded))

    def count(self, *, size: int, budget: int) -> bool:
        """Count a text of ``size`` bytes the run read, unless it would take the run past ``budget``.

        Returns:
            Whether the text was counted; ``False`` leaves the tally as it was, for the caller to refuse the text.
        """
        if self._loaded + size > budget:
            return False
        self._loaded += size
        return True

    async def read_once(self, *, uri: str, read: Callable[[], Coroutine[Any, Any, str]]) -> str:
        """The text of ``uri``, read by ``read`` the first time the run asks for it, and shared by every later ask.

        The read runs as a task of its own, so a caller cancelled while it waits leaves it to finish for the others. A
        read that fails is forgotten, and every caller waiting for it receives its error.

        Args:
            uri: The URL whose text to read.
            read: Reads the text and counts it against the tally, called only when the tally has no read of ``uri``.

        Returns:
            The text.
        """
        self._loop = self._loop or asyncio.get_running_loop()
        task = self._reads.get(uri)
        if task is None:
            task = asyncio.ensure_future(read())
            self._reads[uri] = task
            task.add_done_callback(self._forget_failed_read)
        return await asyncio.shield(task)

    def _forget_failed_read(  # kw-only: ignore — an asyncio done callback, which asyncio calls with the task, positionally
        self, task: "asyncio.Task[str]"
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
