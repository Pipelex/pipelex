import asyncio
import socket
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


@pytest.mark.asyncio(loop_scope="class")
class TestSsrfGuard:
    async def test_resolve_returns_public_ip(self, mocker: MockerFixture) -> None:
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 443)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        assert await resolve_to_allowed_ips("example.com", port=443) == ["93.184.216.34"]

    async def test_resolve_returns_all_public_ips_in_order(self, mocker: MockerFixture) -> None:
        # Every vetted IP is returned (not just the first) so the caller can fall back.
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 443) + _addrinfo("8.8.8.8", 443)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        assert await resolve_to_allowed_ips("example.com", port=443) == ["93.184.216.34", "8.8.8.8"]

    async def test_resolve_blocks_private_resolution(self, mocker: MockerFixture) -> None:
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("169.254.169.254", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        with pytest.raises(SsrfBlockedError) as exc_info:
            await resolve_to_allowed_ips("attacker.example", port=80)
        # The refusal states the class of what the name resolved to, for its security event. The host is part of a URL the
        # runtime did not choose, a run's input or a caller's callback, so no message names it, nor the address.
        assert exc_info.value.security_target_class == SecurityTargetClass.METADATA
        assert "attacker.example" not in str(exc_info.value)
        assert "169.254.169.254" not in str(exc_info.value)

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

    async def test_resolve_blocks_mixed_public_and_private(self, mocker: MockerFixture) -> None:
        # A host resolving to both a public and a private IP is itself a rebinding
        # signal — refuse the whole connection rather than cherry-pick the public one.
        def fake(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return _addrinfo("93.184.216.34", 80) + _addrinfo("127.0.0.1", 80)

        mocker.patch("socket.getaddrinfo", side_effect=fake)
        with pytest.raises(SsrfBlockedError) as exc_info:
            await resolve_to_allowed_ips("rebind.example", port=80)
        # The disallowed address among the answers classifies the refusal, not the public one beside it.
        assert exc_info.value.security_target_class == SecurityTargetClass.LOOPBACK

    async def test_resolution_failure_maps_to_connect_error(self, mocker: MockerFixture) -> None:
        # A genuine DNS failure is not a security event — surface httpx's usual connect error.
        mocker.patch("socket.getaddrinfo", side_effect=socket.gaierror("name or service not known"))
        with pytest.raises(httpcore.ConnectError) as exc_info:
            await resolve_to_allowed_ips("nonexistent.invalid", port=80)
        assert "nonexistent.invalid" not in str(exc_info.value)

    async def test_resolution_timeout_maps_to_connect_timeout(self, mocker: MockerFixture) -> None:
        # DNS resolution is bounded by the connect timeout; a slow resolver surfaces as
        # httpcore.ConnectTimeout (→ httpx.ConnectTimeout), not an unbounded hang.
        def slow(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            time.sleep(0.2)
            return _addrinfo("93.184.216.34", 80)

        mocker.patch("socket.getaddrinfo", side_effect=slow)
        with pytest.raises(httpcore.ConnectTimeout):
            await resolve_to_allowed_ips("slow.example", port=80, timeout=0.01)

    async def test_a_resolution_without_a_connect_timeout_still_ends(self, mocker: MockerFixture) -> None:
        """The configured resolution deadline bounds a resolution whose request set no connect timeout."""

        def slow(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            time.sleep(0.2)
            return _addrinfo("93.184.216.34", 80)

        mocker.patch("socket.getaddrinfo", side_effect=slow)
        mocker.patch.object(ssrf_guard_module, "name_resolution_timeout_seconds", return_value=0.01)
        with pytest.raises(httpcore.ConnectTimeout):
            await resolve_to_allowed_ips("slow.example", port=80, timeout=None)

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

    async def test_slow_resolutions_leave_the_default_executor_free(self, mocker: MockerFixture) -> None:
        """While every resolver thread waits on a stalled name, work on the default executor still runs at once."""
        release_resolutions = threading.Event()

        def stalled(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            release_resolutions.wait(timeout=5.0)
            return _addrinfo("93.184.216.34", 80)

        mocker.patch("socket.getaddrinfo", side_effect=stalled)
        mocker.patch.object(name_resolver_module, "name_resolution_threads", return_value=2)
        mocker.patch.object(name_resolver_module, "_process_resolvers", ProcessResolvers())
        loop = asyncio.get_running_loop()
        try:
            resolutions = [
                asyncio.ensure_future(resolve_to_allowed_ips(f"stalled-{index_name}.example", port=80, timeout=0.05)) for index_name in range(4)
            ]
            default_executor_answer = await asyncio.wait_for(loop.run_in_executor(None, lambda: "free"), timeout=1.0)
            for resolution in resolutions:
                with pytest.raises(httpcore.ConnectTimeout):
                    await resolution
        finally:
            release_resolutions.set()
        assert default_executor_answer == "free"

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

    async def test_a_forked_child_makes_its_own_resolvers(self, mocker: MockerFixture) -> None:
        """A forked child, which has none of its parent's threads, drops the parent's resolvers and makes its own."""
        process_resolvers = ProcessResolvers()
        mocker.patch.object(name_resolver_module, "_process_resolvers", process_resolvers)
        parent_resolver = name_resolver_for(name_owner=NameOwner.RUN)

        process_resolvers.forget()

        assert name_resolver_for(name_owner=NameOwner.RUN) is not parent_resolver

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
