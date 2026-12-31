import asyncio
import os
import socket
import sys
import threading
import time
from typing import cast

import httpcore
import httpx
import pytest
from pytest_mock import MockerFixture

from pipelex.errors.security_target import SecurityTargetClass
from pipelex.tools.network import name_resolver as name_resolver_module
from pipelex.tools.network import ssrf_guard as ssrf_guard_module
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tools.network.name_resolver import NameOwner, ProcessResolvers, name_resolver_for
from pipelex.tools.network.ssrf_guard import SsrfGuardedBackend, SsrfGuardedTransport, resolve_to_allowed_ips


def _addrinfo(host_ip: str, port: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
    """Build a getaddrinfo-shaped result for a single resolved IP."""
    family = int(socket.AF_INET6 if ":" in host_ip else socket.AF_INET)
    return [(family, int(socket.SOCK_STREAM), 6, "", (host_ip, port))]


# Exits with 0 only when the child of a fork makes a resolver of its own, in place of its parent's.
_FORKING_PROGRAM = """
import os

from pipelex.tools.network.name_resolver import NameOwner, name_resolver_for

parent_resolver = name_resolver_for(name_owner=NameOwner.RUN)
child_pid = os.fork()
if child_pid == 0:
    os._exit(0 if name_resolver_for(name_owner=NameOwner.RUN) is not parent_resolver else 3)
_, status = os.waitpid(child_pid, 0)
if name_resolver_for(name_owner=NameOwner.RUN) is not parent_resolver:
    raise SystemExit("the parent lost its own resolver")
if (exit_code := os.waitstatus_to_exitcode(status)) != 0:
    raise SystemExit(f"the child kept its parent's resolver, or failed: exit code {exit_code}")
"""


@pytest.mark.asyncio(loop_scope="class")
class TestSsrfGuard:
    async def test_resolve_returns_all_public_ips_in_order(self, mocker: MockerFixture) -> None:
        # Every vetted IP is returned (not just the first) so the caller can fall back.
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 443) + _addrinfo("8.8.8.8", 443)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        assert await resolve_to_allowed_ips("example.com", port=443) == ["93.184.216.34", "8.8.8.8"]

    @pytest.mark.parametrize(
        ("resolved_ips", "target_class"),
        [
            pytest.param(["169.254.169.254"], SecurityTargetClass.METADATA, id="private"),
            # A host resolving to both a public and a private IP is itself a rebinding signal: the whole connection is
            # refused rather than the public one cherry-picked, and the disallowed address classifies the refusal.
            pytest.param(["93.184.216.34", "127.0.0.1"], SecurityTargetClass.LOOPBACK, id="mixed_public_and_private"),
        ],
    )
    async def test_resolve_blocks_a_disallowed_resolution(
        self, mocker: MockerFixture, resolved_ips: list[str], target_class: SecurityTargetClass
    ) -> None:
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return [addr_info for resolved_ip in resolved_ips for addr_info in _addrinfo(resolved_ip, 80)]

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        with pytest.raises(SsrfBlockedError) as exc_info:
            await resolve_to_allowed_ips("attacker.example", port=80)
        # The refusal states the class of what the name resolved to, for its security event. The host is part of a URL the
        # runtime did not choose, a run's input or a caller's callback, so no message names it, nor any address.
        assert exc_info.value.security_target_class == target_class
        for unnamed in ["attacker.example", *resolved_ips]:
            assert unnamed not in str(exc_info.value)

    @pytest.mark.parametrize(
        ("host", "target_class"),
        [
            ("10.0.0.5", SecurityTargetClass.PRIVATE),
            ("127.0.0.1", SecurityTargetClass.LOOPBACK),
            ("localhost", SecurityTargetClass.LOOPBACK),
            ("metadata.google.internal", SecurityTargetClass.METADATA),
            ("169.254.7.7", SecurityTargetClass.LINK_LOCAL),
        ],
    )
    async def test_resolve_blocks_literal_private_host(self, host: str, target_class: SecurityTargetClass) -> None:
        # A literal private IP never needs resolution — blocked by the cheap rule, classified for the security event, and
        # never named by the refusal's message.
        with pytest.raises(SsrfBlockedError) as exc_info:
            await resolve_to_allowed_ips(host, port=80)
        assert exc_info.value.security_target_class == target_class
        assert host not in str(exc_info.value)

    async def test_resolution_failure_maps_to_connect_error(self, mocker: MockerFixture) -> None:
        # A genuine DNS failure is not a security event — surface httpx's usual connect error.
        mocker.patch("socket.getaddrinfo", side_effect=socket.gaierror("name or service not known"))
        with pytest.raises(httpcore.ConnectError) as exc_info:
            await resolve_to_allowed_ips("nonexistent.invalid", port=80)
        assert "nonexistent.invalid" not in str(exc_info.value)

    @pytest.mark.parametrize(
        ("connect_timeout", "configured_timeout"),
        [
            pytest.param(0.01, 10.0, id="bounded_by_the_connect_timeout"),
            pytest.param(None, 0.01, id="bounded_by_the_configured_deadline_without_a_connect_timeout"),
        ],
    )
    async def test_resolution_timeout_maps_to_connect_timeout(
        self, mocker: MockerFixture, connect_timeout: float | None, configured_timeout: float
    ) -> None:
        # A slow resolver surfaces as httpcore.ConnectTimeout (→ httpx.ConnectTimeout), not an unbounded hang.
        def slow(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            time.sleep(0.2)
            return _addrinfo("93.184.216.34", 80)

        mocker.patch("socket.getaddrinfo", side_effect=slow)
        mocker.patch.object(ssrf_guard_module, "name_resolution_timeout_seconds", return_value=configured_timeout)
        with pytest.raises(httpcore.ConnectTimeout):
            await resolve_to_allowed_ips("slow.example", port=80, timeout=connect_timeout)

    async def test_names_are_resolved_off_the_default_executor(self, mocker: MockerFixture) -> None:
        """A resolution runs on the resolver's own threads, so a slow one never holds a default-executor thread."""
        resolving_threads: list[str] = []

        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            resolving_threads.append(threading.current_thread().name)
            return _addrinfo("93.184.216.34", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        await resolve_to_allowed_ips("public.example", port=80, timeout=1.0)

        (thread_name,) = resolving_threads
        assert thread_name.startswith("pipelex-name-resolution")

    async def test_a_name_given_up_on_while_waiting_for_a_pool_thread_is_never_looked_up(self, mocker: MockerFixture) -> None:
        """A name whose request gave up before a thread of the pool was free is dropped, never asked of the system resolver."""
        release_resolutions = threading.Event()
        hosts_asked: list[str] = []

        def stalled(host: str, *_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            hosts_asked.append(host)
            release_resolutions.wait(timeout=20.0)
            return _addrinfo("93.184.216.34", 80)

        mocker.patch("socket.getaddrinfo", side_effect=stalled)
        mocker.patch.object(name_resolver_module, "name_resolution_threads", return_value=2)
        # More than the pool has threads, so that the names wait for the pool rather than for their run's share.
        mocker.patch.object(name_resolver_module, "name_resolution_threads_per_run", return_value=8)
        mocker.patch.object(name_resolver_module, "_process_resolvers", ProcessResolvers())
        try:
            started = [asyncio.ensure_future(resolve_to_allowed_ips(f"started-{index_name}.example", port=80)) for index_name in range(2)]
            async with asyncio.timeout(10.0):
                while len(hosts_asked) < len(started):  # ruff: ignore[async-busy-wait] - the stub counts on the resolver's threads
                    await asyncio.sleep(0.001)
            for index_name in range(2):
                with pytest.raises(httpcore.ConnectTimeout):
                    await resolve_to_allowed_ips(f"given-up-{index_name}.example", port=80, timeout=0.01)
        finally:
            release_resolutions.set()

        assert await asyncio.gather(*started) == [["93.184.216.34"]] * len(started)
        # Behind the names given up on in the pool's queue: once it is answered, their turn has passed.
        assert await resolve_to_allowed_ips("next.example", port=80) == ["93.184.216.34"]
        assert sorted(hosts_asked) == ["next.example", "started-0.example", "started-1.example"]

    @pytest.mark.parametrize(
        ("name_owner", "setting"),
        [
            (NameOwner.RUN, "name_resolution_threads"),
            (NameOwner.RUN, "name_resolution_threads_per_run"),
            (NameOwner.DEPLOYMENT, "callback_name_resolution_threads"),
        ],
    )
    async def test_the_resolver_follows_the_configured_thread_counts(self, name_owner: NameOwner, setting: str, mocker: MockerFixture) -> None:
        """A resolver made before the configuration was loaded, or under another one, is made again with the configured counts."""
        mocker.patch.object(name_resolver_module, "_process_resolvers", ProcessResolvers())
        setting_mock = mocker.patch.object(name_resolver_module, setting, return_value=3)
        first_resolver = name_resolver_for(name_owner=name_owner)
        assert name_resolver_for(name_owner=name_owner) is first_resolver

        setting_mock.return_value = 5
        second_resolver = name_resolver_for(name_owner=name_owner)

        assert second_resolver is not first_resolver
        assert 5 in {second_resolver.threads, second_resolver.threads_per_run}

    async def test_forgotten_resolvers_are_made_again(self, mocker: MockerFixture) -> None:
        """What a forked child does with its parent's resolvers: it drops them, and its first resolution makes others."""
        process_resolvers = ProcessResolvers()
        mocker.patch.object(name_resolver_module, "_process_resolvers", process_resolvers)
        parent_resolver = name_resolver_for(name_owner=NameOwner.RUN)

        process_resolvers.forget()

        assert name_resolver_for(name_owner=NameOwner.RUN) is not parent_resolver

    @pytest.mark.skipif(not hasattr(os, "fork"), reason="the system has no fork")
    async def test_a_forked_child_makes_its_own_resolvers(self) -> None:
        """A forked child, which has none of its parent's threads, drops the parent's resolvers and makes its own."""
        # In a process of its own, since the one running the tests has threads, which a fork does not carry over.
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", _FORKING_PROGRAM, stderr=asyncio.subprocess.PIPE)
        _, errors = await process.communicate()
        assert process.returncode == 0, errors.decode()

    async def test_connect_falls_back_across_vetted_ips(self, mocker: MockerFixture) -> None:
        # First vetted IP is unreachable; the guard must fall back to the next vetted IP.
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 80) + _addrinfo("8.8.8.8", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        mock_inner = mocker.AsyncMock(spec=httpcore.AsyncNetworkBackend)
        sentinel = mocker.Mock(spec=httpcore.AsyncNetworkStream)
        mock_inner.connect_tcp.side_effect = [httpcore.ConnectError("first down"), sentinel]
        backend = SsrfGuardedBackend(cast("httpcore.AsyncNetworkBackend", mock_inner))

        result = await backend.connect_tcp("multi.example", 80, timeout=1.0)

        assert result is sentinel
        assert mock_inner.connect_tcp.await_count == 2
        assert mock_inner.connect_tcp.call_args_list[0].kwargs["host"] == "93.184.216.34"
        assert mock_inner.connect_tcp.call_args_list[1].kwargs["host"] == "8.8.8.8"

    async def test_connect_raises_when_all_vetted_ips_fail(self, mocker: MockerFixture) -> None:
        # When every vetted candidate fails, the last connect error propagates.
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 80) + _addrinfo("8.8.8.8", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        mock_inner = mocker.AsyncMock(spec=httpcore.AsyncNetworkBackend)
        mock_inner.connect_tcp.side_effect = [httpcore.ConnectError("a down"), httpcore.ConnectError("b down")]
        backend = SsrfGuardedBackend(cast("httpcore.AsyncNetworkBackend", mock_inner))

        with pytest.raises(httpcore.ConnectError):
            await backend.connect_tcp("multi.example", 80, timeout=1.0)
        assert mock_inner.connect_tcp.await_count == 2

    async def test_connect_shares_timeout_budget_across_fallback(self, mocker: MockerFixture) -> None:
        # The single connect timeout bounds DNS + every fallback dial together, so a later
        # attempt sees the REMAINING budget, not a fresh full timeout (which would let a
        # multi-IP host balloon to (N+1)x the configured timeout).
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 80) + _addrinfo("8.8.8.8", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        timeouts_seen: list[float | None] = []
        sentinel = mocker.Mock(spec=httpcore.AsyncNetworkStream)

        def record(*, timeout: float | None, **_kwargs: object) -> object:
            timeouts_seen.append(timeout)
            if len(timeouts_seen) == 1:
                time.sleep(0.05)  # consume real time so the shared deadline shrinks measurably
                err_msg = "first down"
                raise httpcore.ConnectError(err_msg)
            return sentinel

        mock_inner = mocker.AsyncMock(spec=httpcore.AsyncNetworkBackend)
        mock_inner.connect_tcp.side_effect = record
        backend = SsrfGuardedBackend(cast("httpcore.AsyncNetworkBackend", mock_inner))

        result = await backend.connect_tcp("multi.example", 80, timeout=1.0)

        assert result is sentinel
        assert len(timeouts_seen) == 2
        assert timeouts_seen[0] is not None
        assert timeouts_seen[1] is not None
        assert timeouts_seen[1] < timeouts_seen[0] <= 1.0

    async def test_transport_aborts_request_to_private_resolution(self, mocker: MockerFixture) -> None:
        # Drive a real httpx client through the guarded transport: the request must
        # abort before any socket opens, with the typed security error.
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("169.254.169.254", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        async with httpx.AsyncClient(transport=SsrfGuardedTransport()) as client:
            with pytest.raises(SsrfBlockedError):
                await client.post("http://attacker.example/cb", json={"ping": 1})
