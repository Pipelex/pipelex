"""Per-instance on-disk clone cache for fetched method packages, keyed by resolved commit SHA.

A `method_ref` run fetches a public git repository. Cloning on every request would hammer
GitHub's anonymous-clone rate limits and add seconds of latency, so this server keeps the
clones on local disk — but **never keyed by tag**: tags can move, and a moved tag must
change what runs. Instead, each request first resolves the reference to its commit SHA with
a cheap `git ls-remote` (no clone), then looks the clone up by that SHA. A repointed tag or
an advanced default branch resolves to a new SHA and therefore a fresh clone; the cached
copy of the old SHA ages out on its own.

The cache is per server instance (a directory under the system temp dir by default,
`METHOD_CACHE_DIR` to override) and bounded three ways — clone count, total bytes, and age —
via the `MAX_METHOD_CACHE_*` knobs in `pipelex_api.limits`. Eviction runs on insert, and once
when the process first uses the cache, oldest-first by last use; no entry is kept for being the
newest, and an entry larger than the byte bound by itself goes first. A fresh clone larger than
the byte bound by itself is refused before it is installed, with its size and the limit named.
Package location, bounds, and the structures scan are NOT cached: they re-run against the
cached clone on every request, so a deployment-mode change (or a ceiling change) applies
immediately.

Concurrency: clones land in a per-request staging directory, outside any lock, and are
installed with a `rename`. Everything that changes the installed entries, and the lookup that hands
one to a request, runs under the cache lock (`_cache_locked`): a `threading.Lock` for the threads of
this process, and a lock file in the cache directory for every worker process sharing it. A request
reads the clone it was handed off that lock: under it, the lookup or the install pins the clone,
and the pin is released when the request leaves `pinned_package`. A pin is a lock file of its own
under `.pins/`, held by the request, which the eviction (under the cache lock) tries without waiting:
a clone with a pin still held is never evicted, whichever thread or process evicts, and a pin whose
holder ended without releasing it, its process gone, is free and removed. An eviction that had to
spare a pinned clone to stay over the bounds leaves a marker, and the request releasing the last pin
runs the eviction again, so the bounds converge once nothing reads the clones; meanwhile every install
evicts what no request pins. The listing of one
package therefore holds up no other request, and the slow steps, `git ls-remote`, the clone, the
location of the package and the reads of its files, all run off the cache lock. The resolution
seam (`pipelex_api.method_source`) reads everything it needs out of the clone inside
`pinned_package`, before the run starts, so a pin is never held across a run.
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import NamedTuple

from filelock import FileLock, Timeout
from mthds.protocol.problem.registry import CoreCode
from pipelex import log
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.methods.exceptions import MethodFetchError, MethodPackageTooLargeError
from pipelex.methods.fetching import FetchedMethodPackage, ensure_package_within_bounds, fetch_method_package
from pipelex.methods.method_ref import MethodRef
from pipelex.methods.package_locator import locate_package_in_clone
from pipelex.methods.package_reason import MethodPackageReason
from pipelex.system.environment import get_optional_env

from pipelex_api.exceptions import RunnerMisconfiguredError
from pipelex_api.limits import MAX_METHOD_CACHE_AGE_SECONDS, MAX_METHOD_CACHE_CLONES, MAX_METHOD_CACHE_TOTAL_BYTES

LS_REMOTE_TIMEOUT_SECONDS = 60

_STAGING_DIR_NAME = ".staging"
_LOCK_FILE_NAME = ".lock"
_PINS_DIR_NAME = ".pins"
_EVICTION_PENDING_NAME = ".eviction-pending"
_PIN_SUFFIX = ".pin"
_DEFAULT_CACHE_DIR_NAME = "pipelex-api-method-cache"
METHOD_CACHE_DIR_ENV = "METHOD_CACHE_DIR"
_GIT_TERMINAL_PROMPT_ENV = "GIT_TERMINAL_PROMPT"


def disable_git_terminal_prompts() -> None:
    """Keep every git this server runs from asking for credentials on a terminal it does not have.

    The server's git (`git ls-remote` here, the clones `mthds` runs) inherits the process's environment. With no terminal,
    a repository asking for credentials would make git try to prompt; `GIT_TERMINAL_PROMPT=0` makes it fail at once
    instead. A value the operator set is kept.
    """
    os.environ.setdefault(_GIT_TERMINAL_PROMPT_ENV, "0")


def _git_environment() -> dict[str, str]:
    """The environment git runs with: the process's, terminal prompts off unless the operator set otherwise."""
    return {_GIT_TERMINAL_PROMPT_ENV: "0", **os.environ}


