"""Fetch-on-miss for address-based method references.

When a bundle references another method by address (``github.com/...->domain.pipe``) and no
installed method matches, this module bridges the miss: it fetches the package by reference
(honoring ``@<tag>``, through the same grammar, bounds, and tag-only rules as a direct CLI
fetch), installs it into the installed-methods store (``~/.mthds/methods/``) with its fetch
provenance recorded, and hands it back so library loading can proceed.

A runtime that serves callers (the API server, `runs_methods_for_callers`) installs what it fetches into a store of its
own instead (:func:`runtime_methods_store`), ``pipelex/fetched-methods/`` in the user's cache directory, one directory per package keyed by
the package's address and the commit fetched, so two packages sharing a name never share a directory, nor do two versions
of one package. There, a reference is answered by its own copy (`pipelex.methods.fetched_references`), so what one
request fetches never decides the version another request's reference runs: a ``@<tag>`` is resolved to its commit, asked
of its repository again once ``TAG_CHECK_SECONDS`` have passed, and loads that commit's copy, fetched when the store does
not hold it; when the repository cannot be reached, the copy the tag last named is used. A reference pinning no tag keeps
the first copy an unpinned reference fetched. The person's ``~/.mthds/methods/``, laid out as the ``mthds`` CLI installer
lays it out, is still read there but never written.

An installed copy answers a ``@<tag>`` only when it is that tag (:func:`_is_at_tag`). The installed layout holds one copy
per method name, so where the runtime keeps no store of its own, a reference pinning another tag than the installed copy's
is refused, naming the remedy. A miss that cannot be bridged — fetch disabled, an unfetchable address, a failed fetch —
raises a diagnostic that names the address and the remedy; it is never a silent pass.

A load can also be handed methods directories of its own, holding the packages a request ships
with its bundle under `.mthds/methods/<name>/`. They are looked up first, by the same manifest
identity, and only searched, never written (:func:`find_vendored_method`).

What fetching costs is bounded (`pipelex.methods.fetch_limits`): one load fetches at most
`MAX_FETCHES_PER_LOAD` packages, refused all together before any fetch when it would need more
(:func:`addresses_to_fetch`), and starts no fetch once `LOAD_FETCH_SECONDS` have passed since its first
(:class:`LoadFetches`), a fetch under way running to its own time limits;
at most `MAX_CONCURRENT_FETCHES` fetches run at once in the process, whatever load asked for them,
their turns shared out between the callers waiting (`pipelex.methods.fetch_turns`);
a reference whose fetch failed is answered with that failure for `FAILED_FETCH_RETRY_SECONDS`
before it is fetched again, and so is every reference to its repository at the same tag when the
repository itself could not be fetched, or at any tag when it did not answer; and the copies fetched on a miss are kept within a bound in the store
(`pipelex.methods.fetched_copies`). Before a fetch waits for its turn, the work policy is told how many
its caller has running or waiting (`WorkPlace.METHOD_FETCH_QUEUE`).
"""

import asyncio
import hashlib
import os
import shutil
import tempfile
import threading
from collections.abc import Awaitable, Callable, Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import monotonic, time_ns
from typing import NamedTuple, TypeVar

from pipelex import log
from pipelex.cli.installed_methods import (
    InstalledMethod,
    discover_installed_methods,
    find_method_by_full_address,
    find_methods_by_full_address,
    install_method_package,
)
from pipelex.config import METHODS_FETCH_ON_MISS_ENV_VAR, is_method_fetch_on_miss_enabled, is_pipe_func_sandbox_hosted, runs_methods_for_callers
from pipelex.methods.exceptions import (
    MethodDependencyFetchError,
    MethodFetchBoundsReachedError,
    MethodFetchDisabledError,
    MethodFetchError,
    MethodFetchesDeferred,
    MethodInstallError,
    MethodRefError,
    MethodRefParseError,
    MethodStructuresRefusedError,
)
from pipelex.methods.fetch_limits import (
    FAILED_FETCH_RETRY_SECONDS,
    LOAD_FETCH_SECONDS,
    MAX_CONCURRENT_FETCHES,
    MAX_FETCHES_PER_LOAD,
    TAG_CHECK_TIMEOUT_SECONDS,
)
from pipelex.methods.fetch_turns import FetchTurn, FetchTurns
from pipelex.methods.fetched_copies import bound_fetched_copies, mark_fetched_copy_used
from pipelex.methods.fetched_references import (
    HeldCopy,
    bound_references,
    find_copy_at_commit,
    find_held_copy,
    forget_reference,
    mark_held_copy_used,
    put_off_check,
    record_reference,
    reference_key,
)
from pipelex.methods.fetching import fetch_method_package
from pipelex.methods.method_ref import MethodRef, looks_like_method_ref, parse_method_ref
from pipelex.methods.remote_commit import LS_REMOTE_TIMEOUT_SECONDS, find_remote_commit_sha, no_such_commit_error
from pipelex.methods.structures_check import describe_structured_content_violations, scan_structured_content_classes
from pipelex.system.caller_identity import get_current_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.telemetry.otel_constants import OTelLogAttr
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.log.log_fields import USER_ACTION_FIELD
from pipelex.tools.misc.async_utils import WorkerThreads, loop_takes_callbacks_from_other_threads

_T = TypeVar("_T")

# The remedy every refusal ends with. It names no directory: on a host, the runtime's own store is not the caller's to write.
MANUAL_INSTALL_HINT = "install the package where this runtime runs (for example with `mthds install <address>`)"

# The remedy a caller can always apply, a hosted one included: the bundle carries the package, which the runtime then
# finds before its own store, beside a bundle on disk as in a bundle sent over HTTP.
VENDORING_HINT = "ship the package with the bundle under `.mthds/methods/<name>/`"

_SHIP_OR_INSTALL_HINT = f"Ship the packages with the bundle under `.mthds/methods/<name>/`, or {MANUAL_INSTALL_HINT}."


# The directory, in this user's cache directory, of the store a runtime that serves callers installs fetched packages into.
RUNTIME_METHODS_STORE_DIR_NAME = "fetched-methods"
_CACHE_DIR_NAME = "pipelex"
_XDG_CACHE_HOME_ENV_VAR = "XDG_CACHE_HOME"

# How many hexadecimal characters of the digest of a package's address name its directories in the runtime's store.
_ADDRESS_DIGEST_CHARS = 16


