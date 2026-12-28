"""Resolve a `method_ref` into a method tree: fetch, read from the commit's git objects, list, refuse.

The wire field `method_ref` carries a globally resolvable address —
`github.com/<owner>/<repo>[/<selector>][@<tag>]` — and THIS runner is its resolver (the
layered extension policy's Rule 3: an address needs no catalog, so it is a layer-2 concept;
the hosted-only `method_id` never reaches this server). The grammar, the fetch-at-tag, the
manifest-identity package location and the bounds all live in `pipelex.methods`; this module
composes them behind the SHA-keyed clone cache (`pipelex_api.method_cache`), so a package is
cached by its commit and a second request for the package at the same commit fetches nothing.

The package is a method tree (`mthds/docs/spec/method-tree.md`): the files of the package's directory in the resolved
commit, read from the commit's git objects as stored, with no checkout filter, line-ending conversion or
`export-ignore`, so its digest is the same on every machine, and filtered by the membership rule read with that
commit's own `.gitignore` files and the package's own `exclude` patterns. A submodule contributes no file, and a
symbolic link committed in the package is refused unless the rule excludes it. The tree's digest is recorded in the
run's provenance (`method_provenance.tree_digest`), beside the commit and the `display_name` the package's manifest
declares, which the fetched package's own provenance already carries.

The packages a package ships under its own `.mthds/methods/<name>/`, the layout of the local method cache, are out of
its tree (a dot directory), and each becomes a dependency tree of its own, keyed by the address its manifest declares,
as a dependency a request sends in `dependencies` is. They are counted before any tree is listed, and refused past
`MAX_METHOD_DEPENDENCIES`. The work of a listing's exclusion patterns is bounded in steps
(`PIPELEX_MAX_FETCHED_PACKAGE_MATCH_STEPS`): the package's own tree may take that many, and the packages it ships share
as many again in equal parts, so what a request makes the runner match never grows with the packages shipped.

Every route taking a `method_ref` — the run routes, `/validate`, and the crate routes `/resolve`, `/codegen` and
`/pipe-io` — uses :func:`fetched_method_async`: the tree and its dependency trees, read in full, which the routes write out
and load as a request's `files` are (`pipelex_api.method_tree_request`), so a fetched package and a sent method run the
same path, the files a step reads, such as a `PipeDocGen` template, included.

A fetch is blocking work as long as the repository takes to answer: `git ls-remote`, a clone on a cache miss, and the
reads of the package out of the clone. It runs off the event loop, in the method-fetch pool (`METHOD_FETCH_THREADS`), so a
slow fetch holds up no other request of the process, `/health` included. The pool is its own, rather than asyncio's
default executor or the method-load pool, and bounded: at most `METHOD_FETCH_MAX_THREADS` fetches run at once in a process,
so at most that many clones are staged at once, and a fetch asked for while every thread is busy waits for one to free, its
caller awaiting on the event loop; slow fetches never take the threads that method loads and the process's other blocking
calls run in. Each caller's fetches running or waiting are counted, and the request of each waits a bounded time
(`MethodFetches`): past `MAX_METHOD_FETCHES_PER_CALLER` a caller's new fetch is answered 429, and past
`METHOD_FETCH_DEADLINE_SECONDS` a request is answered 503, both `runtime.unavailable`.

The security gate (packaging invariant 7 — execution locus decides) is the request tree's
(`pipelex_api.method_tree_request.ensure_python_allowed`): on a deployment that is not sandbox-hosted, a package
carrying any `.py` is refused with a 501 `pipelex.deployment.custom_code_requires_sandbox`; on a sandbox-hosted one, PipeFunc `.py` is
acceptable but a package declaring `StructuredContent` subclasses is refused (`MethodStructuresRefusedError`, a 422
`pipelex.deployment.python_structures_refused`).

Everything a run needs is read OUT of the cached clone before this module returns — the tree's bytes into memory —
while the clone is pinned against eviction (`MethodCloneCache.pinned_package`), so cache eviction never races a read or
a running pipeline.
"""

import asyncio
import os
import shutil
import subprocess
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import NamedTuple

from mthds.method_tree.models import TreeLimits
from mthds.protocol.problem.registry import CoreCode
from pipelex import log
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.libraries.method_trees import fetched_package_tree_limits, list_package_method_tree, local_tree_limits
from pipelex.methods.exceptions import MethodFetchError
from pipelex.methods.fetch_git import isolated_git_environment
from pipelex.methods.fetch_limits import MAX_FETCHED_PACKAGE_MATCH_STEPS
from pipelex.methods.fetching import FetchedMethodPackage, MethodProvenance
from pipelex.methods.method_ref import parse_method_ref
from pipelex.methods.package_reason import MethodPackageReason
from pipelex.system.caller_identity import CallerIdentity
from pipelex.tools.misc.async_utils import WorkerThreads

