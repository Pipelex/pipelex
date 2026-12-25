"""The threads that resolve outbound host names, shared out so that one run's slow names never hold them all.

``socket.getaddrinfo`` blocks its thread until the system resolver answers or gives up, and nothing can stop it early: a
deadline on the await frees the request, never the thread. So a thread is counted against the run whose name it resolves
from the moment the run is given it until the resolution really returns, whatever became of the requests that asked for
it, and a run holds at most ``[runtime.network] name_resolution_threads_per_run`` of them: its further names wait for one
of its own threads to return, while the other threads keep resolving the other runs' names.

**Two pools.** The names a run gives (:attr:`NameOwner.RUN`), the URLs its values carry and its caller's webhooks, are
resolved on ``name_resolution_threads`` threads. The names the deployment itself gives (:attr:`NameOwner.DEPLOYMENT`), the
receiver of its completion callback, are resolved on ``callback_name_resolution_threads`` threads of their own, so that
however many runs wait on slow names, their ends are still notified.

**Which run.** The run is the one the log context names (:mod:`pipelex.tools.log.log_context`), which every entry into a
run binds, in the process that serves it as in a worker. It is named by its run id and the id of the request that asked
for it together (:class:`RunKey`): a caller may choose a run id, which another caller, or its own later run, may choose
too. Work done for a request before its run has an id is counted against the request, and work done outside both, such as
a script's own fetch, shares one count.

**One lookup per name within a run.** Requests of one run that name the same host and port while it is being resolved
share that lookup, so a host many of a run's values name holds one thread. Such lookups are never shared between runs: a
run would then wait on another's slow lookup rather than on its own. The deployment's names are the same for every run, so
all runs share their lookups, and runs that end together have the receiver of their completion callback resolved once. They
join one only in its first moments (:data:`DEPLOYMENT_LOOKUP_JOINED_WITHIN_SECONDS`), so that a lookup that stalls does not
hold back the runs that end after it. A run's own requests join its lookup at any age, so that a stalled host holds one of
the run's threads and not its whole share.
"""

import os
import socket
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from enum import StrEnum
from typing import NamedTuple

from pipelex.config import callback_name_resolution_threads, name_resolution_threads, name_resolution_threads_per_run
from pipelex.tools.log.log_context import get_log_context

DEPLOYMENT_LOOKUP_JOINED_WITHIN_SECONDS = 1.0
"""How long after it starts a lookup of one of the deployment's names is still joined; past it, a request starts a fresh one."""


class NameOwner(StrEnum):
    """Who gave the URL whose host name is resolved, which decides the threads it is resolved on."""

    RUN = "run"
    """A run: a value's URL, or a webhook its caller registered."""
    DEPLOYMENT = "deployment"
    """The deployment: a webhook of the host's own, such as its completion callback."""


class RunKey(NamedTuple):
    """What the threads are counted against: a run of a request, or a request whose run has no id yet."""

    request_id: str | None
    pipeline_run_id: str | None


class _Lookup:
    """One host and port to resolve, and the answer each request waiting on it was given."""

    def __init__(self, *, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.answers: list[Future[list[str]]] = []
        self.started_at: float | None = None
        """When a thread started resolving it, by the monotonic clock; ``None`` while it waits for one."""
        self.is_withdrawn = False
        """Whether the pool refused it: the pool may have queued it all the same, and must then leave it alone."""

    @property
    def is_wanted(self) -> bool:
        """Whether a request still waits on it: a request that gives up cancels its answer."""
        return any(not answer.cancelled() for answer in self.answers)

    def may_be_joined(self, *, within_seconds: float | None) -> bool:
        """Whether one more request may wait on it: one still does, and it started at most ``within_seconds`` ago, if given."""
        if not self.is_wanted:
            return False
        return within_seconds is None or self.started_at is None or time.monotonic() - self.started_at < within_seconds

    def add_answer(self) -> Future[list[str]]:
        answer: Future[list[str]] = Future()
        self.answers.append(answer)
        return answer

    def resolve(self) -> list[str]:
        """The addresses the system resolver gives for the host, blocking this thread until it answers or gives up."""
        return [str(addr_info[4][0]) for addr_info in socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)]

    def give_answers(self, *, addresses: list[str], failure: Exception | None) -> None:
        """Give every request still waiting the addresses, or the failure when there is one."""
        for answer in self.answers:
            if not answer.set_running_or_notify_cancel():
                continue
            if failure is not None:
                answer.set_exception(failure)
            else:
                answer.set_result(addresses)