def runtime_methods_store() -> Path | None:
    """The store this runtime installs the packages it fetches into, when it is not the person's ``~/.mthds/methods/``.

    A runtime that serves callers (`runs_methods_for_callers`) keeps a store of its own, ``pipelex/fetched-methods/`` in
    the user's cache directory (``$XDG_CACHE_HOME`` when it names an absolute path, else ``~/.cache``), so what one
    caller's fetch installs can never take the place of another package, and the person's store, which the ``mthds`` CLI
    installer also writes, is left as that installer lays it out. It is a cache, which a deployment never mounts read-only
    as it may mount the configuration directory. None for a person's own tools, which install into ``~/.mthds/methods/``.
    """
    if not runs_methods_for_callers():
        return None
    cache_home = os.environ.get(_XDG_CACHE_HOME_ENV_VAR)
    cache_root = Path(cache_home) if cache_home and Path(cache_home).is_absolute() else Path.home() / ".cache"
    return cache_root / _CACHE_DIR_NAME / RUNTIME_METHODS_STORE_DIR_NAME


def runtime_store_dir_name(*, name: str, full_address: str, commit_sha: str) -> str:
    """The directory of a fetched package in the runtime's store, keyed by its full address and the commit fetched.

    The package's name leads for whoever reads the store; the digest of its case-folded full address and the commit
    make the key, so two packages sharing a name, or two commits of one package, never share a directory.
    """
    address_digest = hashlib.sha256(full_address.casefold().encode("utf-8")).hexdigest()[:_ADDRESS_DIGEST_CHARS]
    return f"{name}-{address_digest}-{commit_sha}"


# The fetches running at once in the process, across every load: a fetch waits for its turn within its load's time.
_FETCH_TURNS = FetchTurns(max_running=MAX_CONCURRENT_FETCHES)


class _RepositoryKey(NamedTuple):
    """What one failure to fetch a repository answers for: the repository, case-folded as GitHub matches it, at one tag, None
    being its default branch, or at every one of them.
    """

    folded_repository: str
    tag: str | None
    is_every_tag: bool = False


def _repository_key(*, ref: MethodRef, is_every_tag: bool = False) -> _RepositoryKey:
    return _RepositoryKey(folded_repository=ref.repo_address.casefold(), tag=None if is_every_tag else ref.tag, is_every_tag=is_every_tag)


def _fetch_failed_message(*, ref: MethodRef, reason: str) -> str:
    return (
        f"Method '{ref.ref_str}' is referenced but not installed, and fetching it failed: {reason} "
        f"Correct the address or the tag, {VENDORING_HINT}, or {MANUAL_INSTALL_HINT}."
    )


def _with_retry_time(*, message: str) -> str:
    return f"{message} This runtime fetches it again {FAILED_FETCH_RETRY_SECONDS} seconds after the failed fetch."


