"""Fetch-on-miss for address-based method references.

When a bundle references another method by address (``github.com/...->domain.pipe``) and no
installed method matches, this module bridges the miss: it fetches the package by reference
(honoring ``@<tag>``, through the same grammar, bounds, and tag-only rules as a direct CLI
fetch), installs it into the installed-methods store (``~/.mthds/methods/``) with its fetch
provenance recorded, and hands it back so library loading can proceed.

A runtime that serves callers (the API server, `runs_methods_for_callers`) installs what it fetches into a store of its
own instead (:func:`runtime_methods_store`), ``pipelex/fetched-methods/`` in the user's cache directory, one directory per package keyed by
the package's address and the commit fetched, so two packages sharing a name never share a directory. The person's
``~/.mthds/methods/``, laid out as the ``mthds`` CLI installer lays it out, is still read there but never written. A miss that cannot be
bridged — fetch disabled, an unfetchable address, a failed fetch — raises a diagnostic that
names the address and the remedy; it is never a silent pass.

A load can also be handed methods directories of its own, holding the packages a request ships
with its bundle under `.mthds/methods/<name>/`. They are looked up first, by the same manifest
identity, and only searched, never written (:func:`find_vendored_method`).

What fetching costs is bounded (`pipelex.methods.fetch_limits`): one load fetches at most
`MAX_FETCHES_PER_LOAD` packages, refused all together before any fetch when it would need more
(:func:`addresses_to_fetch`), and starts no fetch once `LOAD_FETCH_SECONDS` have passed since its first
(:class:`LoadFetches`), a fetch under way running to its own time limits;
at most `MAX_CONCURRENT_FETCHES` fetches run at once in the process, whatever load asked for them;
a reference whose fetch failed is answered with that failure for `FAILED_FETCH_RETRY_SECONDS`
before it is fetched again; and the copies fetched on a miss are kept within a bound in the store
(`pipelex.methods.fetched_copies`).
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
from time import monotonic
from typing import Any, NamedTuple, TypeVar

from pipelex import log
from pipelex.cli.installed_methods import InstalledMethod, discover_installed_methods, find_method_by_full_address, install_method_package
from pipelex.config import METHODS_FETCH_ON_MISS_ENV_VAR, is_method_fetch_on_miss_enabled, is_pipe_func_sandbox_hosted, runs_methods_for_callers
from pipelex.methods.exceptions import (
    MethodDependencyFetchError,
    MethodFetchDisabledError,
    MethodFetchesDeferred,
    MethodInstallError,
    MethodRefError,
    MethodRefParseError,
    MethodStructuresRefusedError,
)
from pipelex.methods.fetch_limits import FAILED_FETCH_RETRY_SECONDS, LOAD_FETCH_SECONDS, MAX_CONCURRENT_FETCHES, MAX_FETCHES_PER_LOAD
from pipelex.methods.fetched_copies import bound_fetched_copies, mark_fetched_copy_used
from pipelex.methods.fetching import FetchedMethodPackage, fetch_method_package
from pipelex.methods.method_ref import MethodRef, looks_like_method_ref, parse_method_ref
from pipelex.methods.structures_check import describe_structured_content_violations, scan_structured_content_classes
from pipelex.system.telemetry.otel_constants import OTelLogAttr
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


def _installed_search_dirs(*, extra_search_dirs: list[Path] | None) -> list[Path] | None:
    """The directories an installed lookup scans besides the project's and the person's: ``extra_search_dirs`` first,
    then the runtime's own store when it keeps one.
    """
    store = runtime_methods_store()
    if store is None:
        return extra_search_dirs
    return [*(extra_search_dirs or []), store]


# The fetches running at once in the process, across every load: a fetch waits for a slot within its load's time.
_FETCH_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_FETCHES)


def _failure_key(*, ref: MethodRef) -> str:
    """The key a reference's failed fetch is remembered under: its address case-folded, as the store looks it up, and its
    tag as written, since git tags are case-sensitive.
    """
    folded_address = ref.address.casefold()
    return folded_address if ref.tag is None else f"{folded_address}@{ref.tag}"


class _FailedFetches:
    """The references whose fetch failed lately, each with the error it raised, raised again without a fetch."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # failure key -> (when the fetch failed, on the monotonic clock; the error it raised)
        self._failures: dict[str, tuple[float, MethodRefError]] = {}

    def recent_failure(self, *, ref: MethodRef) -> MethodRefError | None:
        """The error a fetch of `ref` raised less than `FAILED_FETCH_RETRY_SECONDS` ago, or None."""
        key = _failure_key(ref=ref)
        with self._lock:
            failure = self._failures.get(key)
            if failure is None:
                return None
            failed_at, error = failure
            if monotonic() - failed_at >= FAILED_FETCH_RETRY_SECONDS:
                del self._failures[key]
                return None
            return error

    def record(self, *, ref: MethodRef, error: MethodRefError) -> None:
        now = monotonic()
        with self._lock:
            expired = [key for key, (failed_at, _error) in self._failures.items() if now - failed_at >= FAILED_FETCH_RETRY_SECONDS]
            for key in expired:
                del self._failures[key]
            self._failures[_failure_key(ref=ref)] = (now, error)

    def forget_all(self) -> None:
        with self._lock:
            self._failures = {}


