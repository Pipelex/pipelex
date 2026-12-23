"""The clients a storage provider keeps open between operations, one per event loop, and when each is closed."""

import asyncio
import threading
from asyncio import AbstractEventLoop
from collections.abc import AsyncGenerator, Callable
from concurrent.futures import Future
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Generic, TypeVar

from pipelex import log
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.async_utils import is_event_loop_running_on_this_thread

ClientT = TypeVar("ClientT")


class LoopClient(Generic[ClientT]):
    """The client of one event loop, opened on the loop's first operation and shared by every later one.

    An asynchronous client and its connections belong to the loop that opened them, so each loop gets a client of its
    own. Its closer is an asynchronous generator iterated once on that loop, which registers it with the loop: a loop
    shutting its asynchronous generators down, as `asyncio.run` does once its tasks have ended, closes the closer, which
    closes the client on its own loop before the loop closes. The provider's teardown closes it sooner, on a loop still
    running.
    """

    def __init__(self, *, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self._opening = asyncio.Lock()
        self._releases = AsyncExitStack()
        self._client: ClientT | None = None
        self._closer: AsyncGenerator[None] | None = None
        self.is_closed = False

    async def client(self, *, open_client: Callable[[], AbstractAsyncContextManager[ClientT]]) -> ClientT:
        """The loop's client, opened with `open_client` by the first caller, the others on the loop waiting for it.

        A client that failed to open is opened again by the next caller.
        """
        if self._client is not None:
            return self._client
        async with self._opening:
            if self._client is not None:
                return self._client
            client = await self._releases.enter_async_context(open_client())
            closer = self._close_at_loop_shutdown()
            # The first iteration runs on the loop, which then holds the closer and closes it as it shuts down.
            await anext(closer)
            self._closer = closer
            self._client = client
            return client

    async def _close_at_loop_shutdown(self) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            self.is_closed = True
            self._client = None
            await self._releases.aclose()

    async def close(self) -> None:
        """Close the client, on its own loop. Closing it again does nothing."""
        if self._closer is not None:
            await self._closer.aclose()

    def close_soon(self) -> None:
        """Close the client from synchronous code on any thread, as far as its loop allows, without waiting for it.

        On a running loop the close is scheduled there. A loop no longer running is run until the close is done, unless
        this thread runs another loop, which cannot run a second one: that client is left to its loop's own shutdown. A
        closed loop has nothing left to close with, and holds no connection a client of it could still use.

        It never raises, as it runs in the runtime's teardown: a close that fails is only logged, either way.
        """
        if self._closer is None or self.loop.is_closed():
            return
        if self.loop.is_running():
            close_future = asyncio.run_coroutine_threadsafe(self.close(), self.loop)
            close_future.add_done_callback(lambda done: self.log_close_failure(close_future=done))
        elif not is_event_loop_running_on_this_thread():
            try:
                self.loop.run_until_complete(self.close())
            except Exception as exc:  # ruff: ignore[blind-except]
                # (2) closing runs the client library's own teardown, whose exception surface is not documented;
                # the runtime's teardown must never fail, and the other loops' clients must still be closed.
                log.debug("A storage client could not be closed", fields=error_fields(exc=exc))

    @classmethod
    def log_close_failure(cls, *, close_future: Future[None]) -> None:
        """Say at DEBUG why a close scheduled on a running loop failed, as that close's done callback.

        A cancelled close holds no exception to read: `Future.exception()` raises `CancelledError` for it, which would
        escape the callback.
        """
        if close_future.cancelled():
            return
        close_exc = close_future.exception()
        if close_exc is not None:
            log.debug("A storage client could not be closed", fields=error_fields(exc=close_exc))


class LoopClients(Generic[ClientT]):
    """One client per event loop that reaches a provider, each opened on its loop's first operation and shared by the later ones."""

    def __init__(self, *, open_client: Callable[[], AbstractAsyncContextManager[ClientT]]) -> None:
        """Hold no client yet.

        Args:
            open_client: Makes the context that opens a client on entry and closes it on exit.
        """
        self._open_client = open_client
        # Several threads may each run a loop of their own, so the map of each loop's client is guarded.
        self._loop_clients: dict[AbstractEventLoop, LoopClient[ClientT]] = {}
        self._lock = threading.Lock()

    async def client(self) -> ClientT:
        """The client of the running event loop, opened on the loop's first operation."""
        loop = asyncio.get_running_loop()
        with self._lock:
            loop_client = self._loop_clients.get(loop)
            if loop_client is None or loop_client.is_closed:
                # A loop that has closed never runs again: its entry is dropped as a new loop arrives, so a process
                # running loop after loop, as a command line running each step under `asyncio.run` does, holds one.
                for closed_loop in [known_loop for known_loop in self._loop_clients if known_loop.is_closed()]:
                    del self._loop_clients[closed_loop]
                loop_client = LoopClient[ClientT](loop=loop)
                self._loop_clients[loop] = loop_client
        return await loop_client.client(open_client=self._open_client)

    def close_soon(self) -> None:
        """Close the client of every loop still running, or still open, on that loop, from synchronous code.

        A client whose loop is running is closed there soon after, without this waiting for it, since this runs as the
        runtime's synchronous teardown, on that very loop when a server shuts down. Any later operation opens a new one.
        """
        with self._lock:
            loop_clients = list(self._loop_clients.values())
            self._loop_clients = {}
        for loop_client in loop_clients:
            loop_client.close_soon()