def _run_ls_remote(*, clone_url: str, ref_patterns: list[str], ref_str: str) -> list[tuple[str, str]]:
    """Run `git ls-remote` for the given ref patterns and return `(sha, ref_name)` pairs.

    Raises:
        MethodFetchError: If git is unavailable, the remote cannot be reached, or the call times out.
    """
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv, no shell; the URL is derived from the validated address grammar
            ["git", "ls-remote", clone_url, *ref_patterns],  # noqa: S607
            env=_git_environment(),
            capture_output=True,
            text=True,
            check=True,
            timeout=LS_REMOTE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        msg = "git is not installed or not found on PATH"
        raise MethodFetchError(msg).with_error_code(PipelexErrorCode.CONFIG_DEPENDENCY_MISSING) from exc
    except subprocess.CalledProcessError as exc:
        # One exit status covers a repository that does not exist and a host that does not answer, so the code is the
        # transient one until the fetch tells them apart (L-261015-09d338).
        msg = f"Failed to fetch method '{ref_str}': could not reach the repository ({exc.stderr.strip()})"
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=ref_str) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"Timed out resolving method '{ref_str}' against the remote repository"
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=ref_str) from exc

    pairs: list[tuple[str, str]] = []
    for line in result.stdout.strip().splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            pairs.append((parts[0], parts[1]))
    return pairs


def resolve_remote_commit_sha(*, ref: MethodRef, clone_url: str | None = None) -> str:
    """Resolve a method reference to the commit SHA it currently points at, without cloning.

    For a `@<tag>` reference, only `refs/tags/<tag>` is consulted — a branch of the same
    name does not count, so `@main` is refused here, before any clone (the same tags-only
    rule `pipelex.methods.fetching.ensure_cloned_at_tag` enforces after a clone). For an
    annotated tag the peeled (`^{}`) commit SHA is returned, matching what `rev-parse HEAD`
    reports inside a clone at that tag. A bare reference resolves the default branch `HEAD`.

    Args:
        ref: The parsed method reference.
        clone_url: Override for the derived clone URL (tests, non-default remotes).

    Returns:
        The full commit SHA the reference resolves to right now.

    Raises:
        MethodFetchError: If the remote cannot be reached, or `@<tag>` does not name a tag.
    """
    effective_clone_url = clone_url or ref.clone_url
    if ref.tag:
        pairs = _run_ls_remote(
            clone_url=effective_clone_url,
            ref_patterns=[f"refs/tags/{ref.tag}", f"refs/tags/{ref.tag}^{{}}"],
            ref_str=ref.ref_str,
        )
        peeled = [sha for sha, name in pairs if name.endswith("^{}")]
        if peeled:
            return peeled[0]
        direct = [sha for sha, name in pairs if name == f"refs/tags/{ref.tag}"]
        if direct:
            return direct[0]
        msg = (
            f"'{ref.tag}' in method reference '{ref.ref_str}' does not name a git tag on the repository — "
            f"`@<tag>` pins a git tag (recommended form vX.Y.Z); branch names are not accepted."
        )
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_NOT_FOUND).for_method_ref(method_ref=ref.ref_str)
    pairs = _run_ls_remote(clone_url=effective_clone_url, ref_patterns=["HEAD"], ref_str=ref.ref_str)
    head = [sha for sha, name in pairs if name == "HEAD"]
    if not head:
        msg = f"The repository behind method reference '{ref.ref_str}' has no HEAD (empty repository?)"
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_NOT_FOUND).for_method_ref(method_ref=ref.ref_str)
    return head[0]


def _directory_size_bytes(directory: Path) -> int:
    total = 0
    for file_path in directory.rglob("*"):
        if file_path.is_file() and not file_path.is_symlink():
            total += file_path.stat().st_size
    return total


class _ClonePin(NamedTuple):
    """A request's pin on one cached clone: the lock file it holds, which the eviction finds held."""

    lock: FileLock
    path: Path