class _FailedFetches:
    """The references whose fetch failed lately, each with the error it raised, raised again without a fetch, and the
    repositories that could not be fetched lately, each with the reason, which answers every reference to them at the same tag,
    or at any tag when the repository did not answer.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # reference key -> (when the fetch failed, on the monotonic clock; the error it raised)
        self._failures: dict[str, tuple[float, MethodRefError]] = {}
        # repository key -> (when its fetch failed, on the monotonic clock; why, naming no package of it)
        self._repository_failures: dict[_RepositoryKey, tuple[float, str]] = {}

    def recent_failure(self, *, ref: MethodRef) -> MethodRefError | None:
        """The error a fetch of `ref` raised less than `FAILED_FETCH_RETRY_SECONDS` ago, or None."""
        key = reference_key(ref=ref)
        with self._lock:
            failure = self._failures.get(key)
            if failure is None:
                return None
            failed_at, error = failure
            if monotonic() - failed_at >= FAILED_FETCH_RETRY_SECONDS:
                del self._failures[key]
                return None
            return error

    def recent_repository_failure(self, *, ref: MethodRef) -> MethodRefError | None:
        """The error of `ref` when its repository, at its tag, could not be fetched for another reference as recently, or None."""
        with self._lock:
            failures = [self._repository_failures.get(_repository_key(ref=ref, is_every_tag=is_every_tag)) for is_every_tag in (False, True)]
        recent_reason = next(
            (failure[1] for failure in failures if failure is not None and monotonic() - failure[0] < FAILED_FETCH_RETRY_SECONDS), None
        )
        if recent_reason is None:
            return None
        reason = f"its repository could not be fetched a moment ago: {recent_reason}"
        return MethodDependencyFetchError(_with_retry_time(message=_fetch_failed_message(ref=ref, reason=reason)))

    def record(self, *, ref: MethodRef, error: MethodRefError, repository_failure: str | None = None, is_every_tag: bool = False) -> None:
        now = monotonic()
        with self._lock:
            self._failures = {key: failure for key, failure in self._failures.items() if now - failure[0] < FAILED_FETCH_RETRY_SECONDS}
            self._failures[reference_key(ref=ref)] = (now, error)
            self._repository_failures = {
                key: failure for key, failure in self._repository_failures.items() if now - failure[0] < FAILED_FETCH_RETRY_SECONDS
            }
            if repository_failure is not None:
                self._repository_failures[_repository_key(ref=ref, is_every_tag=is_every_tag)] = (now, repository_failure)

    def forget_all(self) -> None:
        with self._lock:
            self._failures = {}
            self._repository_failures = {}


_FAILED_FETCHES = _FailedFetches()


def forget_failed_fetches() -> None:
    """Forget every failed fetch, so the next miss of each reference is fetched again at once."""
    _FAILED_FETCHES.forget_all()


def _recent_failure(*, ref: MethodRef) -> MethodRefError | None:
    """The error that answers `ref` without a fetch: its own fetch failed lately, or its repository could not be fetched.

    A repository's failure never answers a tag whose copy the store holds: that copy does, once the tag cannot be checked.
    """
    own_failure = _FAILED_FETCHES.recent_failure(ref=ref)
    if own_failure is not None:
        return own_failure
    repository_failure = _FAILED_FETCHES.recent_repository_failure(ref=ref)
    return None if repository_failure is None or _is_tag_check(ref=ref) else repository_failure


def _raise_recent_failure(*, ref: MethodRef) -> None:
    """Raise the error that answers `ref` without a fetch, when there is one, rather than fetch it."""
    recent_failure = _recent_failure(ref=ref)
    if recent_failure is not None:
        raise recent_failure.with_traceback(None)


class LoadFetches:
    """The fetches one library load made on a miss, held to the load's bounds: a count, and a time from its first fetch.

    Attributes:
        batch: The address-based aliases of the load's batch of bundles, which name its bounds when the load runs again
            under `fetching_off_the_load`; empty for a load standing alone.
    """

    def __init__(self, *, batch: frozenset[str] | None = None) -> None:
        self.batch: frozenset[str] = batch or frozenset()
        self._fetch_count = 0
        self._tag_check_count = 0
        self._deadline: float | None = None
        self._relied_on_copies: set[Path] = set()

    def rely_on(self, *, method_dir: Path) -> None:
        """Record that the load resolves a package to the installed copy at `method_dir`, which its fetches never remove."""
        self._relied_on_copies.add(method_dir)

    @property
    def relied_on_copies(self) -> frozenset[Path]:
        """The installed copies the load resolves packages to, found before its fetches or installed by them."""
        return frozenset(self._relied_on_copies)

    def claim(self, *, ref: MethodRef, is_tag_check: bool = False) -> float:
        """Count one more fetch of the load, the fetch of `ref`, and return the seconds the load has left to fetch.

        The check of a tag whose copy the store holds (`is_tag_check`) is counted apart, to the same bound, so that checks
        never take the place of the fetch of a package the runtime does not hold, and waits `TAG_CHECK_TIMEOUT_SECONDS` at
        most, since the load can run that copy.

        Raises:
            MethodFetchBoundsReachedError: The load already fetched `MAX_FETCHES_PER_LOAD` packages, or spent its
                `LOAD_FETCH_SECONDS` of fetching.
        """
        now = monotonic()
        if self._deadline is None:
            self._deadline = now + LOAD_FETCH_SECONDS
        if (self._tag_check_count if is_tag_check else self._fetch_count) >= MAX_FETCHES_PER_LOAD:
            msg = (
                f"Method '{ref.ref_str}' is referenced but not installed, and this load already fetched {MAX_FETCHES_PER_LOAD} packages, "
                f"as many as one load fetches. {_SHIP_OR_INSTALL_HINT}"
            )
            raise MethodFetchBoundsReachedError(msg)
        seconds_left = self._deadline - now
        if seconds_left <= 0:
            raise MethodFetchBoundsReachedError(_out_of_fetch_time_message(ref=ref))
        if is_tag_check:
            self._tag_check_count += 1
            return min(seconds_left, TAG_CHECK_TIMEOUT_SECONDS)
        self._fetch_count += 1
        return seconds_left


def _out_of_fetch_time_message(*, ref: MethodRef) -> str:
    return (
        f"Method '{ref.ref_str}' is referenced but not installed, and this load spent its {LOAD_FETCH_SECONDS} seconds of fetching "
        f"before it could fetch it. {_SHIP_OR_INSTALL_HINT}"
    )


@contextmanager
def _asking_for_a_turn() -> Generator[FetchTurn, None, None]:
    """Ask for the turn of one fetch, for the current caller, and end it when the block ends, whether or not it came.

    Raises:
        WorkRefusedError: The work policy refuses the fetches the caller has running or waiting, this one included.
    """
    caller_identity = get_current_caller_identity()
    turn = _FETCH_TURNS.ask(caller_id=caller_identity.user_id if caller_identity is not None else None)
    try:
        check_work(place=WorkPlace.METHOD_FETCH_QUEUE, amounts={WorkMeasure.ITEMS: turn.caller_fetch_count}, caller_identity=caller_identity)
        yield turn
    finally:
        _FETCH_TURNS.end(turn=turn)


def too_many_fetches_message(*, full_address: str, fetch_count: int) -> str:
    """The refusal of a load that would fetch more packages than one load fetches, given for each of them."""
    return (
        f"Method '{full_address}' is referenced but not installed, and the method calls {fetch_count} packages by address that this "
        f"runtime does not hold, more than the {MAX_FETCHES_PER_LOAD} one load fetches, so it fetches none of them. {_SHIP_OR_INSTALL_HINT}"
    )


class _LookupAddress(NamedTuple):
    """The address a reference is looked up by, with the parsed reference or the reason it did not parse."""

    address: str
    ref: MethodRef | None
    parse_error: MethodRefParseError | None


def _lookup_address(*, full_address: str) -> _LookupAddress:
    """Strip any ``@<tag>`` from a reference for the lookup: an installed or vendored copy is keyed by its address alone."""
    if not looks_like_method_ref(full_address):
        return _LookupAddress(address=full_address, ref=None, parse_error=None)
    try:
        ref = parse_method_ref(full_address)
    except MethodRefParseError as exc:
        return _LookupAddress(address=full_address, ref=None, parse_error=exc)
    return _LookupAddress(address=ref.address, ref=ref, parse_error=None)


def _is_at_tag(*, method: InstalledMethod, tag: str) -> bool:
    """Whether an installed copy is the package at `tag`: fetched at it, or, when another installer wrote the copy and so
    recorded no fetch, of the version the tag names, written bare or with a leading ``v``.
    """
    if method.provenance is not None:
        return method.provenance.tag == tag
    return _tag_names_version(tag=tag, version=method.manifest.version)


def _tag_names_version(*, tag: str, version: str) -> bool:
    return tag in {version, f"v{version}"}


def _other_version_error(*, ref: MethodRef, installed: InstalledMethod, is_fetch_enabled: bool = True) -> MethodDependencyFetchError:
    """The refusal of a pinned reference whose package is installed, but not at its tag.

    The copy's path goes to the log alone: the message reaches whoever sent the bundle.
    """
    fields: dict[str, str | None] = {
        "method_ref": ref.ref_str,
        "package_version": installed.manifest.version,
        OTelLogAttr.FILE_PATH: str(installed.path),
        USER_ACTION_FIELD: "Remove the installed copy to fetch the pinned tag"
        if is_fetch_enabled
        else "Install the package at the pinned tag in place of the installed copy",
    }
    version = installed.manifest.version
    if installed.provenance is None:
        described_copy = f"of version {version}, records no tag and is of another version than the one that tag names"
        other_remedy = f"pin the tag of the version {version} in every reference to the package"
    else:
        # Absent when the copy's provenance was never recorded, and None when the copy was fetched with no tag.
        fields["installed_tag"] = installed.provenance.tag
        if installed.provenance.tag is None:
            described_copy = f"of version {version}, was fetched with no tag"
            other_remedy = "pin no tag in any reference to the package"
        else:
            described_copy = f"of version {version}, was fetched at the tag {installed.provenance.tag}"
            other_remedy = f"pin the tag {installed.provenance.tag} in every reference to the package"
    tag_remedy = (
        "Remove the installed copy so that the pinned tag is fetched"
        if is_fetch_enabled
        else "Fetching is disabled on this runtime, so install the package at the pinned tag in place of that copy"
    )
    log.warning("A method's installed copy is not the pinned tag, so it was not used", fields=fields)
    msg = (
        f"Method '{ref.ref_str}' pins the tag {ref.tag}, but the copy of the package installed where this runtime runs, {described_copy}, "
        f"so it is not used. {tag_remedy}, or {other_remedy}."
    )
    return MethodDependencyFetchError(msg)


class _InstalledLookup(NamedTuple):
    """What the installed stores hold for a reference: the copy answering it, or a copy at another version than it pins."""

    answering: InstalledMethod | None
    other_version: InstalledMethod | None


def _look_up_installed(*, address: str, tag: str | None, methods: list[InstalledMethod]) -> _InstalledLookup:
    copies = find_methods_by_full_address(full_address=address, methods=methods)
    answering = next((copy for copy in copies if tag is None or _is_at_tag(method=copy, tag=tag)), None)
    return _InstalledLookup(answering=answering, other_version=copies[0] if copies and answering is None else None)


class AddressReference(NamedTuple):
    """An address-based reference split into the address it names and the tag it pins."""

    address: str
    tag: str | None


def split_address_reference(*, full_address: str) -> AddressReference:
    """Split a reference into its address, any ``@<tag>`` stripped, which is how the stores and a method's lock key a
    package, and the tag it pins, None when it pins none or does not parse.
    """
    lookup = _lookup_address(full_address=full_address)
    return AddressReference(address=lookup.address, tag=lookup.ref.tag if lookup.ref is not None else None)


def find_vendored_method(*, full_address: str, methods_dirs: list[Path]) -> InstalledMethod | None:
    """Look an address-based reference up among the packages a load was handed, and nowhere else.

    ``methods_dirs`` are laid out like ``.mthds/methods/`` (one directory per package, its ``METHODS.toml`` at its
    root) and hold the packages a request ships with its bundle. A package matches by the manifest identity the
    installed stores are matched by, any ``@<tag>`` stripped, so a vendored copy answers an address this runtime could
    not fetch too. The installed stores are not read, and nothing is fetched or installed. A ``@<tag>`` pin answered by
    a vendored copy uses the copy, which the caller chose, with a warning unless the copy's version is that tag.

    Args:
        full_address: The address-based alias as written in the bundle, with any ``@<tag>``.
        methods_dirs: The load's own methods directories.

    Returns:
        The vendored package the reference names, or ``None`` when none of the directories holds it.
    """
    lookup = _lookup_address(full_address=full_address)
    vendored_methods = discover_installed_methods(include_global=False, include_project=False, extra_search_dirs=methods_dirs)
    vendored = find_method_by_full_address(lookup.address, methods=vendored_methods)
    if vendored is not None and lookup.ref is not None and lookup.ref.tag is not None:
        version = vendored.manifest.version
        if not _tag_names_version(tag=lookup.ref.tag, version=version):
            log.warning(
                "A shipped method copy was used though its version is not the pinned tag",
                fields={"method_ref": lookup.ref.ref_str, "package_version": version},
            )
    return vendored


class AddressesToFetch(NamedTuple):
    """The references a load has fetched before it resolves any, as the bundles write them.

    Attributes:
        missing: Those whose package the runtime does not hold, which the load is refused for when they are too many.
        to_check: Those pinning a tag whose copy the runtime's own store holds, and whose repository is due to be asked
            which commit it names now. None of them refuses the load: the copy held answers when it cannot be checked.
    """

    missing: list[str]
    to_check: list[str]


def addresses_to_fetch(
    *,
    full_addresses: Iterable[str],
    methods_dirs: list[Path] | None = None,
    extra_search_dirs: list[Path] | None = None,
    load_fetches: LoadFetches | None = None,
) -> AddressesToFetch:
    """The references among ``full_addresses`` a load would fetch, found before anything is fetched.

    A reference is fetched when fetch-on-miss is enabled, its address is one this runtime fetches, no package the load
    was handed (``methods_dirs``) nor any installed one answers it, and its fetch did not fail lately (that failure is
    given again without a fetch), nor was made already under `fetching_off_the_load`. In a runtime with a store of its own,
    each tag of an address is a fetch, and a tag whose copy is held is listed apart once it is due to be checked with its
    repository. Elsewhere, one installed copy answers for an address: references naming it with different tags make one
    fetch, so only the first of them is listed, and a reference pinning another tag than the installed copy's is refused
    without a fetch.

    Args:
        full_addresses: The address-based aliases the load's bundles call, as written, with any ``@<tag>``.
        methods_dirs: The load's own methods directories, searched first.
        extra_search_dirs: Additional ``.mthds/methods/`` directories the installed lookup scans.
        load_fetches: The load's fetches, told which installed copies answer the load, so its own fetches never
            remove them before the load reaches them.

    Returns:
        The references the load would fetch, each list in the order given.
    """
    to_fetch = AddressesToFetch(missing=[], to_check=[])
    if not is_method_fetch_on_miss_enabled():
        return to_fetch
    vendored_methods = discover_installed_methods(include_global=False, include_project=False, extra_search_dirs=methods_dirs) if methods_dirs else []
    installed_methods = discover_installed_methods(extra_search_dirs=extra_search_dirs)
    store_root = runtime_methods_store()
    fetch_rounds = _FETCH_ROUNDS.get()
    seen_keys: set[str] = set()
    for full_address in full_addresses:
        lookup = _lookup_address(full_address=full_address)
        ref = lookup.ref
        if ref is None:
            # Not an address this runtime fetches: refused without a fetch.
            continue
        fetch_key = ref.address.casefold() if store_root is None else reference_key(ref=ref)
        if fetch_key in seen_keys:
            continue
        if find_method_by_full_address(ref.address, methods=vendored_methods) is not None:
            continue
        if fetch_rounds is not None and fetch_rounds.was_fetched(ref=ref):
            fetched_copy = fetch_rounds.fetched_copy(ref=ref)
            if fetched_copy is not None and load_fetches is not None:
                load_fetches.rely_on(method_dir=fetched_copy.path)
            continue
        installed = _look_up_installed(address=ref.address, tag=ref.tag, methods=installed_methods)
        held = find_held_copy(store_root=store_root, ref=ref) if store_root is not None else None
        answering = installed.answering or (held.method if held is not None else None)
        if answering is not None and load_fetches is not None:
            load_fetches.rely_on(method_dir=answering.path)
        if installed.answering is not None or (held is not None and held.is_current):
            continue
        if installed.other_version is not None and store_root is None:
            continue
        if _recent_failure(ref=ref) is not None:
            continue
        seen_keys.add(fetch_key)
        if held is None:
            to_fetch.missing.append(full_address)
        else:
            to_fetch.to_check.append(full_address)
    return to_fetch


@contextmanager
def _remembering_failure(*, ref: MethodRef) -> Generator[None, None, None]:
    """Give a failure to fetch the package `ref` names its diagnostic, remembered so the reference is not fetched again at once.

    Raises:
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodDependencyFetchError: The fetch failed.
    """
    try:
        yield
    except MethodStructuresRefusedError as exc:
        # Already the rule-naming refusal — surfaced as-is, not as a generic fetch failure, and given again as-is.
        _FAILED_FETCHES.record(ref=ref, error=exc)
        raise
    except MethodRefError as exc:
        msg = _fetch_failed_message(ref=ref, reason=str(exc))
        remembered = MethodDependencyFetchError(_with_retry_time(message=msg))
        remembered.__cause__ = exc
        if isinstance(exc, MethodFetchError):
            _FAILED_FETCHES.record(
                ref=ref, error=remembered, repository_failure=exc.repository_failure, is_every_tag=exc.is_repository_failure_at_every_tag
            )
        else:
            _FAILED_FETCHES.record(ref=ref, error=remembered)
        raise MethodDependencyFetchError(msg) from exc


def _fetch_and_install(*, ref: MethodRef, methods_dir: Path | None, store_root: Path | None) -> InstalledMethod:
    """Fetch the package `ref` names and install it, a failure to install remembered like a failed fetch.

    It goes into the runtime's own store, `store_root`, keyed by its address and commit, when the runtime keeps one, and
    else into the person's store, or `methods_dir` when given, keyed by its name as the `mthds` CLI keys it.

    Raises:
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodDependencyFetchError: The fetch failed.
        MethodInstallError: Installing the package failed.
    """
    fetched_at_ns = time_ns()
    clone_dir = Path(tempfile.mkdtemp(prefix="mthds_fetch_on_miss_"))
    try:
        with _remembering_failure(ref=ref):
            # Sandbox-hosted deployments hard-refuse fetched packages that declare in-process
            # Python structure classes (the security seam); locally the caller's scan warns instead.
            fetched = fetch_method_package(ref=ref, dest_dir=clone_dir, refuse_structures=is_pipe_func_sandbox_hosted())

        try:
            violations = scan_structured_content_classes(package_dir=fetched.package_dir)
        except WorkRefusedError as refusal:
            # The scan only feeds the warning below: what it may not parse costs that warning, never the package.
            log.debug("The Python of a fetched method was not checked for structure classes", fields=error_fields(exc=refusal))
            violations = []
        if violations:
            # The remedy rides in `user_action`, which the console prints whole; `STRUCTURES_REFUSAL_REMEDY` says it at length in the refusal.
            log.warning(
                "A fetched method declares Python structure classes, which hosted runs refuse",
                fields={
                    "package_address": fetched.full_address,
                    "structure_classes": describe_structured_content_violations(violations=violations),
                    USER_ACTION_FIELD: "Declare these types as MTHDS concepts with inline structures",
                },
            )

        name = fetched.manifest.name or fetched.package_dir.name
        dir_name: str | None = None
        if store_root is not None:
            # The commit is the clone's own, not the one the tag was resolved to: a tag moved in between is keyed by what was fetched.
            # The address ends with the package's name, or with its repository's when the manifest declares none.
            address_name = fetched.full_address.rsplit("/", 1)[-1]
            dir_name = runtime_store_dir_name(name=address_name, full_address=fetched.full_address, commit_sha=fetched.commit_sha)
            # The store holds what callers' fetches installed, which no other user of the host reads or writes.
            store_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # An occupied install target is resolved by identity inside install_method_package: a
        # concurrent install of the same package (by full address) is returned and used, while a
        # different occupant — two packages sharing the bare name — is a loud collision error.
        try:
            installed = install_method_package(
                package_dir=fetched.package_dir,
                name=name,
                full_address=fetched.full_address,
                provenance=fetched.provenance,
                methods_dir=store_root or methods_dir,
                dir_name=dir_name,
            )
        except MethodInstallError as exc:
            _FAILED_FETCHES.record(ref=ref, error=exc)
            raise
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)
    log.info(
        "Fetched a method package and installed it",
        fields={"package_address": fetched.full_address, "commit_sha": fetched.commit_sha, OTelLogAttr.FILE_PATH: str(installed.path)},
    )
    if store_root is not None:
        # The directory is the commit's, whichever reference it was first fetched for: the copy is this fetch's too.
        copy_fetched = installed.model_copy(update={"provenance": fetched.provenance})
        return record_reference(store_root=store_root, ref=ref, method=copy_fetched, checked_at_ns=fetched_at_ns)
    if ref.tag is not None and not _is_at_tag(method=installed, tag=ref.tag):
        # The one directory the package's name has holds another version: installed meanwhile by another process, or under
        # the address its manifest declares, which a reference to the repository's address alone does not find.
        other_version_error = _other_version_error(ref=ref, installed=installed)
        _FAILED_FETCHES.record(ref=ref, error=other_version_error)
        raise other_version_error
    return installed


def _load_tag(*, ref: MethodRef, store_root: Path, held: HeldCopy | None, seconds_left: float) -> InstalledMethod:
    """Resolve the tag `ref` pins to its commit, and load that commit's copy of the store, fetching it when it is missing.

    Args:
        ref: The reference, which pins a tag.
        store_root: The runtime's own store.
        held: The copy the tag named when it was last checked, when the store still holds it. It answers for the tag when
            the repository cannot be reached, or does not answer within `TAG_CHECK_TIMEOUT_SECONDS`, and until the next
            check, so an unreachable repository is not asked by every load; a tag known to have moved, or gone, is never answered by it.
        seconds_left: How long the check of a tag whose copy is held may still take, the wait for its turn deducted.

    Raises:
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodDependencyFetchError: The repository has no such tag, or cannot be reached while no copy is held, or the
            fetch failed.
        MethodInstallError: Installing the package failed.
    """
    checked_at_ns = time_ns()
    with _remembering_failure(ref=ref):
        try:
            timeout_seconds = LS_REMOTE_TIMEOUT_SECONDS if held is None else min(seconds_left, TAG_CHECK_TIMEOUT_SECONDS, LS_REMOTE_TIMEOUT_SECONDS)
            commit_sha = find_remote_commit_sha(ref=ref, timeout_seconds=timeout_seconds)
        except MethodFetchError as exc:
            # Read again: another load may have learnt meanwhile that the tag moved.
            held = find_held_copy(store_root=store_root, ref=ref)
            if held is None:
                raise
            log.warning(
                "The tag of a method could not be checked, so the copy it last named was used",
                fields={"method_ref": ref.ref_str, "commit_sha": held.commit_sha, **error_fields(exc=exc)},
            )
            put_off_check(store_root=store_root, ref=ref)
            return held.method
        if held is not None and held.commit_sha != commit_sha:
            forget_reference(store_root=store_root, ref=ref, checked_at_ns=checked_at_ns)
        if commit_sha is None:
            raise no_such_commit_error(ref=ref)
    # Looked for again: the bound may have removed a copy held before the check, which took a while.
    if held is not None and held.commit_sha == commit_sha and held.method.path.is_dir():
        return record_reference(store_root=store_root, ref=ref, method=held.method, checked_at_ns=checked_at_ns)
    copy_at_commit = find_copy_at_commit(store_root=store_root, ref=ref, commit_sha=commit_sha)
    if copy_at_commit is not None:
        return record_reference(store_root=store_root, ref=ref, method=copy_at_commit, checked_at_ns=checked_at_ns)
    return _fetch_and_install(ref=ref, methods_dir=None, store_root=store_root)


def _is_tag_check(*, ref: MethodRef) -> bool:
    """Whether fetching `ref` is checking a tag whose copy the runtime's own store holds."""
    store_root = runtime_methods_store()
    return store_root is not None and ref.tag is not None and find_held_copy(store_root=store_root, ref=ref) is not None


