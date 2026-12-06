"""DNS-rebinding-safe httpx transport for outbound URLs the runtime did not choose.

A request-time literal-IP check (``is_disallowed_host``) cannot stop SSRF via DNS
rebinding: ``https://attacker.example/cb`` passes validation, but its A record can
resolve to ``169.254.169.254`` / a private range by the time the worker fires the
request. :class:`SsrfGuardedTransport` closes that gap by re-resolving the host at
connect time, checking every candidate IP against the shared rule, and connecting
to a *vetted* IP (so a rebind between the check and the socket open is impossible).

On the pinned ``httpx`` 0.28.1 / ``httpcore`` 1.0.9, the connect happens in the
network backend's ``connect_tcp(host, port, ...)``, while TLS SNI / cert
verification and the ``Host`` header keep using the origin hostname (httpcore
derives ``server_hostname`` from the origin, not from what ``connect_tcp``
dials — see ``httpcore._async.connection.AsyncHTTPConnection._connect``). Wrapping
the backend therefore vets the destination IP without disturbing TLS or routing.
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import TYPE_CHECKING

import httpcore
import httpx
from typing_extensions import override

from pipelex.config import name_resolution_threads, name_resolution_timeout_seconds
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tools.network.host_rules import classify_disallowed_host, is_disallowed_host, is_disallowed_ip

if TYPE_CHECKING:
    from collections.abc import Iterable

    from httpcore import SOCKET_OPTION


_resolver_pool: ThreadPoolExecutor | None = None
_resolver_pool_threads = 0
_resolver_pool_lock = threading.Lock()


def forget_parent_resolver_pool() -> None:
    """In a forked child, drop the parent's pool, whose threads the child does not have, so its first resolution makes one."""
    global _resolver_pool, _resolver_pool_threads, _resolver_pool_lock  # ruff: ignore[global-statement] - the process's one pool, reset in a forked child
    _resolver_pool = None
    _resolver_pool_threads = 0
    _resolver_pool_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=forget_parent_resolver_pool)


def name_resolver_pool() -> ThreadPoolExecutor:
    """The process's pool for resolving outbound host names, with the number of threads the loaded configuration sets.

    ``socket.getaddrinfo`` blocks its thread until the system resolver answers or gives up, and nothing can stop it
    early: a deadline on the await frees the request, never the thread. On the event loop's default executor, which
    ``loop.getaddrinfo`` uses, a name whose servers stall would hold a thread that storage reads and worker-thread work
    wait on; on a pool of its own it holds one of these threads alone. One pool serves every event loop of the process.

    The pool is made on first use and made again when the configured number of threads changes, as when a host boots
    the runtime after a first resolution or boots it again with another configuration; the pool it replaces finishes
    the resolutions it holds, and its threads end once nothing refers to it. A forked child makes its own (:func:`forget_parent_resolver_pool`).
    """
    global _resolver_pool, _resolver_pool_threads  # ruff: ignore[global-statement] - the process's one pool, made on first use
    threads = name_resolution_threads()
    with _resolver_pool_lock:
        if _resolver_pool is None or _resolver_pool_threads != threads:
            # A pool replaced is left to finish what it holds and to end its threads once nothing refers to it: shutting it
            # down here would refuse a resolution another event loop is just handing it.
            _resolver_pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="pipelex-name-resolution")
            _resolver_pool_threads = threads
        return _resolver_pool