_FAILED_FETCHES = _FailedFetches()


def forget_failed_fetches() -> None:
    """Forget every failed fetch, so the next miss of each reference is fetched again at once."""
    _FAILED_FETCHES.forget_all()


def _raise_recent_failure(*, ref: MethodRef) -> None:
    """Raise again the error a fetch of `ref` raised lately, when it did, rather than fetch it again."""
    recent_failure = _FAILED_FETCHES.recent_failure(ref=ref)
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
        self._deadline: float | None = None
        self._relied_on_copies: set[Path] = set()

    def rely_on(self, *, method_dir: Path) -> None:
        """Record that the load resolves a package to the installed copy at `method_dir`, which its fetches never remove."""
        self._relied_on_copies.add(method_dir)

    @property
    def relied_on_copies(self) -> frozenset[Path]:
        """The installed copies the load resolves packages to, found before its fetches or installed by them."""
        return frozenset(self._relied_on_copies)

    def claim(self, *, ref: MethodRef) -> float:
        """Count one more fetch of the load, the fetch of `ref`, and return the seconds the load has left to fetch.

        Raises:
            MethodDependencyFetchError: The load already fetched `MAX_FETCHES_PER_LOAD` packages, or spent its
                `LOAD_FETCH_SECONDS` of fetching.
        """
        now = monotonic()
        if self._deadline is None:
            self._deadline = now + LOAD_FETCH_SECONDS
        if self._fetch_count >= MAX_FETCHES_PER_LOAD:
            msg = (
                f"Method '{ref.ref_str}' is referenced but not installed, and this load already fetched {MAX_FETCHES_PER_LOAD} packages, "
                f"as many as one load fetches. {_SHIP_OR_INSTALL_HINT}"
            )
            raise MethodDependencyFetchError(msg)
        seconds_left = self._deadline - now
        if seconds_left <= 0:
            raise MethodDependencyFetchError(_out_of_fetch_time_message(ref=ref))
        self._fetch_count += 1
        return seconds_left


def _out_of_fetch_time_message(*, ref: MethodRef) -> str:
    return (
        f"Method '{ref.ref_str}' is referenced but not installed, and this load spent its {LOAD_FETCH_SECONDS} seconds of fetching "
        f"before it could fetch it. {_SHIP_OR_INSTALL_HINT}"
    )


@contextmanager
def _fetch_slot(*, ref: MethodRef, seconds_left: float) -> Generator[None, None, None]:
    """Hold one of the process's fetch slots for a fetch, waiting no longer than the load has left to fetch."""
    if not _FETCH_SLOTS.acquire(timeout=seconds_left):
        raise MethodDependencyFetchError(_out_of_fetch_time_message(ref=ref))
    try:
        yield
    finally:
        _FETCH_SLOTS.release()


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
    a vendored copy uses the copy, as an installed copy is used, with a warning unless the copy's version is that tag.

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
        if lookup.ref.tag not in {version, f"v{version}"}:
            log.warning(
                "A shipped method copy was used though its version is not the pinned tag",
                fields={"method_ref": lookup.ref.ref_str, "package_version": version},
            )
    return vendored


