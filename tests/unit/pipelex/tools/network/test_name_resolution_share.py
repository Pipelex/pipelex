import asyncio
import socket
import threading
from collections.abc import Iterator

import httpcore
import pytest
from pytest_mock import MockerFixture

from pipelex import log
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment, DeliveryStatus, WebhookTarget
from pipelex.pipe_run.delivery_executor import DeliveryExecutor
from pipelex.tools.misc.file_fetch_utils import fetch_file_from_url_httpx
from pipelex.tools.network import name_resolver as name_resolver_module
from pipelex.tools.network.name_resolver import NameOwner, NameResolver, ProcessResolvers, RunKey, current_run_key
from pipelex.tools.network.ssrf_guard import resolve_to_allowed_ips

PUBLIC_IP = "93.184.216.34"
SLOW_SUFFIX = ".slow.example"
POOL_THREADS = 6
THREADS_PER_RUN = 2
# How long a request waits before giving up on a slow name; nothing here is asserted on how long anything took.
GIVE_UP_SECONDS = 0.05
# Ends a test that would otherwise hang; no passing test comes near it.
HANG_GUARD_SECONDS = 10.0


class _StubbedResolver:
    """Stands for ``socket.getaddrinfo``: a name under ``SLOW_SUFFIX`` holds its thread until released, any other answers at once."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.hosts_asked: list[str] = []
        self.threads_in_use = 0
        self.most_threads_in_use = 0
        self._lock = threading.Lock()

    def getaddrinfo(self, host: str, port: int, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:  # kw-only: ignore
        with self._lock:
            self.hosts_asked.append(host)
            self.threads_in_use += 1
            self.most_threads_in_use = max(self.most_threads_in_use, self.threads_in_use)
        try:
            if host.endswith(SLOW_SUFFIX):
                # Longer than any request waits, so that one kept waiting for this thread fails rather than gets it in time.
                self.release.wait(timeout=2 * HANG_GUARD_SECONDS)
            if host.startswith("unknown"):
                msg = "name or service not known"
                raise socket.gaierror(msg)
            return [(int(socket.AF_INET), int(socket.SOCK_STREAM), 6, "", (PUBLIC_IP, port))]
        finally:
            with self._lock:
                self.threads_in_use -= 1


async def _resolve(host: str, *, run: str | None, request: str | None = None, give_up_after: float = HANG_GUARD_SECONDS) -> list[str]:
    with log.context(request_id=request, pipeline_run_id=run):
        return await resolve_to_allowed_ips(host, port=80, timeout=give_up_after)


async def _give_up_on(*, hosts: list[str], run: str, stub: _StubbedResolver, threads_taken: int) -> None:
    """Have ``run`` ask for ``hosts``, wait until that took ``threads_taken`` more threads, and give up on every request."""
    threads_expected = stub.threads_in_use + threads_taken
    requests = [asyncio.ensure_future(_resolve(host, run=run)) for host in hosts]
    async with asyncio.timeout(HANG_GUARD_SECONDS):
        while stub.threads_in_use < threads_expected:  # ruff: ignore[async-busy-wait] - the stub counts on the resolver's threads
            await asyncio.sleep(0.001)
    for request in requests:
        request.cancel()
    outcomes = await asyncio.gather(*requests, return_exceptions=True)
    assert all(isinstance(outcome, asyncio.CancelledError) for outcome in outcomes)


def _slow_hosts(*, count: int) -> list[str]:
    return [f"files-{index_host}{SLOW_SUFFIX}" for index_host in range(count)]


@pytest.fixture
def stubbed_resolver(mocker: MockerFixture) -> Iterator[_StubbedResolver]:
    stub = _StubbedResolver()
    mocker.patch("socket.getaddrinfo", side_effect=stub.getaddrinfo)
    mocker.patch.object(name_resolver_module, "name_resolution_threads", return_value=POOL_THREADS)
    mocker.patch.object(name_resolver_module, "name_resolution_threads_per_run", return_value=THREADS_PER_RUN)
    mocker.patch.object(name_resolver_module, "_process_resolvers", ProcessResolvers())
    yield stub
    stub.release.set()


@pytest.mark.asyncio(loop_scope="class")
class TestNameResolutionShare:
    async def test_a_run_holds_its_share_until_its_resolutions_return(self, stubbed_resolver: _StubbedResolver) -> None:
        """A run's slow names hold its share of the threads and no more, and go on holding it after its requests gave up."""
        await _give_up_on(hosts=_slow_hosts(count=20), run="run-a", stub=stubbed_resolver, threads_taken=THREADS_PER_RUN)
        assert stubbed_resolver.threads_in_use == THREADS_PER_RUN

        with pytest.raises(httpcore.ConnectTimeout):
            await _resolve("waiting.example.com", run="run-a", give_up_after=GIVE_UP_SECONDS)
        assert stubbed_resolver.most_threads_in_use == THREADS_PER_RUN

        # Once they return, the run resolves names again, and the names it gave up on before their turn are never asked for.
        stubbed_resolver.release.set()
        assert await _resolve("files.example.com", run="run-a") == [PUBLIC_IP]
        assert len(stubbed_resolver.hosts_asked) == THREADS_PER_RUN + 1

        # And it got every one of its threads back: its slow names hold its whole share again.
        async with asyncio.timeout(HANG_GUARD_SECONDS):
            while stubbed_resolver.threads_in_use > 0:  # ruff: ignore[async-busy-wait] - the stub counts on the resolver's threads
                await asyncio.sleep(0.001)
        stubbed_resolver.release.clear()
        await _give_up_on(hosts=_slow_hosts(count=THREADS_PER_RUN), run="run-a", stub=stubbed_resolver, threads_taken=THREADS_PER_RUN)

    async def test_another_run_and_the_completion_callback_resolve_meanwhile(self, stubbed_resolver: _StubbedResolver, mocker: MockerFixture) -> None:
        """With one run's names slow, another run's fetch and the first run's own completion callback both go through."""
        mocker.patch(
            "httpcore._async.connection_pool.AutoBackend",
            side_effect=lambda: httpcore.AsyncMockBackend([b"HTTP/1.1 200 OK\r\n", b"Content-Length: 4\r\n", b"\r\n", b"file"]),
        )
        await _give_up_on(hosts=_slow_hosts(count=20), run="run-a", stub=stubbed_resolver, threads_taken=THREADS_PER_RUN)

        async with asyncio.timeout(HANG_GUARD_SECONDS):
            with log.context(pipeline_run_id="run-b"):
                assert await fetch_file_from_url_httpx("http://files.example.com/report.pdf") == b"file"
            await DeliveryExecutor().execute_host_delivery(
                None,
                storage_scope="",
                read_scope=None,
                pipeline_run_id="run-a",
                delivery_assignment=DeliveryAssignment(webhooks=[WebhookTarget(url="http://completion.example.com/done")]),
                status=DeliveryStatus.COMPLETED,
            )

        assert stubbed_resolver.hosts_asked[-2:] == ["files.example.com", "completion.example.com"]
        assert stubbed_resolver.threads_in_use == THREADS_PER_RUN

    async def test_the_completion_callback_resolves_when_runs_hold_every_thread(self, stubbed_resolver: _StubbedResolver) -> None:
        """Enough runs with slow names hold every thread of the runs' pool, and the deployment's own names still resolve."""
        for index_run in range(POOL_THREADS // THREADS_PER_RUN):
            await _give_up_on(hosts=_slow_hosts(count=THREADS_PER_RUN), run=f"run-{index_run}", stub=stubbed_resolver, threads_taken=THREADS_PER_RUN)
        assert stubbed_resolver.threads_in_use == POOL_THREADS

        with log.context(pipeline_run_id="run-0"):
            assert await resolve_to_allowed_ips("completion.example.com", port=80, timeout=HANG_GUARD_SECONDS, name_owner=NameOwner.DEPLOYMENT) == [
                PUBLIC_IP
            ]

    async def test_runs_ending_together_share_the_lookup_of_their_completion_callback(self, stubbed_resolver: _StubbedResolver) -> None:
        """The deployment's receiver is one host for every run, so runs that end together have it looked up once."""
        host = f"completion{SLOW_SUFFIX}"

        async def _resolve_receiver(*, run: str) -> list[str]:
            with log.context(pipeline_run_id=run):
                return await resolve_to_allowed_ips(host, port=80, timeout=HANG_GUARD_SECONDS, name_owner=NameOwner.DEPLOYMENT)

        requests = [asyncio.ensure_future(_resolve_receiver(run=f"run-{index_run}")) for index_run in range(60)]
        await asyncio.sleep(0)
        stubbed_resolver.release.set()

        assert await asyncio.gather(*requests) == [[PUBLIC_IP]] * len(requests)
        assert stubbed_resolver.hosts_asked == [host]

    @pytest.mark.parametrize(
        ("name_owner", "lookups_expected"),
        [
            pytest.param(NameOwner.DEPLOYMENT, 2, id="deployment"),
            pytest.param(NameOwner.RUN, 1, id="run"),
        ],
    )
    async def test_only_a_stalled_lookup_of_the_deployment_stops_being_joined(
        self, stubbed_resolver: _StubbedResolver, mocker: MockerFixture, name_owner: NameOwner, lookups_expected: int
    ) -> None:
        """A receiver whose lookup stalls is looked up afresh for the runs that end later; a run's stalled host holds one thread."""
        mocker.patch.object(name_resolver_module, "DEPLOYMENT_LOOKUP_JOINED_WITHIN_SECONDS", 0.0)
        host = f"files{SLOW_SUFFIX}"

        async def _resolve_host() -> list[str]:
            with log.context(pipeline_run_id="run-a"):
                return await resolve_to_allowed_ips(host, port=80, timeout=HANG_GUARD_SECONDS, name_owner=name_owner)

        requests = [asyncio.ensure_future(_resolve_host())]
        async with asyncio.timeout(HANG_GUARD_SECONDS):
            while stubbed_resolver.threads_in_use < 1:  # ruff: ignore[async-busy-wait] - the stub counts on the resolver's threads
                await asyncio.sleep(0.001)
        requests.append(asyncio.ensure_future(_resolve_host()))
        await asyncio.sleep(0)
        stubbed_resolver.release.set()

        assert await asyncio.gather(*requests) == [[PUBLIC_IP]] * 2
        assert stubbed_resolver.hosts_asked == [host] * lookups_expected

    async def test_a_run_naming_many_hosts_resolves_them_all(self, stubbed_resolver: _StubbedResolver) -> None:
        """A run naming far more hosts at once than its share of threads has each resolved, in turn."""
        hosts = [f"files-{index_host}.example.com" for index_host in range(300)]

        answers = await asyncio.gather(*(_resolve(host, run="run-a") for host in hosts))

        assert answers == [[PUBLIC_IP]] * len(hosts)
        assert sorted(stubbed_resolver.hosts_asked) == sorted(hosts)
        assert stubbed_resolver.most_threads_in_use <= THREADS_PER_RUN

    async def test_requests_of_one_run_for_one_host_share_its_lookup(self, stubbed_resolver: _StubbedResolver) -> None:
        """A host many of a run's values name is looked up once while they wait, and holds one of the run's threads."""
        host = f"files{SLOW_SUFFIX}"
        requests = [asyncio.ensure_future(_resolve(host, run="run-a")) for _ in range(50)]
        # Let every request ask for the host first, so that the run's other name finds what they hold.
        await asyncio.sleep(0)
        assert await _resolve("other.example.com", run="run-a") == [PUBLIC_IP]
        stubbed_resolver.release.set()

        assert await asyncio.gather(*requests) == [[PUBLIC_IP]] * len(requests)
        assert stubbed_resolver.hosts_asked.count(host) == 1

    @pytest.mark.parametrize(
        "nb_names_before",
        [
            pytest.param(0, id="given_a_thread"),
            pytest.param(THREADS_PER_RUN, id="waiting_for_a_thread"),
        ],
    )
    async def test_a_shared_lookup_outlives_a_request_that_gives_up(self, stubbed_resolver: _StubbedResolver, nb_names_before: int) -> None:
        """One request giving up on a lookup it shares leaves the others their answer, whether or not the lookup has its thread yet."""
        requests_before = [asyncio.ensure_future(_resolve(name, run="run-a")) for name in _slow_hosts(count=nb_names_before)]
        await asyncio.sleep(0)
        host = f"files{SLOW_SUFFIX}"
        patient_request = asyncio.ensure_future(_resolve(host, run="run-a"))
        with pytest.raises(httpcore.ConnectTimeout):
            await _resolve(host, run="run-a", give_up_after=GIVE_UP_SECONDS)
        stubbed_resolver.release.set()

        assert await patient_request == [PUBLIC_IP]
        assert await asyncio.gather(*requests_before) == [[PUBLIC_IP]] * nb_names_before
        assert sorted(stubbed_resolver.hosts_asked) == sorted([*_slow_hosts(count=nb_names_before), host])

    async def test_a_lookup_every_request_gave_up_on_is_not_joined(self, stubbed_resolver: _StubbedResolver) -> None:
        """A retry of a name given up on starts a lookup of its own rather than wait on the one still held."""
        host = f"files{SLOW_SUFFIX}"
        for _ in range(2):
            await _give_up_on(hosts=[host], run="run-a", stub=stubbed_resolver, threads_taken=1)

        assert stubbed_resolver.hosts_asked == [host, host]

    async def test_two_runs_never_share_a_lookup(self, stubbed_resolver: _StubbedResolver) -> None:
        """A run naming a host another run waits on has it looked up on a thread of its own."""
        host = f"files{SLOW_SUFFIX}"
        requests = [asyncio.ensure_future(_resolve(host, run=run)) for run in ("run-a", "run-b")]
        await asyncio.sleep(0)
        stubbed_resolver.release.set()

        assert await asyncio.gather(*requests) == [[PUBLIC_IP]] * 2
        assert stubbed_resolver.hosts_asked == [host, host]

    async def test_runs_of_two_requests_under_one_run_id_have_a_share_each(self, stubbed_resolver: _StubbedResolver) -> None:
        """A run id a caller chose names a run among that caller's alone: the same id on another request is another run."""
        slow_requests = [asyncio.ensure_future(_resolve(host, run="run-a", request="request-1")) for host in _slow_hosts(count=THREADS_PER_RUN)]
        await asyncio.sleep(0)

        assert await _resolve("files.example.com", run="run-a", request="request-2") == [PUBLIC_IP]
        stubbed_resolver.release.set()
        assert await asyncio.gather(*slow_requests) == [[PUBLIC_IP]] * THREADS_PER_RUN

    async def test_a_name_that_does_not_resolve_fails_every_request_waiting_on_it(self, stubbed_resolver: _StubbedResolver) -> None:
        """Each request sharing a lookup that fails gets its own connection error, and the run gets its thread back."""
        # As many names as the run has threads, so that a thread kept by a failed lookup leaves the run none.
        requests = [
            asyncio.ensure_future(_resolve(f"unknown-{index_host}{SLOW_SUFFIX}", run="run-a"))
            for index_host in range(THREADS_PER_RUN)
            for _ in range(3)
        ]
        await asyncio.sleep(0)
        stubbed_resolver.release.set()

        outcomes = await asyncio.gather(*requests, return_exceptions=True)

        assert all(isinstance(outcome, httpcore.ConnectError) for outcome in outcomes)
        assert await _resolve("files.example.com", run="run-a") == [PUBLIC_IP]

    async def test_a_thread_the_system_does_not_give_is_not_counted(self, stubbed_resolver: _StubbedResolver, mocker: MockerFixture) -> None:
        """A run whose lookups the pool could start no thread for holds none for them, and resolves the same names once threads are to be had."""
        slow_host = f"files{SLOW_SUFFIX}"
        await _give_up_on(hosts=[slow_host], run="run-a", stub=stubbed_resolver, threads_taken=1)
        refused_start = mocker.patch("threading.Thread.start", side_effect=RuntimeError("can't start new thread"))
        for index_host in range(THREADS_PER_RUN + 1):
            with pytest.raises(RuntimeError, match="can't start new thread"):
                await _resolve(f"refused-{index_host}.example.com", run="run-a")
        mocker.stop(refused_start)

        assert await _resolve("refused-0.example.com", run="run-a") == [PUBLIC_IP]
        assert stubbed_resolver.hosts_asked == [slow_host, "refused-0.example.com"]

    async def test_a_finished_lookup_is_answered_when_the_next_gets_no_thread(
        self, stubbed_resolver: _StubbedResolver, mocker: MockerFixture
    ) -> None:
        """The lookup that returns gives its answer whatever becomes of the run's next one, which fails rather than waits."""
        resolver = NameResolver(threads=2, threads_per_run=1, thread_name_prefix="test-name-resolution")
        run = RunKey(request_id=None, pipeline_run_id="run-a")
        first_answer = resolver.look_up(run=run, host=f"files{SLOW_SUFFIX}", port=80)
        next_answer = resolver.look_up(run=run, host="next.example.com", port=80)
        refused_start = mocker.patch("threading.Thread.start", side_effect=RuntimeError("can't start new thread"))
        stubbed_resolver.release.set()

        assert first_answer.result(timeout=HANG_GUARD_SECONDS) == [PUBLIC_IP]
        with pytest.raises(RuntimeError, match="can't start new thread"):
            next_answer.result(timeout=HANG_GUARD_SECONDS)
        mocker.stop(refused_start)
        # The run holds no thread for the lookup refused one, and it may hold only one: its next name still resolves.
        assert resolver.look_up(run=run, host="after.example.com", port=80).result(timeout=HANG_GUARD_SECONDS) == [PUBLIC_IP]

    async def test_work_outside_a_run_is_counted_by_its_request_else_together(self) -> None:
        """The run a name counts against is the log context's, else its request, else one count for all unbound work."""
        assert current_run_key() is None
        with log.context(request_id="request-1"):
            request_key = current_run_key()
            with log.context(pipeline_run_id="request-1"):
                run_key = current_run_key()
        assert request_key is not None
        assert run_key is not None
        assert request_key != run_key
