"""Each caller has a share of the `method_ref` fetches a process runs or queues, and each request waits a bounded time.

The method-fetch pool runs a few fetches at once and queues the rest. A caller past `max_per_caller` fetches running or
waiting is answered 429 `runtime.unavailable` while other callers are still served, and a request whose whole fetch,
its wait for a thread included, outlasts `deadline_seconds` is answered 503 `runtime.unavailable`, its waiting fetch
withdrawn. Both answers name the `method_fetches` dependency.
"""

import asyncio
import threading
from collections.abc import Callable
from http import HTTPStatus

import httpx
import pytest
from fastapi import FastAPI
from mthds.protocol.problem.registry import CoreCode
from pipelex.methods.exceptions import MethodFetchError
from pipelex.system.caller_identity import CallerIdentity
from pipelex.tools.misc.async_utils import WorkerThreads
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.exceptions import RunnerRequestError
from pipelex_api.method_source import METHOD_FETCHES, METHOD_FETCHES_DEPENDENCY, FetchedMethod, MethodFetches
from pipelex_api.routes import router as api_router
from tests.unit._constants import STUB_METHOD_ADDRESS

_METHOD_REF = f"{STUB_METHOD_ADDRESS}@v0.1.0"
_CALLER = "caller-one"
_OTHER_CALLER = "caller-two"
#: How long a held fetch waits to be released before it gives up, which bounds a regression's run.
_HOLD_SECONDS = 10.0
_REQUEST_TIMEOUT_SECONDS = 30.0
#: A deadline far past any fetch these tests let end, and one short enough to pass while a fetch is held.
_LONG_DEADLINE_SECONDS = 60.0
_SHORT_DEADLINE_SECONDS = 0.3


def _held_fetch(*, release: threading.Event, started: threading.Semaphore, fetched: FetchedMethod) -> Callable[..., FetchedMethod]:
    """A fetch that waits for `release`, signalling `started` as it begins, then returns `fetched`."""

    def _fetch(method_ref: str, *, caller_identity: CallerIdentity) -> FetchedMethod:  # noqa: ARG001
        started.release()
        if not release.wait(timeout=_HOLD_SECONDS):
            msg = "the held fetch was never released"
            raise AssertionError(msg)
        return fetched

    return _fetch


_POLL_SECONDS = 0.01


async def _wait_until(condition: Callable[[], bool]) -> None:
    for _poll in range(int(_REQUEST_TIMEOUT_SECONDS / _POLL_SECONDS)):
        if condition():
            return
        await asyncio.sleep(_POLL_SECONDS)
    msg = "the condition never held"
    raise AssertionError(msg)