def _copy_held_unchecked(*, ref: MethodRef, refusal: MethodFetchBoundsReachedError | WorkRefusedError) -> InstalledMethod | None:
    """The copy the tag `ref` pins named when it was last checked, for a load that may not check it again: its bounds left it
    no time to, or the work policy refused it.

    Its record is left as it is, so the next load checks the tag.
    """
    store_root = runtime_methods_store()
    held = find_held_copy(store_root=store_root, ref=ref) if store_root is not None else None
    if store_root is None or held is None:
        return None
    log.warning(
        "A load could not check a tag, so its last copy was used",
        fields={"method_ref": ref.ref_str, "commit_sha": held.commit_sha, **error_fields(exc=refusal)},
    )
    mark_held_copy_used(store_root=store_root, ref=ref, method=held.method)
    return held.method


def resolve_address_based_method(
    *,
    full_address: str,
    extra_search_dirs: list[Path] | None = None,
    methods_dir: Path | None = None,
    load_fetches: LoadFetches | None = None,
) -> InstalledMethod:
    """Resolve an address-based method reference to an installed method, fetching on a miss.

    Looks the address up among installed methods first, a copy answering a ``@<tag>`` only when it is
    that tag, then, in a runtime with a store of its own, looks up the copy that store holds for the
    reference. On a miss, when fetch-on-miss is enabled and the address is fetchable, fetches the
    package by reference and installs it, recording the fetch provenance (address, tag, commit SHA,
    and the manifest's display name) beside the manifest.

    Args:
        full_address: The address-based alias as written in the bundle, e.g.
            ``github.com/Pipelex/methods/documents`` or ``...documents@v0.1.0``.
        extra_search_dirs: Additional ``.mthds/methods/`` directories to scan for the lookup.
        methods_dir: Override for the installed-methods root the fetch installs into
            (defaults to the global ``~/.mthds/methods/``, or to the runtime's own store
            (:func:`runtime_methods_store`) in a runtime that serves callers).
        load_fetches: The fetches of the load this resolution is part of, held to the load's bounds;
            None for a resolution standing alone.

    Returns:
        The installed method the reference resolves to.

    Raises:
        MethodFetchDisabledError: The method is not installed and fetch-on-miss is disabled.
        MethodDependencyFetchError: The method is not installed and its address cannot be
            parsed or fetched, the fetch failed (or failed lately and is not tried again yet),
            the load already reached its bounds on fetching, or the installed copy is not at the tag
            the reference pins and this runtime keeps no store that could hold both.
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the fetched package
            declares in-process Python structure classes (locally this is a warning instead).
        MethodInstallError: The fetch succeeded but installing the package failed — including
            the install target being occupied by a different package that shares the bare
            directory name (never silently loaded, never silently overwritten).
        WorkRefusedError: The work policy refuses the fetch. It is this caller's refusal, so it is not remembered.
    """
    lookup = _lookup_address(full_address=full_address)
    ref = lookup.ref
    parse_error = lookup.parse_error

    store_root = runtime_methods_store() if methods_dir is None else None
    installed = _look_up_installed(
        address=lookup.address,
        tag=ref.tag if ref is not None else None,
        methods=discover_installed_methods(extra_search_dirs=extra_search_dirs),
    )
    if installed.answering is not None:
        mark_fetched_copy_used(method_dir=installed.answering.path)
        if load_fetches is not None:
            load_fetches.rely_on(method_dir=installed.answering.path)
        return installed.answering

    if parse_error is not None:
        msg = (
            f"Method '{full_address}' is referenced but not installed, and its address cannot be parsed: {parse_error} "
            f"Correct the address, or {MANUAL_INSTALL_HINT}."
        )
        raise MethodDependencyFetchError(msg) from parse_error
    if ref is None:
        msg = (
            f"Method '{full_address}' is referenced but not installed, and this runtime cannot fetch it: only github.com/... addresses "
            f"are fetchable. Correct the address, {VENDORING_HINT}, or {MANUAL_INSTALL_HINT}."
        )
        raise MethodDependencyFetchError(msg)
    is_fetch_enabled = is_method_fetch_on_miss_enabled()
    fetch_rounds = _FETCH_ROUNDS.get()
    if store_root is not None:
        # A copy this load's own handed-out fetch gave comes first, so every attempt of one load runs one version.
        held_method = fetch_rounds.fetched_copy(ref=ref) if fetch_rounds is not None else None
        if held_method is None or not held_method.path.is_dir():
            held = find_held_copy(store_root=store_root, ref=ref)
            # With fetching disabled the network is never touched, so a tag is never checked and its copy answers as it is.
            held_method = held.method if held is not None and (held.is_current or not is_fetch_enabled) else None
        if held_method is not None:
            mark_held_copy_used(store_root=store_root, ref=ref, method=held_method)
            if load_fetches is not None:
                load_fetches.rely_on(method_dir=held_method.path)
            return held_method
    elif installed.other_version is not None:
        raise _other_version_error(ref=ref, installed=installed.other_version, is_fetch_enabled=is_fetch_enabled)
    if not is_fetch_enabled:
        at_that_tag = " at that tag" if installed.other_version is not None else ""
        msg = (
            f"Method '{ref.ref_str}' is referenced but not installed{at_that_tag}, and fetch-on-miss is disabled on this runtime, so it does not "
            f"fetch it. Correct the address if it is wrong, {VENDORING_HINT}, or {MANUAL_INSTALL_HINT}. Fetch-on-miss is enabled by "
            f"`fetch_on_miss = true` under [interpreter.methods] in the runtime's pipelex.toml, or {METHODS_FETCH_ON_MISS_ENV_VAR}=1."
        )
        raise MethodFetchDisabledError(msg)

    if fetch_rounds is not None:
        # Under `fetching_off_the_load`, a package is fetched off this load's thread: a fetch the load handed out
        # already is answered by what it did, and any other is handed out now, before this thread waits for it.
        fetch_rounds.raise_failure(ref=ref)
        fetched_copy = fetch_rounds.fetched_copy(ref=ref)
        if fetched_copy is not None and fetched_copy.path.is_dir():
            # The copy the fetch installed, which the lookup above can miss: a package at the root of its repository,
            # referenced by the repository's address alone, is installed under the address its manifest declares.
            # A copy the store's bound removed since is fetched again, handed out like any other.
            mark_fetched_copy_used(method_dir=fetched_copy.path)
            if load_fetches is not None:
                load_fetches.rely_on(method_dir=fetched_copy.path)
            return fetched_copy
        raise MethodFetchesDeferred(
            full_addresses=[full_address],
            extra_search_dirs=extra_search_dirs,
            relied_on_copies=load_fetches.relied_on_copies if load_fetches is not None else frozenset[Path](),
            batch=load_fetches.batch if load_fetches is not None and load_fetches.batch else frozenset([full_address]),
        )

    _raise_recent_failure(ref=ref)
    try:
        seconds_left = (load_fetches or LoadFetches()).claim(ref=ref, is_tag_check=store_root is not None and _is_tag_check(ref=ref))
        return _fetch_missing(
            ref=ref, extra_search_dirs=extra_search_dirs, methods_dir=methods_dir, load_fetches=load_fetches, seconds_left=seconds_left
        )
    except (MethodFetchBoundsReachedError, WorkRefusedError) as exc:
        unchecked_copy = _copy_held_unchecked(ref=ref, refusal=exc) if store_root is not None else None
        if unchecked_copy is None:
            raise
        if load_fetches is not None:
            load_fetches.rely_on(method_dir=unchecked_copy.path)
        return unchecked_copy