async def resolve_to_allowed_ips(
    host: str,
    *,
    port: int,
    timeout: float | None = None,  # ruff: ignore[async-function-with-timeout] — propagates httpcore's connect timeout to bound DNS resolution
) -> list[str]:
    """Resolve ``host`` and return every IP that passes the disallowed-host rule.

    Raises :class:`SsrfBlockedError` when ``host`` is a literal disallowed host or
    resolves to *any* disallowed (private/loopback/metadata) address — a mixed
    public/private resolution is itself a rebinding signal, so the whole
    connection is refused rather than cherry-picking the allowed records. Every IP
    in the returned list is vetted, so the caller may dial any of them (and fall
    back across them) with no rebind window.

    A plain DNS-resolution failure is mapped to :class:`httpcore.ConnectError`,
    and a resolution that exceeds ``timeout`` to :class:`httpcore.ConnectTimeout`,
    so httpx surfaces them as the usual connect errors rather than security
    errors. Bounding resolution by ``timeout`` keeps the httpx connect timeout
    covering DNS too — stock httpcore resolves inside the same deadline, but here
    resolution happens in a separate step. ``[runtime.network]
    name_resolution_timeout_seconds`` bounds it as well, so a resolution with no
    connect timeout still ends.

    The name is resolved on a thread pool of its own (:func:`name_resolver_pool`),
    never on the event loop's default executor.
    """
    # No message names the host: it is part of a URL the runtime did not choose, a run's input or a callback the caller
    # gave, and a message reaches the operator's diagnostics and the logs. The refusal's code says what was refused.
    if is_disallowed_host(host):
        msg = "Refusing to connect: the destination is a disallowed (private/loopback/metadata) address."
        raise SsrfBlockedError(msg).with_security_target_class(classify_disallowed_host(host))
    loop = asyncio.get_running_loop()
    # Every resolution has a deadline, the smaller of the connect timeout and the configured one, and runs on the
    # resolver's own pool: one still waiting for a thread when its deadline passes is dropped without taking one.
    resolution_timeout = name_resolution_timeout_seconds() if timeout is None else min(timeout, name_resolution_timeout_seconds())
    getaddrinfo_future = loop.run_in_executor(name_resolver_pool(), partial(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM))
    try:
        addr_infos = await asyncio.wait_for(getaddrinfo_future, timeout=resolution_timeout)
    except socket.gaierror as exc:
        msg = "Could not resolve the destination host."
        raise httpcore.ConnectError(msg) from exc
    except TimeoutError as exc:
        msg = "Timed out resolving the destination host."
        raise httpcore.ConnectTimeout(msg) from exc
    resolved_ips = [str(addr_info[4][0]) for addr_info in addr_infos]
    # Fail closed: if resolution yielded no address to vet, refuse rather than
    # fall through. getaddrinfo raises on failure today, but the guard's contract
    # is "return vetted IPs or raise" — never return an unvetted destination.
    if not resolved_ips:
        msg = "Refusing to connect: the destination host resolved to no addresses."
        raise SsrfBlockedError(msg)
    disallowed_ips = [resolved_ip for resolved_ip in resolved_ips if is_disallowed_ip(resolved_ip)]
    if disallowed_ips:
        msg = "Refusing to connect: the destination host resolved to a disallowed (private/loopback/metadata) address."
        # The first disallowed address classifies the refusal for its security event, which never names the address.
        raise SsrfBlockedError(msg).with_security_target_class(classify_disallowed_host(disallowed_ips[0]))
    return resolved_ips


class SsrfGuardedBackend(httpcore.AsyncNetworkBackend):
    """Wraps another network backend, vetting the destination IP before connecting.

    Only ``connect_tcp`` carries the guard — it is the sole DNS-resolving entry
    point for http(s) origins, and httpcore calls it for every new connection, so
    each redirect hop to a new origin is vetted too. ``connect_unix_socket`` / ``sleep``
    delegate unchanged.
    """

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner

    @override
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        # ``timeout`` bounds the WHOLE connect (DNS + every fallback dial), matching
        # stock httpcore semantics — not each attempt separately, which would let a
        # multi-IP host balloon to (N+1)x the configured timeout. Track a single
        # monotonic deadline and hand each step only the time left in the budget.
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        vetted_ips = await resolve_to_allowed_ips(host, port=port, timeout=timeout)
        # Every IP is pre-vetted, so dialing any literal is rebind-safe (getaddrinfo
        # on an IP literal does no DNS). Try them in order and fall back on connect
        # failure, restoring the multi-address resilience (dual-stack / multiple A
        # records) that pinning to a single IP would lose.
        last_exc: httpcore.ConnectError | httpcore.ConnectTimeout | None = None
        for vetted_ip in vetted_ips:
            remaining = None if deadline is None else max(0.0, deadline - loop.time())
            try:
                return await self._inner.connect_tcp(
                    host=vetted_ip,
                    port=port,
                    timeout=remaining,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_exc = exc
        # vetted_ips is never empty (resolve_to_allowed_ips raises otherwise), so the
        # loop ran at least once and a connect error was recorded for every candidate.
        assert last_exc is not None
        raise last_exc

    @override
    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    @override
    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class SsrfGuardedTransport(httpx.AsyncHTTPTransport):
    """An :class:`httpx.AsyncHTTPTransport` that vets every destination IP at connect.

    Use for any outbound request to a URL the runtime did not choose: webhook
    delivery, and the fetch helper that reads the bytes behind a value's URL. The
    transport re-resolves the host at connect time and refuses private/metadata
    destinations, raising :class:`SsrfBlockedError`. Because the check runs per
    connection, a client that follows redirects has every new-origin hop vetted.

    Passing a transport to an httpx client turns off its ``HTTP(S)_PROXY``
    handling. The guard needs that: through a proxy it would only ever see the
    proxy's own address.
    """

    def __init__(self) -> None:
        super().__init__()
        # httpx 0.28.1 exposes no public seam to inject a network backend, so wrap
        # the connection pool's backend in place (before any connection is built).
        self._pool._network_backend = SsrfGuardedBackend(self._pool._network_backend)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