class TestMethodFetchShares:
    @pytest.mark.asyncio
    async def test_a_caller_past_its_share_is_answered_429_while_another_caller_is_served(self, mocker: MockerFixture):
        release = threading.Event()
        started = threading.Semaphore(0)
        fetched: FetchedMethod = mocker.MagicMock(spec=FetchedMethod)
        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=_held_fetch(release=release, started=started, fetched=fetched))
        fetches = MethodFetches(
            threads=WorkerThreads(name="test-method-fetch", max_workers=1), max_per_caller=2, deadline_seconds=_LONG_DEADLINE_SECONDS
        )

        running = asyncio.create_task(fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_CALLER)))
        waiting = asyncio.create_task(fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_CALLER)))
        other = asyncio.create_task(fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_OTHER_CALLER)))
        try:
            await _wait_until(lambda: fetches.in_flight(caller_id=_CALLER) == 2 and fetches.in_flight(caller_id=_OTHER_CALLER) == 1)
            with pytest.raises(RunnerRequestError) as refused:
                await fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_CALLER))
        finally:
            release.set()
        results = await asyncio.wait_for(asyncio.gather(running, waiting, other), timeout=_REQUEST_TIMEOUT_SECONDS)

        assert refused.value.own_error_code == CoreCode.RUNTIME_UNAVAILABLE
        assert refused.value.answered_status == HTTPStatus.TOO_MANY_REQUESTS
        assert refused.value.given_params == {"dependency": METHOD_FETCHES_DEPENDENCY}
        assert results == [fetched, fetched, fetched]
        await _wait_until(lambda: fetches.in_flight(caller_id=_CALLER) == 0 and fetches.in_flight(caller_id=_OTHER_CALLER) == 0)

    @pytest.mark.asyncio
    async def test_a_fetch_past_its_deadline_is_answered_503_and_a_waiting_one_is_withdrawn(self, mocker: MockerFixture):
        release = threading.Event()
        started = threading.Semaphore(0)
        fetched: FetchedMethod = mocker.MagicMock(spec=FetchedMethod)
        fetch_mock = mocker.patch(
            "pipelex_api.method_source.fetched_method", side_effect=_held_fetch(release=release, started=started, fetched=fetched)
        )
        fetches = MethodFetches(
            threads=WorkerThreads(name="test-method-fetch", max_workers=1), max_per_caller=8, deadline_seconds=_SHORT_DEADLINE_SECONDS
        )

        running = asyncio.create_task(fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_CALLER)))
        waiting = asyncio.create_task(fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_CALLER)))
        try:
            outcomes = await asyncio.wait_for(asyncio.gather(running, waiting, return_exceptions=True), timeout=_REQUEST_TIMEOUT_SECONDS)
            # The waiting fetch was withdrawn at once, while the running one still holds its thread and its caller's count.
            await _wait_until(lambda: fetches.in_flight(caller_id=_CALLER) == 1)
        finally:
            release.set()

        for outcome in outcomes:
            assert isinstance(outcome, RunnerRequestError)
            assert outcome.own_error_code == CoreCode.RUNTIME_UNAVAILABLE
            assert outcome.answered_status is None
            assert outcome.given_params == {"dependency": METHOD_FETCHES_DEPENDENCY}
        await _wait_until(lambda: fetches.in_flight(caller_id=_CALLER) == 0)
        assert fetch_mock.call_count == 1

    @pytest.mark.asyncio
    async def test_a_failed_fetch_gives_its_share_back(self, mocker: MockerFixture):
        def _failing_fetch(method_ref: str, *, caller_identity: CallerIdentity) -> FetchedMethod:  # noqa: ARG001
            msg = f"Failed to fetch method '{method_ref}': the repository did not answer"
            raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=method_ref)

        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=_failing_fetch)
        fetches = MethodFetches(
            threads=WorkerThreads(name="test-method-fetch", max_workers=1), max_per_caller=1, deadline_seconds=_LONG_DEADLINE_SECONDS
        )

        for _attempt in range(3):
            with pytest.raises(MethodFetchError):
                await fetches.fetch(method_ref=_METHOD_REF, caller_identity=CallerIdentity(user_id=_CALLER))
            await _wait_until(lambda: fetches.in_flight(caller_id=_CALLER) == 0)

    @pytest.mark.asyncio
    async def test_the_routes_answer_a_caller_past_its_share_with_429(self, mocker: MockerFixture):
        release = threading.Event()
        started = threading.Semaphore(0)
        fetched: FetchedMethod = mocker.MagicMock(spec=FetchedMethod)
        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=_held_fetch(release=release, started=started, fetched=fetched))
        mocker.patch.object(METHOD_FETCHES, "max_per_caller", 1)
        app = FastAPI()
        app.include_router(api_router, prefix="/v1")
        register_exception_handlers(app)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runner") as client:
            held = asyncio.create_task(client.post("/v1/validate", json={"method_ref": _METHOD_REF}))
            try:
                assert await asyncio.to_thread(started.acquire, True, _HOLD_SECONDS), "the first fetch never started"
                refused = await asyncio.wait_for(client.post("/v1/resolve", json={"method_ref": _METHOD_REF}), timeout=_REQUEST_TIMEOUT_SECONDS)
            finally:
                release.set()
            await asyncio.wait_for(held, timeout=_REQUEST_TIMEOUT_SECONDS)

        assert refused.status_code == HTTPStatus.TOO_MANY_REQUESTS, refused.text
        assert refused.json()["code"] == "runtime.unavailable"
        assert refused.json()["status"] == HTTPStatus.TOO_MANY_REQUESTS