from pipelex_api.exceptions import RunnerRequestError
from pipelex_api.limits import MAX_METHOD_FETCHES_PER_CALLER, METHOD_FETCH_DEADLINE_SECONDS
from pipelex_api.method_cache import get_method_clone_cache
from pipelex_api.method_tree_request import (
    RequestMethod,
    RequestTree,
    add_dependency,
    dependency_address_of,
    ensure_dependency_count_within_limit,
    ensure_method_within_limits,
    ensure_tree_within_limits,
    is_package_dir_name,
)

GIT_TIMEOUT_SECONDS = 60
# The git modes of a tree entry this reader treats apart from a file: an executable file, a symbolic link, and a submodule's commit.
_GIT_MODE_EXECUTABLE = "100755"
_GIT_MODE_SYMLINK = "120000"
_GIT_MODE_SUBMODULE = "160000"
# Where a package ships the method packages it calls, the layout of the local method cache.
_VENDORED_METHODS_DIR = Path(".mthds") / "methods"

#: How many `method_ref` fetches run at once in a process, and so how many clones are staged at once.
METHOD_FETCH_MAX_THREADS = 4

METHOD_FETCH_THREADS = WorkerThreads(name="pipelex-api-method-fetch", max_workers=METHOD_FETCH_MAX_THREADS)

#: The dependency a refused or timed-out `method_ref` fetch names, which the operator reads on its record.
METHOD_FETCHES_DEPENDENCY = "method_fetches"


class FetchedMethod(NamedTuple):
    """A fetched package as a method: its tree with the dependency trees it ships, and what the run records."""

    request_method: RequestMethod
    package: FetchedMethodPackage
    provenance: MethodProvenance

    @property
    def label(self) -> str:
        """How messages name the package: its address, quoted."""
        return f"'{self.package.full_address}'"


class _GitTreeEntry(NamedTuple):
    mode: str
    object_sha: str
    path: str


def _run_git(*, clone_dir: Path, args: list[str], stdin: bytes | None, package_address: str) -> bytes:
    """Run one git command on a cached clone, its output as bytes.

    Raises:
        MethodFetchError: git is not installed, the command fails, or it times out.
    """
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv, no shell; every argument is ours or an object id git printed
            ["git", "-C", str(clone_dir), *args],  # noqa: S607
            env=isolated_git_environment(clone_url=None),
            input=stdin,
            capture_output=True,
            check=True,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        msg = "git is not installed or not found on PATH"
        raise MethodFetchError(msg).with_error_code(PipelexErrorCode.CONFIG_DEPENDENCY_MISSING) from exc
    except subprocess.CalledProcessError as exc:
        msg = f"Could not read method package '{package_address}' from its commit: {exc.stderr.decode('utf-8', errors='replace').strip()}"
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=package_address) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"Timed out reading method package '{package_address}' from its commit"
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=package_address) from exc
    return result.stdout


def _package_tree_entries(*, package: FetchedMethodPackage) -> list[_GitTreeEntry]:
    """Every entry of the package's directory in the fetched commit, by its path relative to the package's directory.

    Raises:
        MethodFetchError: git cannot list the commit's tree, or a path in it is not UTF-8 text.
    """
    package_rel = package.package_dir.relative_to(package.clone_dir).as_posix()
    # The clone the cache keys by the resolved commit is checked out at that commit, so its HEAD is the commit.
    args = ["ls-tree", "-r", "-z", "--full-tree", "HEAD"]
    prefix = ""
    if package_rel != ".":
        args += ["--", f":(literal){package_rel}"]
        prefix = f"{package_rel}/"
    output = _run_git(clone_dir=package.clone_dir, args=args, stdin=None, package_address=package.full_address)
    entries: list[_GitTreeEntry] = []
    for record in output.split(b"\0"):
        if not record:
            continue
        header, _, raw_path = record.partition(b"\t")
        mode, _, rest = header.decode("ascii").partition(" ")
        _, _, object_sha = rest.partition(" ")
        try:
            path = raw_path.decode("utf-8")
        except UnicodeDecodeError as exc:
            msg = f"Method package '{package.full_address}' holds a file whose name is not UTF-8 text, which no method tree can hold."
            raise (
                MethodFetchError(msg).with_error_code(CoreCode.METHOD_PACKAGE_INVALID).with_params(reason=MethodPackageReason.FILE_NAME_NOT_UTF8)
            ) from exc
        if not path.startswith(prefix):
            continue
        entries.append(_GitTreeEntry(mode=mode, object_sha=object_sha, path=path.removeprefix(prefix)))
    return entries