class _RunShare:
    """What one run holds of the pool: its threads, its lookups by host and port, and those waiting for one of its threads."""

    def __init__(self) -> None:
        self.threads_held = 0
        self.lookups: dict[tuple[str, int], _Lookup] = {}
        self.waiting: deque[_Lookup] = deque()

    def forget(self, *, lookup: _Lookup) -> None:
        """Drop a lookup nobody may join any more, unless a later one took its place."""
        if self.lookups.get((lookup.host, lookup.port)) is lookup:
            del self.lookups[lookup.host, lookup.port]

    def next_waiting(self) -> _Lookup | None:
        """The first waiting lookup a request still wants, or ``None``; those before it, given up on, are dropped."""
        while self.waiting:
            lookup = self.waiting.popleft()
            if lookup.is_wanted:
                return lookup
            self.forget(lookup=lookup)
        return None


class NameResolver:
    """A pool of threads resolving host names, of which one run holds at most ``threads_per_run`` at a time.

    It serves every event loop of the process: an answer is a :class:`concurrent.futures.Future`, which each loop wraps.
    ``joined_within_seconds`` is how long after it starts a lookup may be joined, at any age when ``None``.
    """

    def __init__(self, *, threads: int, threads_per_run: int, thread_name_prefix: str, joined_within_seconds: float | None = None) -> None:
        self.threads = threads
        self.threads_per_run = threads_per_run
        self.joined_within_seconds = joined_within_seconds
        self._pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix=thread_name_prefix)
        self._shares: dict[RunKey | None, _RunShare] = {}
        self._lock = threading.Lock()

    def threads_held(self, *, run: RunKey | None) -> int:
        """How many threads the run holds: those given to its lookups whose resolution has not returned."""
        with self._lock:
            share = self._shares.get(run)
            return share.threads_held if share is not None else 0

    def look_up(self, *, run: RunKey | None, host: str, port: int) -> Future[list[str]]:
        """Have ``host`` resolved for ``run``, on a thread of the pool once the run may hold one more.

        Args:
            run: What the thread is counted against (:func:`current_run_key`).
            host: The host name.
            port: The port the addresses are asked for.

        Returns:
            The answer: the addresses, or the error the system resolver raised. Cancelling it gives up on it, and a
            lookup nobody waits on any more is dropped if it has not started.

        Raises:
            RuntimeError: The pool takes no work, as when the system gives the process no more threads. The run holds no
                thread for it.
        """
        with self._lock:
            share = self._shares.setdefault(run, _RunShare())
            lookup = share.lookups.get((host, port))
            if lookup is not None and lookup.may_be_joined(within_seconds=self.joined_within_seconds):
                return lookup.add_answer()
            # A lookup every request gave up on is not joined: this request gets a fresh one, as a retry expects.
            # Neither is one that has run too long to be joined, which still answers the requests it has.
            lookup = _Lookup(host=host, port=port)
            answer = lookup.add_answer()
            share.lookups[host, port] = lookup
            if share.threads_held < self.threads_per_run:
                share.threads_held += 1
                try:
                    self._hand_to_pool(run=run, share=share, lookup=lookup)
                except RuntimeError:
                    self._return_thread(run=run, share=share)
                    raise
            else:
                # The oldest given up on go now, so that a run whose threads stay held keeps no growing list of them.
                while share.waiting and not share.waiting[0].is_wanted:
                    share.forget(lookup=share.waiting.popleft())
                share.waiting.append(lookup)
            return answer

    def _hand_to_pool(self, *, run: RunKey | None, share: _RunShare, lookup: _Lookup) -> None:
        """Have the pool run a lookup its run already holds a thread for. The caller holds the lock.

        Raises:
            RuntimeError: The pool takes no work. The lookup is withdrawn, and the thread is the caller's to return.
        """
        try:
            self._pool.submit(self._run_lookup, run=run, share=share, lookup=lookup)
        except RuntimeError:
            # A pool that could not start a thread has queued the lookup before raising, for whichever thread comes next.
            lookup.is_withdrawn = True
            share.forget(lookup=lookup)
            raise

    def _return_thread(self, *, run: RunKey | None, share: _RunShare) -> None:
        """Count one thread fewer against the run. The caller holds the lock."""
        share.threads_held -= 1
        if share.threads_held == 0:
            del self._shares[run]

    def _run_lookup(self, *, run: RunKey | None, share: _RunShare, lookup: _Lookup) -> None:
        """Resolve a lookup on this thread, hand the thread the run held to its next lookup, then give the answers."""
        addresses: list[str] = []
        failure: Exception | None = None
        with self._lock:
            if lookup.is_withdrawn:
                return
            # Read under the lock, and the lookup forgotten with it, so that no request joins one that is not to be resolved.
            is_wanted = lookup.is_wanted
            if is_wanted:
                lookup.started_at = time.monotonic()
            else:
                share.forget(lookup=lookup)
        if is_wanted:
            try:
                addresses = lookup.resolve()
            except Exception as exc:  # ruff: ignore[blind-except]
                # Unbounded code: the system resolver raises its own errors, and Python's encoding of the name others.
                # Each goes to the requests waiting on the lookup, which would otherwise wait out their deadline.
                failure = exc
        refusals: list[tuple[_Lookup, RuntimeError]] = []
        with self._lock:
            # From here nobody joins this lookup, so the answers below are all of them.
            share.forget(lookup=lookup)
            while (next_lookup := share.next_waiting()) is not None:
                try:
                    # Behind what the other runs already handed the pool, rather than resolved on this thread now.
                    self._hand_to_pool(run=run, share=share, lookup=next_lookup)
                    break
                except RuntimeError as exc:
                    refusals.append((next_lookup, exc))
            else:
                self._return_thread(run=run, share=share)
        lookup.give_answers(addresses=addresses, failure=failure)
        for refused_lookup, refusal in refusals:
            refused_lookup.give_answers(addresses=[], failure=refusal)