def addresses_to_fetch(
    *,
    full_addresses: Iterable[str],
    methods_dirs: list[Path] | None = None,
    extra_search_dirs: list[Path] | None = None,
    load_fetches: LoadFetches | None = None,
) -> list[str]:
    """The references among ``full_addresses`` a load would fetch, found before anything is fetched.

    A reference is fetched when fetch-on-miss is enabled, its address is one this runtime fetches, no package the load
    was handed (``methods_dirs``) nor any installed one answers it, and its fetch did not fail lately (that failure is
    given again without a fetch). References naming one address with different tags are answered by one fetch, so only
    the first of them is listed.

    Args:
        full_addresses: The address-based aliases the load's bundles call, as written, with any ``@<tag>``.
        methods_dirs: The load's own methods directories, searched first.
        extra_search_dirs: Additional ``.mthds/methods/`` directories the installed lookup scans.
        load_fetches: The load's fetches, told which installed copies answer the load, so its own fetches never
            remove them before the load reaches them.

    Returns:
        The references the load would fetch, in the order given.
    """
    if not is_method_fetch_on_miss_enabled():
        return []
    vendored_methods = discover_installed_methods(include_global=False, include_project=False, extra_search_dirs=methods_dirs) if methods_dirs else []
    installed_methods = discover_installed_methods(extra_search_dirs=_installed_search_dirs(extra_search_dirs=extra_search_dirs))
    to_fetch: list[str] = []
    seen_addresses: set[str] = set()
    for full_address in full_addresses:
        lookup = _lookup_address(full_address=full_address)
        if lookup.ref is None:
            # Not an address this runtime fetches: refused without a fetch.
            continue
        folded_address = lookup.address.casefold()
        if folded_address in seen_addresses:
            continue
        seen_addresses.add(folded_address)
        if find_method_by_full_address(lookup.address, methods=vendored_methods) is not None:
            continue
        installed = find_method_by_full_address(lookup.address, methods=installed_methods)
        if installed is not None:
            if load_fetches is not None:
                load_fetches.rely_on(method_dir=installed.path)
            continue
        if _FAILED_FETCHES.recent_failure(ref=lookup.ref) is not None:
            continue
        to_fetch.append(full_address)
    return to_fetch


def _fetch_package(*, ref: MethodRef, clone_dir: Path) -> FetchedMethodPackage:
    """Fetch the package `ref` names into `clone_dir`, a failure remembered so the reference is not fetched again at once.

    Raises:
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodDependencyFetchError: The fetch failed.
    """
    try:
        # Sandbox-hosted deployments hard-refuse fetched packages that declare in-process
        # Python structure classes (the security seam); locally the caller's scan warns instead.
        return fetch_method_package(ref=ref, dest_dir=clone_dir, refuse_structures=is_pipe_func_sandbox_hosted())
    except MethodStructuresRefusedError as exc:
        # Already the rule-naming refusal — surfaced as-is, not as a generic fetch failure, and given again as-is.
        _FAILED_FETCHES.record(ref=ref, error=exc)
        raise
    except MethodRefError as exc:
        msg = (
            f"Method '{ref.ref_str}' is referenced but not installed, and fetching it failed: {exc} "
            f"Correct the address or the tag, {VENDORING_HINT}, or {MANUAL_INSTALL_HINT}."
        )
        remembered = MethodDependencyFetchError(f"{msg} This runtime fetches it again {FAILED_FETCH_RETRY_SECONDS} seconds after the failed fetch.")
        remembered.__cause__ = exc
        _FAILED_FETCHES.record(ref=ref, error=remembered)
        raise MethodDependencyFetchError(msg) from exc


