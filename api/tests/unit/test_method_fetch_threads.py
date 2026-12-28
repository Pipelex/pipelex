"""A `method_ref` fetch runs off the event loop, in a pool of its own that bounds how many fetches run at once.

A fetch reaches blocking git calls, a remote lookup, a clone and the reads of the package out of it, which take as long
as the repository takes to answer. Were a route to run it on the event loop, one slow fetch would hold up every other
request the process serves, `/health` included; and without a bound, a burst of fetches would start as many clones at
once. Every route taking a `method_ref` goes through `fetched_method_async`: the run routes through `_run_source`, and
`/validate` and the crate routes through `select_request_method`.
"""

import asyncio
import threading

import httpx
import pytest
from fastapi import FastAPI
from mthds.protocol.problem.registry import CoreCode
from pipelex.methods.exceptions import MethodFetchError
from pipelex.system.caller_identity import CallerIdentity
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.method_source import METHOD_FETCH_MAX_THREADS, METHOD_FETCH_THREADS, FetchedMethod, fetched_method_async
from pipelex_api.routes import router as api_router
from pipelex_api.routes.health import router as health_router
from tests.unit._constants import STUB_METHOD_ADDRESS

_METHOD_REF = f"{STUB_METHOD_ADDRESS}@v0.1.0"
#: How long a stalled fetch waits to be released before it gives up, which bounds a regression's run.
_STALL_TIMEOUT_SECONDS = 10.0
_REQUEST_TIMEOUT_SECONDS = 30.0
#: How long a test lets the event loop run to show that something did not happen in that time.
_SETTLE_SECONDS = 0.3


class TestMethodFetchThreads:
    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/v1/execute", {}),
            ("/v1/start", {}),
            ("/v1/validate", {}),
            ("/v1/resolve", {}),
            ("/v1/codegen", {"kind": "types", "target": "ts-zod"}),
            ("/v1/pipe-io", {}),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_stalled_fetch_holds_up_no_other_request(self, mocker: MockerFixture, path: str, body: dict[str, str]):
        entered = threading.Event()
        release = threading.Event()
        thread_names: list[str] = []

        def _stalled_fetch(method_ref: str, *, caller_identity: CallerIdentity) -> FetchedMethod:  # noqa: ARG001
            thread_names.append(threading.current_thread().name)
            entered.set()
            if not release.wait(timeout=_STALL_TIMEOUT_SECONDS):
                msg = "the stalled fetch was never released"
                raise AssertionError(msg)
            msg = f"Failed to fetch method '{method_ref}': the repository did not answer"
            raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=method_ref)

        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=_stalled_fetch)
        app = FastAPI()
        app.include_router(api_router, prefix="/v1")
        app.include_router(health_router)
        register_exception_handlers(app)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runner") as client:
            stalled = asyncio.create_task(client.post(path, json={**body, "method_ref": _METHOD_REF}))
            assert await asyncio.to_thread(entered.wait, _STALL_TIMEOUT_SECONDS), "the fetch never started"
            try:
                health = await asyncio.wait_for(client.get("/health"), timeout=_REQUEST_TIMEOUT_SECONDS)
                assert not stalled.done(), "the stalled request answered before its fetch was released"
            finally:
                release.set()
            answer = await asyncio.wait_for(stalled, timeout=_REQUEST_TIMEOUT_SECONDS)

        assert health.status_code == 200, health.text
        assert answer.status_code == 502, answer.text
        assert answer.json()["code"] == "method.fetch_failed"
        assert len(thread_names) == 1
        assert thread_names[0].startswith(METHOD_FETCH_THREADS.name), f"the fetch ran on {thread_names[0]}, not in the method-fetch pool"

    @pytest.mark.asyncio
    async def test_at_most_the_pool_size_of_fetches_run_at_once(self, mocker: MockerFixture):
        counter_lock = threading.Lock()
        pool_full = threading.Event()
        release = threading.Event()
        running = 0
        peak = 0
        fetched: FetchedMethod = mocker.MagicMock(spec=FetchedMethod)

        def _counting_fetch(method_ref: str, *, caller_identity: CallerIdentity) -> FetchedMethod:  # noqa: ARG001
            nonlocal running, peak
            with counter_lock:
                running += 1
                peak = max(peak, running)
                if running == METHOD_FETCH_MAX_THREADS:
                    pool_full.set()
            try:
                if not release.wait(timeout=_STALL_TIMEOUT_SECONDS):
                    msg = "the fetches were never released"
                    raise AssertionError(msg)
                return fetched
            finally:
                with counter_lock:
                    running -= 1

        mocker.patch("pipelex_api.method_source.fetched_method", side_effect=_counting_fetch)
        fetches = [
            asyncio.create_task(fetched_method_async(method_ref=f"{_METHOD_REF}-{index}", caller_identity=CallerIdentity(user_id=f"caller-{index}")))
            for index in range(2 * METHOD_FETCH_MAX_THREADS)
        ]
        try:
            assert await asyncio.to_thread(pool_full.wait, _STALL_TIMEOUT_SECONDS), "the pool never filled"
            # The event loop keeps running while every thread of the pool is busy, and no fetch past the bound starts.
            await asyncio.sleep(_SETTLE_SECONDS)
            assert peak == METHOD_FETCH_MAX_THREADS
            assert not any(fetch.done() for fetch in fetches)
        finally:
            release.set()
        results = await asyncio.wait_for(asyncio.gather(*fetches), timeout=_REQUEST_TIMEOUT_SECONDS)

        assert results == [fetched] * (2 * METHOD_FETCH_MAX_THREADS)
        assert peak == METHOD_FETCH_MAX_THREADS