def current_run_key() -> RunKey | None:
    """What a name resolved in this context is counted against: the run, else the request, else ``None``, one shared count."""
    log_context = get_log_context()
    if log_context is None or (log_context.request_id is None and log_context.pipeline_run_id is None):
        return None
    return RunKey(request_id=log_context.request_id, pipeline_run_id=log_context.pipeline_run_id)


def share_key_for(*, name_owner: NameOwner) -> RunKey | None:
    """What a name ``name_owner`` gives is counted against here: the current run, and one share of them all for the deployment."""
    match name_owner:
        case NameOwner.RUN:
            return current_run_key()
        case NameOwner.DEPLOYMENT:
            return None


class ProcessResolvers:
    """The process's resolvers, one per :class:`NameOwner`, each made on first use.

    A resolver is made again when the configured numbers of threads change, as when a host boots the runtime after a first
    resolution or boots it again with another configuration. The one it replaces finishes the lookups it holds, and its
    threads end once nothing refers to it: shutting it down would refuse a lookup another event loop is handing it.
    """

    def __init__(self) -> None:
        self._resolvers: dict[NameOwner, NameResolver] = {}
        self._lock = threading.Lock()

    def resolver_for(self, *, name_owner: NameOwner) -> NameResolver:
        match name_owner:
            case NameOwner.RUN:
                threads = name_resolution_threads()
                threads_per_run = name_resolution_threads_per_run()
                thread_name_prefix = "pipelex-name-resolution"
                joined_within_seconds = None
            case NameOwner.DEPLOYMENT:
                # Every run names the same receiver here, the deployment's own: one share, of every thread (`share_key_for`).
                threads = callback_name_resolution_threads()
                threads_per_run = threads
                thread_name_prefix = "pipelex-callback-name-resolution"
                joined_within_seconds = DEPLOYMENT_LOOKUP_JOINED_WITHIN_SECONDS
        with self._lock:
            resolver = self._resolvers.get(name_owner)
            if resolver is None or (resolver.threads, resolver.threads_per_run) != (threads, threads_per_run):
                resolver = NameResolver(
                    threads=threads,
                    threads_per_run=threads_per_run,
                    thread_name_prefix=thread_name_prefix,
                    joined_within_seconds=joined_within_seconds,
                )
                self._resolvers[name_owner] = resolver
            return resolver

    def forget(self) -> None:
        """Drop every resolver, and the lock, which a fork can copy while another thread held it."""
        self._resolvers = {}
        self._lock = threading.Lock()


_process_resolvers = ProcessResolvers()

if hasattr(os, "register_at_fork"):
    # A forked child has none of its parent's threads, so its first resolution makes resolvers of its own.
    os.register_at_fork(after_in_child=_process_resolvers.forget)


def name_resolver_for(*, name_owner: NameOwner) -> NameResolver:
    """The process's resolver for the names ``name_owner`` gives, with the numbers of threads the loaded configuration sets."""
    return _process_resolvers.resolver_for(name_owner=name_owner)
