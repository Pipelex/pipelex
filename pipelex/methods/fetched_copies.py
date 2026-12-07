"""The copies fetch-on-miss keeps in the installed-methods store, held within a bound.

Fetch-on-miss installs each package it fetches into the installed-methods store (``~/.mthds/methods/``, or the runtime's
own store in a runtime that serves callers, ``pipelex.methods.fetch_on_miss.runtime_methods_store``), the copy
carrying the provenance sidecar its install writes. Those copies are kept within ``MAX_KEPT_FETCHED_PACKAGES`` copies and
``MAX_KEPT_FETCHED_TOTAL_BYTES`` bytes together (``pipelex.methods.fetch_limits``): after each install, the least
recently used ones are removed until the store is back within both. A use is a load answered by the copy, which marks it
(:func:`mark_fetched_copy_used`).

Only copies this runtime fetched are ever removed: a package another installer wrote, such as ``mthds install``, carries
no sidecar and is never counted nor touched. A removed copy is fetched again on its next miss, as after the host is
replaced, so the bound changes where a package is read from, never whether it loads. A copy whose files a library still
holds, for a run that may read them, or that a load used in the last ``RECENT_USE_SECONDS``, is never removed, even when
that leaves the store over the bound for a while.

The store's layout is untouched: a copy is removed whole, renamed out of discovery's sight first (a dot-prefixed
directory is never a method) and then deleted.
"""

import os
import shutil
import threading
import time
import uuid
from collections.abc import Collection
from pathlib import Path
from typing import NamedTuple

from pipelex import log
from pipelex.cli.installed_methods import PROVENANCE_FILENAME
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES
from pipelex.methods.fetch_limits import MAX_KEPT_FETCHED_PACKAGES, MAX_KEPT_FETCHED_TOTAL_BYTES
from pipelex.system.telemetry.otel_constants import OTelLogAttr
from pipelex.tools.log.error_fields import error_fields

#: How long after a load used a fetched copy it is kept whatever the bound: the time between a lookup answering a load
#: and the load holding the copy's files is short, and this covers it with room to spare.
RECENT_USE_SECONDS = 60

_REMOVAL_SUFFIX = ".removed"

# One bounding pass at a time in the process: two passes choosing the same copy would race to remove it.
_BOUNDING_LOCK = threading.Lock()


class _FetchedCopy(NamedTuple):
    """A copy of the store this runtime fetched: where it is, when a load last used it, and its bytes."""

    path: Path
    last_used: float
    size: int


def mark_fetched_copy_used(*, method_dir: Path) -> None:
    """Record that a load used the fetched copy at ``method_dir``, so the bound removes it last.

    A copy with no provenance sidecar was not fetched by this runtime and is left as it is. A copy the bound removed in
    the meantime, or whose sidecar cannot be touched, is no use to record.
    """
    try:
        # `os.utime` and not `Path.touch`, which would write a sidecar onto another installer's package.
        os.utime(method_dir / PROVENANCE_FILENAME)
    except OSError:
        return


def _directory_size(*, directory: Path) -> int:
    total = 0
    for file_path in directory.rglob("*"):
        if file_path.is_symlink() or not file_path.is_file():
            continue
        try:
            total += file_path.stat().st_size
        except OSError:
            continue
    return total


def _fetched_copies(*, store_root: Path) -> list[_FetchedCopy]:
    """The copies of ``store_root`` this runtime fetched, the least recently used first."""
    copies: list[_FetchedCopy] = []
    if not store_root.is_dir():
        return copies
    for method_dir in store_root.iterdir():
        if method_dir.name.startswith(".") or method_dir.is_symlink() or not method_dir.is_dir():
            continue
        provenance_path = method_dir / PROVENANCE_FILENAME
        try:
            last_used = provenance_path.stat().st_mtime
        except OSError:
            # No sidecar: another installer's package, which the bound never counts.
            continue
        copies.append(_FetchedCopy(path=method_dir.resolve(), last_used=last_used, size=_directory_size(directory=method_dir)))
    copies.sort(key=lambda fetched_copy: fetched_copy.last_used)
    return copies


def _is_held(*, path: Path, held_directories: set[Path]) -> bool:
    """Whether a library holds a tree listed from ``path`` or from inside it, whose files a run may still read."""
    return any(held == path or path in held.parents for held in held_directories)


def _remove_copy(*, path: Path) -> bool:
    """Take a copy out of the store: renamed out of discovery's sight, then deleted. False when it could not be renamed."""
    removed_dir = path.parent / f".{path.name}{_REMOVAL_SUFFIX}-{uuid.uuid4().hex}"
    try:
        path.rename(removed_dir)
    except OSError:
        return False
    shutil.rmtree(removed_dir, ignore_errors=True)
    return True


def bound_fetched_copies(*, store_root: Path, keep: Collection[Path]) -> None:
    """Remove the least recently used copies fetched on a miss from ``store_root`` until it holds no more than the bound.

    The pass runs after an install that succeeded, so it never fails the load that made it: a store it cannot read
    whole, for instance because another process removed a copy while it was walked, is left as it is until the next pass.

    Args:
        store_root: The installed-methods store the copies were installed into.
        keep: The copies this pass never removes: the copy just installed, and those the load it is part of resolves to.
    """
    with _BOUNDING_LOCK:
        try:
            _bound_fetched_copies(store_root=store_root, keep=keep)
        except OSError as exc:
            log.warning(
                "Could not bring the fetched methods within their bound",
                fields={OTelLogAttr.FILE_PATH: str(store_root), **error_fields(exc=exc)},
            )


def _bound_fetched_copies(*, store_root: Path, keep: Collection[Path]) -> None:
    copies = _fetched_copies(store_root=store_root)
    copy_count = len(copies)
    total_bytes = sum(fetched_copy.size for fetched_copy in copies)
    if copy_count <= MAX_KEPT_FETCHED_PACKAGES and total_bytes <= MAX_KEPT_FETCHED_TOTAL_BYTES:
        return
    kept_paths = {kept.resolve() for kept in keep}
    held_directories = {held.resolve() for held in LOCAL_METHOD_FILES.held_directories()}
    recent_since = time.time() - RECENT_USE_SECONDS
    removed_count = 0
    for fetched_copy in copies:
        if copy_count <= MAX_KEPT_FETCHED_PACKAGES and total_bytes <= MAX_KEPT_FETCHED_TOTAL_BYTES:
            break
        if fetched_copy.path in kept_paths or fetched_copy.last_used >= recent_since:
            continue
        if _is_held(path=fetched_copy.path, held_directories=held_directories):
            continue
        if not _remove_copy(path=fetched_copy.path):
            continue
        copy_count -= 1
        total_bytes -= fetched_copy.size
        removed_count += 1
    if removed_count:
        log.info(
            "Removed the least recently used fetched methods",
            fields={"removed_count": removed_count, "kept_count": copy_count, OTelLogAttr.FILE_PATH: str(store_root)},
        )