def _fetch_and_install(*, ref: MethodRef, methods_dir: Path | None) -> tuple[FetchedMethodPackage, InstalledMethod]:
    """Fetch the package `ref` names and install it into the store, a failure to install remembered like a failed fetch.

    Raises:
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodDependencyFetchError: The fetch failed.
        MethodInstallError: Installing the package failed.
    """
    clone_dir = Path(tempfile.mkdtemp(prefix="mthds_fetch_on_miss_"))
    try:
        fetched = _fetch_package(ref=ref, clone_dir=clone_dir)

        violations = scan_structured_content_classes(package_dir=fetched.package_dir)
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
        # A runtime that serves callers installs into its own store, keyed by address and commit, unless the caller
        # named the store; anyone else installs into the person's store, keyed by name as the `mthds` CLI keys it.
        install_root = methods_dir
        dir_name: str | None = None
        if methods_dir is None:
            install_root = runtime_methods_store()
            if install_root is not None:
                dir_name = runtime_store_dir_name(name=name, full_address=fetched.full_address, commit_sha=fetched.commit_sha)
                # The store holds what callers' fetches installed, which no other user of the host reads or writes.
                install_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # An occupied install target is resolved by identity inside install_method_package: a
        # concurrent install of the same package (by full address) is returned and used, while a
        # different occupant — two packages sharing the bare name — is a loud collision error.
        try:
            installed = install_method_package(
                package_dir=fetched.package_dir,
                name=name,
                full_address=fetched.full_address,
                provenance=fetched.provenance,
                methods_dir=install_root,
                dir_name=dir_name,
            )
        except MethodInstallError as exc:
            _FAILED_FETCHES.record(ref=ref, error=exc)
            raise
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)
    return fetched, installed


def _warn_on_tag_mismatch(*, installed: InstalledMethod, ref: MethodRef | None) -> None:
    """Warn when a tag-pinned reference resolves to an installed copy that is not that tag."""
    if ref is None or ref.tag is None:
        return
    if installed.provenance is not None and installed.provenance.tag == ref.tag:
        return
    mismatch_fields: dict[str, str | None] = {
        "method_ref": ref.ref_str,
        OTelLogAttr.FILE_PATH: str(installed.path),
        USER_ACTION_FIELD: "Remove the installed copy to fetch the pinned tag",
    }
    if installed.provenance is not None:
        # Absent when the copy's provenance was never recorded, and None when the copy was fetched with no tag.
        mismatch_fields["installed_tag"] = installed.provenance.tag
    log.warning("A method's installed copy was used though not fetched at the pinned tag", fields=mismatch_fields)


def resolve_address_based_method(
    *,
    full_address: str,
    extra_search_dirs: list[Path] | None = None,
    methods_dir: Path | None = None,
    load_fetches: LoadFetches | None = None,
) -> InstalledMethod:
    """Resolve an address-based method reference to an installed method, fetching on a miss.

    Looks the address up among installed methods first (with any ``@<tag>`` stripped for the
    lookup — the installed store is keyed by address alone). On a miss, when fetch-on-miss is
    enabled and the address is fetchable, fetches the package by reference and installs it
    into the installed-methods store, recording the fetch provenance (address, tag, commit
    SHA, and the manifest's display name) beside the manifest.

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
            or the load already reached its bounds on fetching.
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the fetched package
            declares in-process Python structure classes (locally this is a warning instead).
        MethodInstallError: The fetch succeeded but installing the package failed — including
            the install target being occupied by a different package that shares the bare
            directory name (never silently loaded, never silently overwritten).
    """
    lookup = _lookup_address(full_address=full_address)
    ref = lookup.ref
    parse_error = lookup.parse_error

    search_dirs = _installed_search_dirs(extra_search_dirs=extra_search_dirs)
    installed = find_method_by_full_address(lookup.address, extra_search_dirs=search_dirs)
    if installed is not None:
        _warn_on_tag_mismatch(installed=installed, ref=ref)
        mark_fetched_copy_used(method_dir=installed.path)
        if load_fetches is not None:
            load_fetches.rely_on(method_dir=installed.path)
        return installed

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
    if not is_method_fetch_on_miss_enabled():
        msg = (
            f"Method '{ref.ref_str}' is referenced but not installed, and fetch-on-miss is disabled on this runtime, so it does not "
            f"fetch it. Correct the address if it is wrong, {VENDORING_HINT}, or {MANUAL_INSTALL_HINT}. Fetch-on-miss is enabled by "
            f"`fetch_on_miss = true` under [interpreter.methods] in the runtime's pipelex.toml, or {METHODS_FETCH_ON_MISS_ENV_VAR}=1."
        )
        raise MethodFetchDisabledError(msg)

    fetch_rounds = _FETCH_ROUNDS.get()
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
    seconds_left = (load_fetches or LoadFetches()).claim(ref=ref)
    return _fetch_missing(ref=ref, search_dirs=search_dirs, methods_dir=methods_dir, load_fetches=load_fetches, seconds_left=seconds_left)