class MethodCloneCache:
    """SHA-keyed, bounded, on-disk cache of method-package clones (see the module docstring)."""

    def __init__(self, *, root_dir: Path) -> None:
        self._root = root_dir
        self._root.mkdir(parents=True, exist_ok=True)
        self._thread_lock = threading.Lock()
        self._file_lock = FileLock(self._root / _LOCK_FILE_NAME)

    @contextmanager
    def _cache_locked(self) -> Generator[None, None, None]:
        """Hold the cache against every other thread of this process and every process sharing its directory.

        The threads of this process queue on the `threading.Lock`, so only one of them at a time waits on the lock file,
        which the operating system releases when its holder's process ends, however it ends.
        """
        with self._thread_lock, self._file_lock:
            yield

    @contextmanager
    def pinned_package(self, *, ref: MethodRef, clone_url: str | None = None) -> Generator[FetchedMethodPackage, None, None]:
        """The package a reference points at, its clone kept from eviction until the caller leaves the block.

        The reference is resolved to its commit SHA, and on a miss cloned into staging, before the cache is taken. The
        lookup, or the install, pins the clone under the cache lock (`_cache_locked`) and releases the lock: the package
        is located, bounded and read by the caller off it, while no thread and no process can evict the pinned clone. The
        pin is released when the caller leaves the block, which the caller keeps to its reads of the clone.

        Always re-runs package location and the bounds check against the (possibly cached)
        clone — only the clone itself is cached, never a verdict about it.

        Args:
            ref: The parsed method reference.
            clone_url: Override for the derived clone URL (tests, non-default remotes).

        Raises:
            MethodFetchError: If SHA resolution or the clone fails, or `@<tag>` is not a tag.
            MethodPackageNotFoundError: If no package matches the requested address.
            MethodPackageAmbiguityError: If more than one package matches.
            MethodPackageTooLargeError: If the selected package exceeds the ceilings, or the clone alone exceeds the
                cache's byte bound.
            MethodPackageSymlinkError: If the selected package contains a symlink.
        """
        commit_sha = resolve_remote_commit_sha(ref=ref, clone_url=clone_url)
        hit_pin: _ClonePin | None = None
        clone_dir = self._root / commit_sha
        with self._cache_locked():
            if clone_dir.is_dir():
                os.utime(clone_dir)  # LRU bookkeeping: mtime is the eviction order
                hit_pin = self._pin(clone_dir=clone_dir)
        if hit_pin is not None:
            try:
                yield self._package_from_clone(ref=ref, clone_dir=clone_dir, commit_sha=commit_sha)
            finally:
                self._unpin(pin=hit_pin)
            return

        # Miss: clone into a per-request staging dir (outside the lock — clones are slow), then
        # install. A tag repointed between ls-remote and clone resolves to the clone's ACTUAL
        # commit SHA — that is what gets recorded and keyed, never the stale one.
        staging_root = self._root / _STAGING_DIR_NAME
        staging_root.mkdir(parents=True, exist_ok=True)
        staging_dir = staging_root / uuid.uuid4().hex
        try:
            fetched = fetch_method_package(ref=ref, dest_dir=staging_dir, clone_url=clone_url)
            _ensure_clone_fits_the_cache(clone_dir=staging_dir, ref=ref)
            target_dir = self._root / fetched.commit_sha
            with self._cache_locked():
                if target_dir.exists():
                    # Another request installed the same SHA while this one was cloning; its copy is identical (same commit).
                    log.debug(f"A concurrent request installed method clone {fetched.commit_sha} first, and its copy is used")
                else:
                    staging_dir.rename(target_dir)
                os.utime(target_dir)  # the clone just installed, or used, is the newest entry
                install_pin = self._pin(clone_dir=target_dir)
                self._evict(keep=target_dir)
            try:
                yield self._package_from_clone(ref=ref, clone_dir=target_dir, commit_sha=fetched.commit_sha)
            finally:
                self._unpin(pin=install_pin)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    def _pin(self, *, clone_dir: Path) -> _ClonePin:
        """Pin `clone_dir` against eviction: take a lock file of its own, which the eviction finds held. Under the cache lock."""
        pins_dir = self._root / _PINS_DIR_NAME
        pins_dir.mkdir(exist_ok=True)
        pin_path = pins_dir / f"{clone_dir.name}.{uuid.uuid4().hex}{_PIN_SUFFIX}"
        # Not thread-local: a request may leave its block on another thread than the one that entered it.
        pin_lock = FileLock(pin_path, thread_local=False)
        pin_lock.acquire()
        return _ClonePin(lock=pin_lock, path=pin_path)

    def _unpin(self, *, pin: _ClonePin) -> None:
        """Release a pin; the last one released runs the eviction an earlier one left pending for the pinned clones.

        Run while other pins hold, the eviction could only take the clones nobody reads, newer ones included, and leave
        the older pinned ones; the last release lets it evict in the order of last use.
        """
        with self._cache_locked():
            pin.lock.release()
            pin.path.unlink(missing_ok=True)
            pending_marker = self._root / _EVICTION_PENDING_NAME
            if pending_marker.exists() and not self._pinned_clone_names():
                pending_marker.unlink(missing_ok=True)
                self._evict(keep=None)

    def _pinned_clone_names(self) -> set[str]:
        """The names of the clones some request still pins, removing the pins whose holder ended. Under the cache lock.

        A pin is held while its lock file is: trying it without waiting fails for a live pin, whichever thread or process
        holds it, and succeeds for one whose process ended without releasing it, which the operating system released.
        """
        pins_dir = self._root / _PINS_DIR_NAME
        if not pins_dir.is_dir():
            return set()
        pinned: set[str] = set()
        for pin_path in pins_dir.iterdir():
            if not pin_path.name.endswith(_PIN_SUFFIX):
                continue
            probe = FileLock(pin_path, thread_local=False)
            try:
                probe.acquire(timeout=0)
            except Timeout:
                pinned.add(pin_path.name.split(".", 1)[0])
                continue
            probe.release()
            pin_path.unlink(missing_ok=True)
        return pinned

    def enforce_bounds(self) -> None:
        """Evict what the age, count and byte bounds leave no room for, keeping nothing for being the newest.

        Run once when the process first uses the cache, so the bounds of this start apply to the entries an earlier
        process left, whatever bounds it ran with.
        """
        with self._cache_locked():
            self._evict(keep=None)

    def _package_from_clone(self, *, ref: MethodRef, clone_dir: Path, commit_sha: str) -> FetchedMethodPackage:
        """Locate + bound the requested package inside a cached clone (never cached themselves)."""
        located = locate_package_in_clone(clone_root=clone_dir, requested_address=ref.address)
        ensure_package_within_bounds(package_dir=located.package_dir, package_address=located.full_address)
        return FetchedMethodPackage(
            ref=ref,
            full_address=located.full_address,
            commit_sha=commit_sha,
            clone_dir=clone_dir,
            package_dir=located.package_dir,
            manifest=located.manifest,
        )

    def _evict(self, *, keep: Path | None) -> None:
        """Enforce the age, count, and byte bounds — an entry over the byte bound by itself first, then oldest-first.

        Called with the cache held (`_cache_locked`). An entry some request pins is spared, as is `keep`, the one the
        caller has just pinned. That entry was refused before its install had it been larger than the byte bound by
        itself, so once every other entry is gone the bounds hold. When sparing pinned entries leaves the cache over its
        bounds, a marker asks the request releasing a pin to run the eviction again.
        """
        pinned_names = self._pinned_clone_names()
        entries = sorted(
            (entry for entry in self._root.iterdir() if entry.is_dir() and entry.name not in {_STAGING_DIR_NAME, _PINS_DIR_NAME}),
            key=lambda entry: entry.stat().st_mtime,
        )
        now = time.time()
        survivors: list[tuple[Path, int]] = []
        spared: set[Path] = set()
        for entry in entries:
            if entry == keep or entry.name in pinned_names:
                spared.add(entry)
                survivors.append((entry, _directory_size_bytes(entry)))
                continue
            if now - entry.stat().st_mtime > MAX_METHOD_CACHE_AGE_SECONDS:
                shutil.rmtree(entry, ignore_errors=True)
                continue
            entry_bytes = _directory_size_bytes(entry)
            if entry_bytes > MAX_METHOD_CACHE_TOTAL_BYTES:
                # No room could ever hold it, so it goes before any entry within the bound is evicted for it.
                shutil.rmtree(entry, ignore_errors=True)
                continue
            survivors.append((entry, entry_bytes))
        clone_count = len(survivors)
        total_bytes = sum(entry_bytes for _, entry_bytes in survivors)
        evictable = [(entry, entry_bytes) for entry, entry_bytes in survivors if entry not in spared]
        while evictable and (clone_count > MAX_METHOD_CACHE_CLONES or total_bytes > MAX_METHOD_CACHE_TOTAL_BYTES):
            oldest, oldest_bytes = evictable.pop(0)
            clone_count -= 1
            total_bytes -= oldest_bytes
            shutil.rmtree(oldest, ignore_errors=True)
        pending_marker = self._root / _EVICTION_PENDING_NAME
        spared_beyond_keep = any(entry != keep for entry in spared)
        if spared_beyond_keep and (clone_count > MAX_METHOD_CACHE_CLONES or total_bytes > MAX_METHOD_CACHE_TOTAL_BYTES):
            pending_marker.touch()
        else:
            pending_marker.unlink(missing_ok=True)