def _fetch_missing(
    *,
    ref: MethodRef,
    extra_search_dirs: list[Path] | None,
    methods_dir: Path | None,
    load_fetches: LoadFetches | None,
    seconds_left: float,
) -> InstalledMethod:
    """Fetch and install the package `ref` names, or check its tag, on the calling thread, once it has its turn to fetch.

    Raises:
        MethodFetchBoundsReachedError: Its turn did not come within `seconds_left`.
        WorkRefusedError: The work policy refuses the fetch.
        The failures of `_fetch_in_turn`.
    """
    deadline = monotonic() + seconds_left
    with _asking_for_a_turn() as turn:
        if not turn.wait(timeout_seconds=seconds_left):
            raise MethodFetchBoundsReachedError(_out_of_fetch_time_message(ref=ref))
        return _fetch_in_turn(
            ref=ref,
            extra_search_dirs=extra_search_dirs,
            methods_dir=methods_dir,
            load_fetches=load_fetches,
            seconds_left=max(deadline - monotonic(), 0.0),
        )


def _fetch_in_turn(
    *,
    ref: MethodRef,
    extra_search_dirs: list[Path] | None,
    methods_dir: Path | None,
    load_fetches: LoadFetches | None,
    seconds_left: float,
) -> InstalledMethod:
    """Fetch and install the package `ref` names, or check its tag, in the turn its caller holds.

    Raises:
        MethodFetchBoundsReachedError: No time is left to check the tag.
        MethodDependencyFetchError: The fetch failed, or failed lately, or another version was installed meanwhile where only
            one can be.
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodInstallError: Installing the package failed.
        WorkRefusedError: The work policy refuses the package or its repository.
    """
    store_root = runtime_methods_store() if methods_dir is None else None
    deadline = monotonic() + seconds_left
    # While this load waited for its turn, another may have fetched the package, or failed to: the store and the
    # failures are read again, so the package is not fetched twice.
    _raise_recent_failure(ref=ref)
    found = _look_up_installed(address=ref.address, tag=ref.tag, methods=discover_installed_methods(extra_search_dirs=extra_search_dirs))
    held = find_held_copy(store_root=store_root, ref=ref) if store_root is not None else None
    installed: InstalledMethod
    if found.answering is not None:
        installed = found.answering
        mark_fetched_copy_used(method_dir=installed.path)
    elif store_root is None:
        if found.other_version is not None:
            raise _other_version_error(ref=ref, installed=found.other_version)
        installed = _fetch_and_install(ref=ref, methods_dir=methods_dir, store_root=None)
    else:
        if held is not None and held.is_current:
            installed = held.method
        elif ref.tag is None:
            installed = _fetch_and_install(ref=ref, methods_dir=None, store_root=store_root)
        else:
            seconds_to_check = deadline - monotonic()
            if held is not None and seconds_to_check <= 0:
                raise MethodFetchBoundsReachedError(_out_of_fetch_time_message(ref=ref))
            installed = _load_tag(ref=ref, store_root=store_root, held=held, seconds_left=seconds_to_check)
        mark_held_copy_used(store_root=store_root, ref=ref, method=installed)
    if load_fetches is None:
        keep = {installed.path}
    else:
        load_fetches.rely_on(method_dir=installed.path)
        keep = set(load_fetches.relied_on_copies)
    bound_fetched_copies(store_root=installed.path.parent, keep=keep)
    if store_root is not None:
        bound_references(store_root=store_root)
    return installed


