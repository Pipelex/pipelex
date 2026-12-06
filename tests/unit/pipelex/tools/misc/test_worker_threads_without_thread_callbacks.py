import asyncio
import threading
from contextvars import ContextVar

from pipelex.tools.misc.async_utils import WorkerThreads, is_event_loop_running_on_this_thread, loop_takes_callbacks_from_other_threads

_PROBE: ContextVar[str | None] = ContextVar("worker_threads_inline_probe", default=None)

#: How long a call may take before the test counts it as waiting forever.
_SIGNAL_TIMEOUT_SECONDS = 10.0


def _describe_thread(*, label: str) -> tuple[str, bool, str | None, str]:
    """What the call saw where it ran: its label, whether a loop ran there, the probe's value, and its thread's name."""
    return label, is_event_loop_running_on_this_thread(), _PROBE.get(), threading.current_thread().name


class _LoopWithoutThreadCallbacks(asyncio.SelectorEventLoop):
    """A real event loop that, like the deterministic loop running Temporal workflow code, cannot be woken from a thread."""

    call_soon_threadsafe = asyncio.AbstractEventLoop.call_soon_threadsafe  # type: ignore[assignment]


def _set_the_probe(*, value: str) -> None:
    _PROBE.set(value)


def _run_on_a_loop_without_thread_callbacks(threads: WorkerThreads) -> tuple[str, bool, str | None, str]:
    """Await one call of ``threads`` on a loop no thread can wake, bounded so that a hang fails rather than blocks."""
    loop = _LoopWithoutThreadCallbacks()
    token = _PROBE.set("caller's value")
    try:
        return loop.run_until_complete(
            asyncio.wait_for(threads.run(_describe_thread, label="inline"), timeout=_SIGNAL_TIMEOUT_SECONDS),
        )
    finally:
        _PROBE.reset(token)
        loop.close()


class TestWorkerThreadsOnALoopWithoutThreadCallbacks:
    def test_asyncio_loops_take_callbacks_from_other_threads_and_the_abstract_loop_does_not(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            assert loop_takes_callbacks_from_other_threads(loop=loop) is True
        finally:
            loop.close()
        without_thread_callbacks = _LoopWithoutThreadCallbacks()
        try:
            assert loop_takes_callbacks_from_other_threads(loop=without_thread_callbacks) is False
        finally:
            without_thread_callbacks.close()

    def test_the_call_runs_inline_in_the_callers_context_and_returns(self) -> None:
        label, ran_on_a_loop, probe_value, thread_name = _run_on_a_loop_without_thread_callbacks(
            WorkerThreads(name="pipelex-test-threads", max_workers=1),
        )

        assert label == "inline"
        assert ran_on_a_loop is True
        assert probe_value == "caller's value"
        assert thread_name == threading.current_thread().name

    def test_what_an_inline_call_binds_stays_in_its_copy_of_the_context(self) -> None:
        async def bind_then_read() -> str | None:
            # Set and read in the one task, whose context the call would write into without its copy.
            _PROBE.set("caller's value")
            await WorkerThreads(name="pipelex-test-threads", max_workers=1).run(_set_the_probe, value="the call's value")
            return _PROBE.get()

        loop = _LoopWithoutThreadCallbacks()
        try:
            probe_value = loop.run_until_complete(asyncio.wait_for(bind_then_read(), timeout=_SIGNAL_TIMEOUT_SECONDS))
        finally:
            loop.close()

        assert probe_value == "caller's value"