def _ensure_clone_fits_the_cache(*, clone_dir: Path, ref: MethodRef) -> None:
    """Refuse a fresh clone larger than the cache's byte bound by itself, before it is installed.

    Raises:
        MethodPackageTooLargeError: The clone takes more bytes than `MAX_METHOD_CACHE_TOTAL_BYTES`, naming its size and the
            limit.
    """
    clone_bytes = _directory_size_bytes(clone_dir)
    if clone_bytes > MAX_METHOD_CACHE_TOTAL_BYTES:
        msg = (
            f"The repository behind method reference '{ref.ref_str}' takes {clone_bytes} bytes once cloned, over the "
            f"{MAX_METHOD_CACHE_TOTAL_BYTES}-byte limit of this server's method cache, so it is not kept."
        )
        raise MethodPackageTooLargeError(msg).with_params(reason=MethodPackageReason.REPOSITORY_TOO_LARGE, limit=MAX_METHOD_CACHE_TOTAL_BYTES)


def _ensure_default_root_is_private(*, root_dir: Path) -> None:
    """Create the default cache root private to this process's user, or refuse one another user could write.

    The default root sits under the system temp dir, which other local accounts may share, so its name is one anyone could
    take first. The root is created with mode 0700; an existing one is used only when it is a real directory, owned by this
    process's user, that neither its group nor others can write, and one others can only read, as an earlier release left
    it, is closed to them. Windows keeps a temp dir per user, so it is not checked.

    Raises:
        RunnerMisconfiguredError: The default root is a link, belongs to another user, or others can write it; naming
            `METHOD_CACHE_DIR`, which names a private directory instead.
    """
    if sys.platform == "win32":
        root_dir.mkdir(parents=True, exist_ok=True)
        return
    root_dir.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(root_dir):
        root_dir.mkdir(mode=0o700, exist_ok=True)
    root_stat = root_dir.lstat()
    problem: str | None = None
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        problem = "is not a directory of its own"
    elif root_stat.st_uid != os.getuid():
        problem = "belongs to another user"
    elif root_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        # What others could write there may already be there, so tightening its mode now would not make it trustworthy.
        problem = "can be written by other users"
    elif root_stat.st_mode & 0o077:
        # Only this user could ever write it, as an earlier release left it: closing it to others keeps what it holds private.
        root_dir.chmod(0o700)
    if problem is not None:
        msg = (
            f"The method cache's default directory '{root_dir}' {problem}, so this server does not keep fetched methods "
            f"in it: remove it, or set {METHOD_CACHE_DIR_ENV} to a directory only this server's user can write."
        )
        raise RunnerMisconfiguredError(msg, component=METHOD_CACHE_DIR_ENV)


@cache
def get_method_clone_cache() -> MethodCloneCache:
    """The per-instance clone cache singleton.

    The root directory is `METHOD_CACHE_DIR` when set, which the operator answers for, else a fixed directory under the
    system temp dir, kept private to this process's user (`_ensure_default_root_is_private`) — per instance, surviving
    requests but not the host, which is exactly the cache's contract (a cold instance re-clones once per SHA).

    Raises:
        RunnerMisconfiguredError: The default root is not this process's user's alone.
    """
    configured = get_optional_env(METHOD_CACHE_DIR_ENV)
    root_dir: Path
    if configured:
        root_dir = Path(configured)
    else:
        root_dir = Path(tempfile.gettempdir()) / _DEFAULT_CACHE_DIR_NAME
        _ensure_default_root_is_private(root_dir=root_dir)
    clone_cache = MethodCloneCache(root_dir=root_dir)
    clone_cache.enforce_bounds()
    return clone_cache