def _read_git_objects(*, package: FetchedMethodPackage, object_shas: list[str]) -> dict[str, bytes]:
    """The contents of these blobs of the clone, read in one `git cat-file --batch`, by object id.

    Raises:
        MethodFetchError: git cannot read an object, or its answer is not the one asked for.
    """
    if not object_shas:
        return {}
    unique_shas = sorted(set(object_shas))
    output = _run_git(
        clone_dir=package.clone_dir,
        args=["cat-file", "--batch"],
        stdin="".join(f"{object_sha}\n" for object_sha in unique_shas).encode("ascii"),
        package_address=package.full_address,
    )
    contents: dict[str, bytes] = {}
    cursor = 0
    for object_sha in unique_shas:
        line_end = output.index(b"\n", cursor)
        header = output[cursor:line_end].decode("ascii").split(" ")
        if len(header) != 3 or header[0] != object_sha:
            msg = f"Could not read the object {object_sha} of method package '{package.full_address}' from its commit."
            raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_FETCH_FAILED).for_method_ref(method_ref=package.full_address)
        size = int(header[2])
        start = line_end + 1
        contents[object_sha] = output[start : start + size]
        cursor = start + size + 1
    return contents


def _stage_package(*, package: FetchedMethodPackage, staging_dir: Path) -> None:
    """Write the package's directory as its commit stores it into `staging_dir`, from the clone's git objects.

    A symbolic link is written as one, for the tree's lister to refuse unless the membership rule excludes it, and a
    submodule contributes no file.
    """
    entries = _package_tree_entries(package=package)
    blobs = _read_git_objects(package=package, object_shas=[entry.object_sha for entry in entries if entry.mode != _GIT_MODE_SUBMODULE])
    for entry in entries:
        if entry.mode == _GIT_MODE_SUBMODULE:
            continue
        target = staging_dir.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        data = blobs[entry.object_sha]
        if entry.mode == _GIT_MODE_SYMLINK:
            target.symlink_to(os.fsdecode(data))
            continue
        target.write_bytes(data)
        if entry.mode == _GIT_MODE_EXECUTABLE:
            target.chmod(0o755)


def _shipped_package_dirs(*, package_root: Path) -> list[Path]:
    """The directories of the packages a staged package ships under `.mthds/methods/`, in name order.

    A shipped package is a directory with a name a package's directory can take, as a `bundle_b64` archive's are
    (`read_archive_method`); anything else under `.mthds/methods/` is no package.
    """
    vendored_root = package_root / _VENDORED_METHODS_DIR
    if not vendored_root.is_dir():
        return []
    return [
        vendored_dir
        for vendored_dir in sorted(vendored_root.iterdir())
        if vendored_dir.is_dir() and not vendored_dir.is_symlink() and is_package_dir_name(vendored_dir.name)
    ]


def _read_listed_tree(*, root: Path, package_address: str, label: str, limits: TreeLimits) -> RequestTree:
    """List a staged package directory as a method tree under `limits` and read every file of it into memory.

    Raises:
        MethodTreeLoadError: The standard refused the tree, it passed a limit, or it could not be read.
    """
    tree = list_package_method_tree(root=root, package_address=package_address, limits=limits)
    contents = {tree_path: tree.file_location(tree_path).read_bytes() for tree_path in tree.tree_paths}
    request_tree = RequestTree.make_from_contents(contents=contents)
    ensure_tree_within_limits(tree=request_tree, label=label)
    return request_tree