# The threads the fetches a load hands out run in, once their turn is given: as many as fetches run at once in the process, so a
# fetch given its turn finds a thread, one waiting for it holds none, and a load waiting for its fetches holds no
# method-load thread.
_FETCH_THREADS = WorkerThreads(name="pipelex-fetch-on-miss", max_workers=MAX_CONCURRENT_FETCHES)


class _FetchRounds:
    """The fetches the loads under one `fetching_off_the_load` handed out, each with what it did: installed, or an error."""

    def __init__(self) -> None:
        # reference key -> the copy the fetch installed, else the error it raised
        self._outcomes: dict[str, InstalledMethod | MethodRefError] = {}
        # The bounds of each batch of a load, by its aliases: each batch runs again, and fetches, over its rounds, what it
        # would have fetched on its own thread, within the bounds it had there.
        self._batch_fetches: dict[frozenset[str], LoadFetches] = {}

    def was_fetched(self, *, ref: MethodRef) -> bool:
        """Whether a load already handed out the fetch of `ref`, which is then never handed out again."""
        return reference_key(ref=ref) in self._outcomes

    def raise_failure(self, *, ref: MethodRef) -> None:
        """Raise again the error the handed-out fetch of `ref` raised, when it raised one."""
        outcome = self._outcomes.get(reference_key(ref=ref))
        if isinstance(outcome, MethodRefError):
            raise outcome.with_traceback(None)

    def fetched_copy(self, *, ref: MethodRef) -> InstalledMethod | None:
        """The copy the handed-out fetch of `ref` installed, when it installed one."""
        outcome = self._outcomes.get(reference_key(ref=ref))
        return outcome if isinstance(outcome, InstalledMethod) else None

    def not_fetched(self, *, full_addresses: Iterable[str]) -> list[str]:
        """The references among `full_addresses` whose fetch no load handed out yet."""
        not_yet: list[str] = []
        for full_address in full_addresses:
            ref = _lookup_address(full_address=full_address).ref
            if ref is None or not self.was_fetched(ref=ref):
                not_yet.append(full_address)
        return not_yet

    async def fetch(self, *, deferred: MethodFetchesDeferred) -> None:
        """Fetch the packages a load handed out, one after the other as the load would have, in the fetch pool.

        Raises:
            WorkRefusedError: The work policy refuses one of them, which fails the load, so none after it is fetched.
        """
        load_fetches = self._batch_fetches.setdefault(deferred.batch, LoadFetches(batch=deferred.batch))
        for relied_on_copy in deferred.relied_on_copies:
            load_fetches.rely_on(method_dir=relied_on_copy)
        installed_paths: list[Path] = []
        for full_address in deferred.full_addresses:
            ref = _lookup_address(full_address=full_address).ref
            if ref is None:
                continue
            outcome: InstalledMethod | MethodRefError
            try:
                _raise_recent_failure(ref=ref)
                seconds_left = load_fetches.claim(ref=ref, is_tag_check=_is_tag_check(ref=ref))
                outcome = await self._fetch_in_the_pool(
                    ref=ref, extra_search_dirs=deferred.extra_search_dirs, load_fetches=load_fetches, seconds_left=seconds_left
                )
            except MethodFetchBoundsReachedError as exc:
                outcome = _copy_held_unchecked(ref=ref, refusal=exc) or exc
            except WorkRefusedError as exc:
                held_copy = _copy_held_unchecked(ref=ref, refusal=exc)
                if held_copy is None:
                    raise
                outcome = held_copy
            except MethodRefError as exc:
                outcome = exc
            if isinstance(outcome, InstalledMethod):
                installed_paths.append(outcome.path)
            self._outcomes[reference_key(ref=ref)] = outcome
        # The load runs again at once and finds these copies installed: they count as used now, so no bound removes them first.
        for installed_path in installed_paths:
            mark_fetched_copy_used(method_dir=installed_path)

    @staticmethod
    async def _fetch_in_the_pool(
        *,
        ref: MethodRef,
        extra_search_dirs: list[Path] | None,
        load_fetches: LoadFetches,
        seconds_left: float,
    ) -> InstalledMethod:
        """Fetch one package in the fetch pool, once it has its turn, which it waits for no longer than `seconds_left`, as a
        load's own fetch does; once started, it runs to its own time limits and answers with what it did.

        A caller cancelled while it waits gives its turn up. Cancelled while the fetch runs, it waits for the fetch to end, as a
        call to the pool does (`WorkerThreads.run`), so the turn is ended only once its thread is free.

        Raises:
            MethodDependencyFetchError: The turn did not come in time, or the fetch failed.
            MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
            MethodInstallError: Installing the package failed.
            WorkRefusedError: The work policy refuses the fetch.
        """
        deadline = monotonic() + seconds_left
        with _asking_for_a_turn() as turn:
            if not await turn.wait_async(timeout_seconds=seconds_left):
                raise MethodFetchBoundsReachedError(_out_of_fetch_time_message(ref=ref))
            return await _FETCH_THREADS.run(
                _fetch_in_turn,
                ref=ref,
                extra_search_dirs=extra_search_dirs,
                methods_dir=None,
                load_fetches=load_fetches,
                seconds_left=max(deadline - monotonic(), 0.0),
            )


