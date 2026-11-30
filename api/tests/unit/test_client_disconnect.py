"""A request's work is abandoned when its client disconnects, and a method load still waiting for a thread never runs.

Starlette never cancels a route whose client went away, so without `abandon_when_client_disconnects` a burst of requests
whose callers gave up would still take every thread of the method-load pool in turn, for nobody. These tests drive the
helper with a bare ASGI `receive`, through a pool of its own, and then a crate route of the real router end to end.
"""

import asyncio
import threading
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pipelex.libraries import method_load_threads
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.pipeline.resolve_bundle import resolve_crate_from_method_dir
from pipelex.tools.misc.async_utils import WorkerThreads
from pytest_mock import MockerFixture
from starlette.requests import Request
from starlette.types import Message, Scope

from pipelex_api.client_disconnect import abandon_when_client_disconnects
from pipelex_api.disconnect_exceptions import ClientLeftError
from pipelex_api.exception_handlers import CLIENT_LEFT_STATUS, register_exception_handlers
from pipelex_api.routes import router as api_router
from tests.unit._constants import VALID_MTHDS

#: How long a test waits for a thread or a task to reach a point it signals, which bounds a regression's run.
_SIGNAL_TIMEOUT_SECONDS = 10.0
#: How long a test lets the event loop run to show that something did not happen in that time.
_SETTLE_SECONDS = 0.2

_BODY = b'{"files": {}}'
_PIPE_IO_SCOPE: Scope = {"type": "http", "method": "POST", "path": "/v1/pipe-io", "headers": [], "query_string": b""}


class _Connection:
    """A client's side of one request: its body, delivered at once, then a disconnect when `leave` is called."""

    def __init__(self) -> None:
        self.left = asyncio.Event()
        self._body_sent = False

    def leave(self) -> None:
        self.left.set()

    async def receive(self) -> Message:
        if not self._body_sent:
            self._body_sent = True
            return {"type": "http.request", "body": _BODY, "more_body": False}
        await self.left.wait()
        return {"type": "http.disconnect"}

    def request(self) -> Request:
        return Request(_PIPE_IO_SCOPE, self.receive)


async def _repeating_terminator() -> Message:
    """A receive that answers an empty final body on every read, as the body-size middleware does past its limit."""
    return {"type": "http.request", "body": b"", "more_body": False}


class _RaisingPastTheBody:
    """A receive that delivers the body, then raises, as Starlette's `BaseHTTPMiddleware` does for a repeated terminator."""

    def __init__(self) -> None:
        self._body_sent = False

    async def receive(self) -> Message:
        if not self._body_sent:
            self._body_sent = True
            return {"type": "http.request", "body": _BODY, "more_body": False}
        msg = "Unexpected message received: http.request"
        raise RuntimeError(msg)


def _held_call(*, started: threading.Event, release: threading.Event) -> str:
    """A blocking call that signals it started, then holds its thread until released."""
    started.set()
    if not release.wait(timeout=_SIGNAL_TIMEOUT_SECONDS):
        msg = "the held call was never released"
        raise AssertionError(msg)
    return "the held call's value"