def _fetch_missing(
    *,
    ref: MethodRef,
    search_dirs: list[Path] | None,
    methods_dir: Path | None,
    load_fetches: LoadFetches | None,
    seconds_left: float,
) -> InstalledMethod:
    """Fetch and install the package `ref` names, which the store did not hold, in one of the process's fetch slots.

    Raises:
        MethodDependencyFetchError: No slot freed within `seconds_left`, the fetch failed, or failed lately.
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodInstallError: Installing the package failed.
    """
    with _fetch_slot(ref=ref, seconds_left=seconds_left):
        # While this load waited for its slot, another may have fetched the package, or failed to: the store and the
        # failures are read again, so the package is not fetched twice.
        _raise_recent_failure(ref=ref)
        installed = find_method_by_full_address(ref.address, extra_search_dirs=search_dirs)
        if installed is not None:
            mark_fetched_copy_used(method_dir=installed.path)
        else:
            fetched, installed = _fetch_and_install(ref=ref, methods_dir=methods_dir)
            log.info(
                "Fetched a method package and installed it",
                fields={"package_address": fetched.full_address, "commit_sha": fetched.commit_sha, OTelLogAttr.FILE_PATH: str(installed.path)},
            )
    if load_fetches is None:
        keep = {installed.path}
    else:
        load_fetches.rely_on(method_dir=installed.path)
        keep = set(load_fetches.relied_on_copies)
    bound_fetched_copies(store_root=installed.path.parent, keep=keep)
    return installed


# The threads the fetches a load hands out run in: as many as fetches run at once in the process, so a fetch waiting for
# its turn waits in the pool's queue, holding no thread, and a load waiting for its fetches holds no method-load thread.
_FETCH_THREADS = WorkerThreads(name="pipelex-fetch-on-miss", max_workers=MAX_CONCURRENT_FETCHES)


class _FetchStart:
    """Whether a fetch handed to the fetch pool started in time, or was withdrawn first: never both."""

    def __init__(self, *, loop: asyncio.AbstractEventLoop) -> None:
        self._lock = threading.Lock()
        self._started = False
        self._withdrawn = False
        self._loop = loop
        # Done once the fetch started, for the event loop to stop waiting for its turn.
        self.started: asyncio.Future[None] = loop.create_future()

    def start(self) -> bool:
        """Start the fetch, from its thread, unless it was withdrawn."""
        with self._lock:
            if self._withdrawn:
                return False
            self._started = True
        try:
            self._loop.call_soon_threadsafe(_mark_done, self.started)
        except RuntimeError:
            # The loop closed, its caller gone: the fetch still runs, and installs for the next load to find.
            pass
        return True

    def withdraw(self) -> bool:
        """Withdraw the fetch, from the event loop, unless it started: a fetch under way runs to its own time limits."""
        with self._lock:
            if self._started:
                return False
            self._withdrawn = True
            return True


def _mark_done(  # kw-only: ignore — a callback of the event loop
    future: asyncio.Future[None],
) -> None:
    if not future.done():
        future.set_result(None)


def _fetch_once_started(
    *,
    fetch_start: _FetchStart,
    deadline: float,
    ref: MethodRef,
    search_dirs: list[Path] | None,
    load_fetches: LoadFetches,
) -> InstalledMethod:
    """Run in the fetch pool: fetch the package `ref` names unless the fetch was withdrawn, with what is left until `deadline`.

    Raises:
        MethodDependencyFetchError: The fetch was withdrawn, its load's time being spent, or `_fetch_missing` raised it.
        MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
        MethodInstallError: Installing the package failed.
    """
    if not fetch_start.start():
        raise MethodDependencyFetchError(_out_of_fetch_time_message(ref=ref))
    return _fetch_missing(
        ref=ref,
        search_dirs=search_dirs,
        methods_dir=None,
        load_fetches=load_fetches,
        seconds_left=max(deadline - monotonic(), 0.0),
    )