_FETCH_ROUNDS: ContextVar[_FetchRounds | None] = ContextVar("pipelex_fetch_rounds", default=None)


def defer_fetches(*, full_addresses: list[str], extra_search_dirs: list[Path] | None, load_fetches: LoadFetches) -> None:
    """Hand a load's fetches out before it makes any, when it runs under `fetching_off_the_load`.

    Called by a load once it knows the packages it would fetch (`addresses_to_fetch`) and before it fetches the first:
    under `fetching_off_the_load`, those whose fetch no load handed out yet are handed out together, and the load stops,
    so that its method-load thread is free while they are fetched. Elsewhere, and once every one was handed out, it does
    nothing, and the load resolves each package itself.

    Raises:
        MethodFetchesDeferred: Some of the packages are handed out, for `fetching_off_the_load` to fetch.
    """
    fetch_rounds = _FETCH_ROUNDS.get()
    if fetch_rounds is None:
        return
    not_fetched = fetch_rounds.not_fetched(full_addresses=full_addresses)
    if not_fetched:
        raise MethodFetchesDeferred(
            full_addresses=not_fetched,
            extra_search_dirs=extra_search_dirs,
            relied_on_copies=load_fetches.relied_on_copies,
            batch=load_fetches.batch,
        )


async def fetching_off_the_load(*, load: Callable[[], Awaitable[_T]]) -> _T:
    """Run a load whose fetches on a miss run off its method-load thread, and return what it returns.

    The load is a whole attempt, which opens its library and tears it down when it fails, such as acquiring a run's
    library or a validation. A load that misses packages it would fetch stops before it fetches any
    (`MethodFetchesDeferred`), giving its method-load thread back. The packages are fetched here, in the fetch pool,
    under the same bounds as a load's own fetches (`LoadFetches`), while the caller awaits on the event loop; then the
    load runs again and finds them installed. A package is fetched once, whatever came of it: when the load runs again,
    a fetch that failed answers with its error, as the load's own fetch would have. A fetch the work policy refuses fails the
    load at once, with that refusal.

    On an event loop that takes no callbacks from other threads, such as a Temporal workflow's, the fetch pool's calls run
    inline anyway, so the load runs once and fetches on its own, as it always did there.

    Args:
        load: Starts one attempt of the load.

    Returns:
        What the load's last attempt returned.
    """
    if not loop_takes_callbacks_from_other_threads(loop=asyncio.get_running_loop()):
        return await load()
    fetch_rounds = _FetchRounds()
    token = _FETCH_ROUNDS.set(fetch_rounds)
    try:
        while True:
            try:
                return await load()
            except MethodFetchesDeferred as deferred:
                await fetch_rounds.fetch(deferred=deferred)
    finally:
        _FETCH_ROUNDS.reset(token)