def _read_package_method(*, package: FetchedMethodPackage) -> RequestMethod:
    """The package's tree and the dependency trees it ships, read from the commit's git objects.

    The staging directory is read into memory and removed here, and a route loading the method writes the tree out a
    second time (`written_method`), rather than loading the staged directory in place. The staged copy is the commit
    as git holds it: files the membership rule leaves out of the tree, symlinks, and entries under `.mthds/methods/`
    that are no package all stay in it, so loading it would load more than the tree. The tree is needed in memory
    anyway, for the Python policy, the limits, the `include_files` echo and the blob store, and every method a route
    loads, sent or fetched, is then written by the one `written_method`, which owns its teardown.
    """
    staging_dir = Path(tempfile.mkdtemp(prefix="pipelex-package-"))
    try:
        package_root = staging_dir / "package"
        package_root.mkdir()
        _stage_package(package=package, staging_dir=package_root)
        label = f"Method package '{package.full_address}'"
        shipped_dirs = _shipped_package_dirs(package_root=package_root)
        # Each shipped package is listed on its own, so they are counted before anything is listed.
        ensure_dependency_count_within_limit(dependency_count=len(shipped_dirs), label=label)
        machine_limits = local_tree_limits()
        own_limits = fetched_package_tree_limits(limits=machine_limits, max_match_steps=MAX_FETCHED_PACKAGE_MATCH_STEPS)
        tree = _read_listed_tree(root=package_root, package_address=package.full_address, label=label, limits=own_limits)
        dependencies: dict[str, RequestTree] = {}
        if shipped_dirs:
            # The shipped packages share one budget in equal parts, so their number does not multiply the work.
            shipped_share = max(1, MAX_FETCHED_PACKAGE_MATCH_STEPS // len(shipped_dirs))
            shipped_limits = fetched_package_tree_limits(limits=machine_limits, max_match_steps=shipped_share)
            for vendored_dir in shipped_dirs:
                vendored_label = f"The package '.mthds/methods/{vendored_dir.name}/' of method package '{package.full_address}'"
                dependency_tree = _read_listed_tree(root=vendored_dir, package_address=vendored_label, label=vendored_label, limits=shipped_limits)
                root = f".mthds/methods/{vendored_dir.name}/"
                address = dependency_address_of(tree=dependency_tree, fallback_name=vendored_dir.name, label=vendored_label, root=root)
                add_dependency(dependencies=dependencies, address=address, tree=dependency_tree, label=vendored_label, root=root)
        request_method = RequestMethod(tree=tree, dependencies=dependencies)
        ensure_method_within_limits(request_method=request_method, label=label)
        return request_method
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


@contextmanager
def _fetched_package(method_ref: str, *, caller_identity: CallerIdentity) -> Generator[FetchedMethodPackage, None, None]:
    """Parse the reference and fetch its package through the SHA-keyed clone cache, its clone pinned in the block.

    Every failure mode is a distinct pipelex `MethodRefError` subclass, rendered by the
    global handler as the `problem+json` document of its code, with the status its code declares.
    """
    ref = parse_method_ref(method_ref)
    with get_method_clone_cache().pinned_package(ref=ref, caller_identity=caller_identity) as package:
        # The tag and the commit say which version of the package a hosted run executed; the tag is `None` when the
        # reference named none and the default branch was fetched.
        log.info(
            "A method reference was resolved to a package",
            fields={
                "method_ref": ref.ref_str,
                "package_address": package.provenance.address,
                "fetched_tag": package.provenance.tag,
                "commit_sha": package.provenance.commit_sha,
            },
        )
        yield package


def fetched_method(method_ref: str, *, caller_identity: CallerIdentity) -> FetchedMethod:
    """Fetch a `method_ref`'s package and read it as a method tree, with the dependency trees it ships.

    Args:
        method_ref: The raw `method_ref` string from the request.
        caller_identity: The caller of the request, whom the work policy is told a package is fetched for.

    Raises:
        MethodRefError subclasses: parse, fetch, location and bounds failures, each rendered as `problem+json` by the
            global handler.
        MethodTreeLoadError: The standard refused the package's tree (a 422 naming the package by its address).
        RequestMethodError: A tree past this runner's limits, or a shipped package without a manifest (422s).
        WorkRefusedError: The work policy refuses the clone or the package (a 422).
    """
    with _fetched_package(method_ref, caller_identity=caller_identity) as package:
        request_method = _read_package_method(package=package)
    # The package's own provenance already holds the address, the tag, the commit and the manifest's display name;
    # only the digest of the tree this runner read is added here.
    provenance = package.provenance.model_copy(update={"tree_digest": request_method.tree.tree.digest})
    return FetchedMethod(request_method=request_method, package=package, provenance=provenance)


class MethodFetches:
    """The `method_ref` fetches of this process, run in its method-fetch pool, each caller's counted and each one timed.

    A caller may have at most `max_per_caller` fetches running or waiting for a thread at once: past that, a new one is
    answered 429 `runtime.unavailable`, naming `METHOD_FETCHES_DEPENDENCY`, so that one caller holds at most that many
    places in the pool's queue, which serves the fetches in the order they came. A request waits at most
    `deadline_seconds` for its whole fetch, its wait for a thread included: past that it is answered 503
    `runtime.unavailable`, naming the same dependency, and a fetch still waiting for a thread is withdrawn. A fetch a
    thread already runs goes on to its end, within the timeouts of its own git commands, and stays counted against its
    caller until then, as it still holds its thread. The counts are this process's, as the pool is, and kept on the
    event loop, which admits fetches one at a time.
    """

    def __init__(self, *, threads: WorkerThreads, max_per_caller: int, deadline_seconds: float) -> None:
        self.threads = threads
        self.max_per_caller = max_per_caller
        self.deadline_seconds = deadline_seconds
        # caller id -> that caller's fetches running or waiting for a thread
        self._in_flight: dict[str, int] = {}
        # Every fetch not yet ended, the ones whose request was answered included, so none is collected while it runs.
        self._fetches: set[asyncio.Task[FetchedMethod]] = set()

    def in_flight(self, *, caller_id: str) -> int:
        """How many fetches of `caller_id` run or wait for a thread."""
        return self._in_flight.get(caller_id, 0)

    async def fetch(self, *, method_ref: str, caller_identity: CallerIdentity) -> FetchedMethod:
        """Fetch a `method_ref`'s package for `caller_identity` in the method-fetch pool, and read it as a method tree.

        The fetch runs in a copy of the caller's context. A cancellation of the caller withdraws a fetch still waiting
        for a thread, and lets a running one end in its thread.

        Raises:
            RunnerRequestError: A 429 `runtime.unavailable` when the caller's user already has `max_per_caller` fetches running
                or waiting, or a 503 `runtime.unavailable` when the fetch did not end within `deadline_seconds`.
            The failures of `fetched_method`.
        """
        caller_id = caller_identity.user_id
        if self.in_flight(caller_id=caller_id) >= self.max_per_caller:
            msg = f"This caller already has {self.max_per_caller} method_ref fetches running or waiting for a fetch thread"
            raise (
                RunnerRequestError(msg, answered_status=HTTPStatus.TOO_MANY_REQUESTS)
                .with_error_code(CoreCode.RUNTIME_UNAVAILABLE)
                .with_params(dependency=METHOD_FETCHES_DEPENDENCY)
            )
        self._in_flight[caller_id] = self.in_flight(caller_id=caller_id) + 1
        fetch = asyncio.create_task(self.threads.run(fetched_method, method_ref, caller_identity=caller_identity))
        self._fetches.add(fetch)
        fetch.add_done_callback(lambda ended: self._fetch_ended(fetch=ended, caller_id=caller_id))
        try:
            done, _pending = await asyncio.wait({fetch}, timeout=self.deadline_seconds)
        except asyncio.CancelledError:
            fetch.cancel()
            raise
        if not done:
            fetch.cancel()
            msg = f"The fetch of method '{method_ref}' did not end within {self.deadline_seconds} seconds"
            raise RunnerRequestError(msg).with_error_code(CoreCode.RUNTIME_UNAVAILABLE).with_params(dependency=METHOD_FETCHES_DEPENDENCY)
        return fetch.result()

    def _fetch_ended(self, *, fetch: "asyncio.Task[FetchedMethod]", caller_id: str) -> None:
        """Uncount an ended fetch, and take its outcome, which no one reads when its request was already answered."""
        self._fetches.discard(fetch)
        remaining = self.in_flight(caller_id=caller_id) - 1
        if remaining > 0:
            self._in_flight[caller_id] = remaining
        else:
            self._in_flight.pop(caller_id, None)
        if not fetch.cancelled():
            fetch.exception()


METHOD_FETCHES = MethodFetches(
    threads=METHOD_FETCH_THREADS, max_per_caller=MAX_METHOD_FETCHES_PER_CALLER, deadline_seconds=METHOD_FETCH_DEADLINE_SECONDS
)


async def fetched_method_async(*, method_ref: str, caller_identity: CallerIdentity) -> FetchedMethod:
    """Fetch a `method_ref`'s package for `caller_identity` and read it as a method tree in the method-fetch pool, off the event loop.

    The caller is the request's (`get_request_caller_identity`), its user the one the request's authentication binds: under a deployment that binds no
    identity, every request is the one caller `single-tenant`.

    Raises:
        The refusals of `MethodFetches.fetch`, and the failures of `fetched_method`.
    """
    return await METHOD_FETCHES.fetch(method_ref=method_ref, caller_identity=caller_identity)