class _FetchRounds:
    """The fetches the loads under one `fetching_off_the_load` handed out, each with what it did: installed, or an error."""

    def __init__(self) -> None:
        # failure key -> the copy the fetch installed, else the error it raised
        self._outcomes: dict[str, InstalledMethod | MethodRefError] = {}
        # The bounds of each batch of a load, by its aliases: each batch runs again, and fetches, over its rounds, what it
        # would have fetched on its own thread, within the bounds it had there.
        self._batch_fetches: dict[frozenset[str], LoadFetches] = {}

    def was_fetched(self, *, ref: MethodRef) -> bool:
        """Whether a load already handed out the fetch of `ref`, which is then never handed out again."""
        return _failure_key(ref=ref) in self._outcomes

    def raise_failure(self, *, ref: MethodRef) -> None:
        """Raise again the error the handed-out fetch of `ref` raised, when it raised one."""
        outcome = self._outcomes.get(_failure_key(ref=ref))
        if isinstance(outcome, MethodRefError):
            raise outcome.with_traceback(None)

    def fetched_copy(self, *, ref: MethodRef) -> InstalledMethod | None:
        """The copy the handed-out fetch of `ref` installed, when it installed one."""
        outcome = self._outcomes.get(_failure_key(ref=ref))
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
        """Fetch the packages a load handed out, one after the other as the load would have, in the fetch pool."""
        load_fetches = self._batch_fetches.setdefault(deferred.batch, LoadFetches(batch=deferred.batch))
        search_dirs = _installed_search_dirs(extra_search_dirs=deferred.extra_search_dirs)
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
                seconds_left = load_fetches.claim(ref=ref)
                outcome = await self._fetch_in_the_pool(ref=ref, search_dirs=search_dirs, load_fetches=load_fetches, seconds_left=seconds_left)
                installed_paths.append(outcome.path)
            except MethodRefError as exc:
                outcome = exc
            self._outcomes[_failure_key(ref=ref)] = outcome
        # The load runs again at once and finds these copies installed: they count as used now, so no bound removes them first.
        for installed_path in installed_paths:
            mark_fetched_copy_used(method_dir=installed_path)

    @staticmethod
    async def _fetch_in_the_pool(
        *,
        ref: MethodRef,
        search_dirs: list[Path] | None,
        load_fetches: LoadFetches,
        seconds_left: float,
    ) -> InstalledMethod:
        """Fetch one package in the fetch pool, withdrawn when it has not started within `seconds_left`, as a load's own fetch
        waits for its slot no longer; once started, it runs to its own time limits and answers with what it did.

        Raises:
            MethodDependencyFetchError: The fetch did not start in time, or failed.
            MethodStructuresRefusedError: On a sandbox-hosted deployment, the package declares Python structure classes.
            MethodInstallError: Installing the package failed.
        """
        fetch_start = _FetchStart(loop=asyncio.get_running_loop())
        fetch_task = asyncio.ensure_future(
            _FETCH_THREADS.run(
                _fetch_once_started,
                fetch_start=fetch_start,
                deadline=monotonic() + seconds_left,
                ref=ref,
                search_dirs=search_dirs,
                load_fetches=load_fetches,
            )
        )
        try:
            turn_or_end: set[asyncio.Future[Any]] = {fetch_task, fetch_start.started}
            await asyncio.wait(turn_or_end, timeout=seconds_left, return_when=asyncio.FIRST_COMPLETED)
            if not fetch_task.done() and fetch_start.withdraw():
                # Still waiting for its turn when the load's time ran out: withdrawn from the pool's queue, or, picked up
                # meanwhile, refused by its thread at once.
                fetch_task.cancel()
                await asyncio.wait({fetch_task})
                if not fetch_task.cancelled():
                    # The thread's refusal, superseded by the one raised here.
                    fetch_task.exception()
                raise MethodDependencyFetchError(_out_of_fetch_time_message(ref=ref))
            return await fetch_task
        finally:
            if not fetch_task.done():
                # This caller was cancelled: the fetch is withdrawn when still queued, and otherwise runs to its end, which
                # this caller waits for, as a call to the pool does (`WorkerThreads.run`).
                fetch_start.withdraw()
                fetch_task.cancel()
                await asyncio.wait({fetch_task})
                if not fetch_task.cancelled():
                    fetch_task.exception()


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
    a fetch that failed answers with its error, as the load's own fetch would have.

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