@pytest.mark.asyncio(loop_scope="class")
class TestClientDisconnect:
    async def test_the_work_answers_when_the_client_stays(self) -> None:
        connection = _Connection()

        async def _work() -> str:
            return "the answer"

        assert await abandon_when_client_disconnects(request=connection.request(), work=_work()) == "the answer"

    async def test_the_work_error_reaches_the_caller(self) -> None:
        connection = _Connection()

        async def _work() -> str:
            msg = "the work's own failure"
            raise LookupError(msg)

        with pytest.raises(LookupError, match="the work's own failure"):
            await abandon_when_client_disconnects(request=connection.request(), work=_work())

    async def test_a_load_waiting_for_a_thread_is_withdrawn_when_the_client_leaves(self) -> None:
        pool = WorkerThreads(name="pipelex-test-disconnect", max_workers=1)
        blocker_started = threading.Event()
        release_blocker = threading.Event()
        blocker = asyncio.ensure_future(pool.run(_held_call, started=blocker_started, release=release_blocker))
        assert await asyncio.to_thread(blocker_started.wait, _SIGNAL_TIMEOUT_SECONDS), "the blocking call never started"
        queued_calls: list[str] = []
        connection = _Connection()
        abandoned = asyncio.ensure_future(abandon_when_client_disconnects(request=connection.request(), work=pool.run(queued_calls.append, "ran")))
        try:
            await asyncio.sleep(_SETTLE_SECONDS)
            connection.leave()
            # The pool's only thread is still held, so only a withdrawn call lets the request end now.
            with pytest.raises(ClientLeftError):
                await asyncio.wait_for(abandoned, timeout=_SIGNAL_TIMEOUT_SECONDS)
        finally:
            release_blocker.set()
        assert await asyncio.wait_for(blocker, timeout=_SIGNAL_TIMEOUT_SECONDS) == "the held call's value"
        # Once the thread is free, a call still queued would run on it: the withdrawn one never does.
        await pool.run(queued_calls.append, "the next call")
        assert queued_calls == ["the next call"]

    async def test_a_running_load_ends_before_the_request_does(self) -> None:
        pool = WorkerThreads(name="pipelex-test-disconnect", max_workers=1)
        started = threading.Event()
        release = threading.Event()
        connection = _Connection()
        abandoned = asyncio.ensure_future(
            abandon_when_client_disconnects(request=connection.request(), work=pool.run(_held_call, started=started, release=release))
        )
        try:
            assert await asyncio.to_thread(started.wait, _SIGNAL_TIMEOUT_SECONDS), "the call never started"
            connection.leave()
            await asyncio.sleep(_SETTLE_SECONDS)
            assert not abandoned.done(), "the request ended while its call was still running"
        finally:
            release.set()
        with pytest.raises(ClientLeftError):
            await asyncio.wait_for(abandoned, timeout=_SIGNAL_TIMEOUT_SECONDS)

    async def test_a_receive_that_cannot_tell_a_disconnect_lets_the_work_finish(self) -> None:
        work_may_finish = asyncio.Event()

        async def _work() -> str:
            await work_may_finish.wait()
            return "the answer"

        answered = asyncio.ensure_future(abandon_when_client_disconnects(request=Request(_PIPE_IO_SCOPE, _repeating_terminator), work=_work()))
        await asyncio.sleep(_SETTLE_SECONDS)
        assert not answered.done()
        work_may_finish.set()
        assert await asyncio.wait_for(answered, timeout=_SIGNAL_TIMEOUT_SECONDS) == "the answer"

    async def test_a_receive_that_raises_lets_the_work_finish_and_answer(self) -> None:
        loop = asyncio.get_running_loop()
        unhandled: list[dict[str, object]] = []
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
        work_may_finish = asyncio.Event()

        async def _work() -> str:
            await work_may_finish.wait()
            return "the answer"

        try:
            answered = asyncio.ensure_future(
                abandon_when_client_disconnects(request=Request(_PIPE_IO_SCOPE, _RaisingPastTheBody().receive), work=_work())
            )
            await asyncio.sleep(_SETTLE_SECONDS)
            assert not answered.done(), "a watch that failed was taken for a disconnect"
            work_may_finish.set()
            assert await asyncio.wait_for(answered, timeout=_SIGNAL_TIMEOUT_SECONDS) == "the answer"
        finally:
            loop.set_exception_handler(previous_handler)
        assert not unhandled, "the watch's error was left unretrieved"

    async def test_cancelling_an_abandoned_request_waits_for_its_running_load(self) -> None:
        pool = WorkerThreads(name="pipelex-test-disconnect", max_workers=1)
        started = threading.Event()
        release = threading.Event()
        connection = _Connection()
        abandoned = asyncio.ensure_future(
            abandon_when_client_disconnects(request=connection.request(), work=pool.run(_held_call, started=started, release=release))
        )
        try:
            assert await asyncio.to_thread(started.wait, _SIGNAL_TIMEOUT_SECONDS), "the call never started"
            connection.leave()
            await asyncio.sleep(_SETTLE_SECONDS)
            # The request is now waiting for its abandoned call; a cancellation of it must still wait for that call.
            abandoned.cancel()
            await asyncio.sleep(_SETTLE_SECONDS)
            assert not abandoned.done(), "the cancellation went through while the call was still running"
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(abandoned, timeout=_SIGNAL_TIMEOUT_SECONDS)

    async def test_cancelling_the_request_cancels_its_work(self) -> None:
        connection = _Connection()
        work_started = asyncio.Event()
        work_cancelled = asyncio.Event()

        async def _work() -> str:
            work_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                work_cancelled.set()
                raise
            return "never"

        running = asyncio.ensure_future(abandon_when_client_disconnects(request=connection.request(), work=_work()))
        await asyncio.wait_for(work_started.wait(), timeout=_SIGNAL_TIMEOUT_SECONDS)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert work_cancelled.is_set()

    async def test_a_crate_route_whose_client_left_never_resolves_its_method(self, mocker: MockerFixture) -> None:
        # One thread, held by a first request's resolution, so the second request's load can only wait for it.
        mocker.patch.object(method_load_threads, "METHOD_LOAD_THREADS", WorkerThreads(name="pipelex-test-disconnect", max_workers=1))
        entered = threading.Event()
        release = threading.Event()
        resolved_dirs: list[Path] = []

        def _resolve_after_a_stall(*, method_dir: Path, methods_dirs: list[Path] | None = None) -> LibraryCrate:
            resolved_dirs.append(method_dir)
            if len(resolved_dirs) == 1:
                entered.set()
                if not release.wait(timeout=_SIGNAL_TIMEOUT_SECONDS):
                    msg = "the stalled resolution was never released"
                    raise AssertionError(msg)
            return resolve_crate_from_method_dir(method_dir=method_dir, methods_dirs=methods_dirs)

        mocker.patch("pipelex_api.routes.pipelex.crate_ops.resolve_crate_from_method_dir", side_effect=_resolve_after_a_stall)
        app = FastAPI()
        app.include_router(api_router, prefix="/v1")
        register_exception_handlers(app)
        body = httpx.Request("POST", "http://runner/v1/resolve", json={"files": {"main.mthds": VALID_MTHDS}}).read()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runner") as client:
            stalled = asyncio.ensure_future(client.post("/v1/resolve", content=body, headers={"content-type": "application/json"}))
            try:
                assert await asyncio.to_thread(entered.wait, _SIGNAL_TIMEOUT_SECONDS), "the first resolution never started"
                sent: list[Message] = []
                left = asyncio.Event()
                body_sent = False

                async def _receive() -> Message:
                    nonlocal body_sent
                    if not body_sent:
                        body_sent = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    await left.wait()
                    return {"type": "http.disconnect"}

                async def _send(message: Message) -> None:
                    sent.append(message)

                scope: Scope = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/v1/resolve",
                    "raw_path": b"/v1/resolve",
                    "root_path": "",
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json"), (b"host", b"runner")],
                    "server": ("runner", 80),
                    "client": ("caller", 1234),
                }
                abandoned = asyncio.ensure_future(app(scope, _receive, _send))
                await asyncio.sleep(_SETTLE_SECONDS)
                left.set()
                # The pool's only thread is still held by the first resolution: only abandoned work lets this end now.
                await asyncio.wait_for(abandoned, timeout=_SIGNAL_TIMEOUT_SECONDS)
                assert not stalled.done(), "the stalled resolution answered before it was released"
            finally:
                release.set()
            first = await asyncio.wait_for(stalled, timeout=_SIGNAL_TIMEOUT_SECONDS)

        assert first.status_code == 200, first.text
        assert sent[0]["type"] == "http.response.start"
        assert sent[0]["status"] == CLIENT_LEFT_STATUS
        assert len(resolved_dirs) == 1, "the request whose client left resolved its method"
