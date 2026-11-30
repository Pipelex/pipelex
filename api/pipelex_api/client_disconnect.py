"""A request's work, abandoned when the client that asked for it disconnects before its answer is ready.

Starlette never cancels a route when its client goes away: the route runs to its end and the server drops the answer
it sends. For a route whose work waits its turn in a bounded pool, as a method load waits for a thread of the method-load
pool (`pipelex.libraries.method_load_threads`), that means a request whose caller has given up still takes a thread
and does all its work for nobody. A burst of such requests leaves a backlog that outlives the burst by as long as the
work it queued takes: on the hosted dev runner, a client sending a few hundred `/pipe-io` requests in a few minutes
kept the CPU at its limit for a quarter of an hour after the platform had given up on every one of them, long enough
for the load balancer's health check to time out and the task to be replaced.

`abandon_when_client_disconnects` runs a route's work beside a watch on the connection, and cancels the work when the
client disconnects first. Its cancellation is what `WorkerThreads.run` already honours: a call no thread has taken yet
is withdrawn and never runs, and a call already running ends, its result dropped, before the cancellation goes through,
so the cleanup around it never races it. The route then raises `ClientLeftError`, which the exception handlers answer
with an empty response the server never sends, and record once at `info`.

The read-only tooling routes that load a method, `/pipe-io`, `/resolve` and `/codegen`, go through it
(`pipelex_api.routes.pipelex.crate_ops.project_resolved_method`): abandoning one changes nothing anyone can observe.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

from fastapi import Request

from pipelex_api.disconnect_exceptions import ClientLeftError

_T = TypeVar("_T")


async def _until_client_disconnects(*, request: Request) -> None:
    """Return once the request's client has disconnected; never return when its connection cannot tell.

    Called once the request's body has been read in full: an ASGI server then has nothing left to deliver on `receive`
    but `http.disconnect`, which it delivers when the client goes away, or once the response is complete, which cannot
    happen while the route is still at work. A receive in front of the server can answer otherwise: the body-size
    middleware repeats its terminator for an over-limit body, and Starlette's `BaseHTTPMiddleware`, which reads that
    terminator after the body, raises `RuntimeError` instead. Neither tells a disconnect, so the watch then waits until
    it is cancelled, or ends in that error, and `abandon_when_client_disconnects` lets the work run to its end.
    """
    message = await request.receive()
    if message["type"] == "http.disconnect":
        return
    await asyncio.Event().wait()


def _drop_outcome(task: "asyncio.Task[Any]") -> None:
    """Retrieve the outcome of a task nobody awaits, so asyncio never logs its error as never retrieved."""
    if not task.cancelled():
        task.exception()


def _watch_saw_disconnect(watch_task: "asyncio.Task[None]") -> bool:
    """Whether the watch, done, ended because the client disconnected, rather than in an error that cannot tell."""
    if watch_task.cancelled():
        return False
    return watch_task.exception() is None


async def _cancel_and_wait(task: "asyncio.Task[Any]") -> bool:
    """Cancel `task` and wait until it has ended, its outcome dropped; return whether this wait was itself cancelled.

    The work's own cleanup must finish before anything after it runs, so a cancellation of the wait is remembered and
    the wait goes on: the caller re-raises it once the task has ended.
    """
    task.cancel()
    task.add_done_callback(_drop_outcome)
    wait_cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            wait_cancelled = True
    return wait_cancelled


async def abandon_when_client_disconnects(*, request: Request, work: Coroutine[Any, Any, _T]) -> _T:
    """Await `work` for a request, unless its client disconnects first, in which case the work is cancelled.

    The request's body is read in full first (a body already read is not read again), so the watch on the connection
    takes nothing the route needs. The work runs as a task of its own, in a copy of the caller's context, as any task
    does: what it sets in a context variable stays in that copy, and its result or error is this call's. A watch that
    cannot tell a disconnect, because the receive it reads raised, leaves the work to run to its end, as without a watch.

    When the client disconnects before the work is done, the work is cancelled and awaited until it has ended, which is
    at once for a method load still waiting for a thread, and once its call returns for one already running. What it
    then returned or raised is dropped, and `ClientLeftError` is raised in its place. A cancellation of this call
    itself, such as the server's shutdown, cancels the work in the same way and goes through once the work has ended.

    Raises:
        ClientLeftError: The client disconnected before the work was done.
    """
    await request.body()
    work_task = asyncio.ensure_future(work)
    watch_task = asyncio.ensure_future(_until_client_disconnects(request=request))
    try:
        await asyncio.wait({work_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
        client_left = not work_task.done() and _watch_saw_disconnect(watch_task)
        if not work_task.done() and not client_left:
            await asyncio.wait({work_task})
    except asyncio.CancelledError:
        watch_task.cancel()
        watch_task.add_done_callback(_drop_outcome)
        await _cancel_and_wait(work_task)
        raise
    if not client_left:
        watch_task.cancel()
        watch_task.add_done_callback(_drop_outcome)
        await asyncio.wait({watch_task})
        return work_task.result()
    if await _cancel_and_wait(work_task):
        raise asyncio.CancelledError
    raise ClientLeftError
