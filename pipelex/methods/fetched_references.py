"""Which copy of the runtime's own store each reference runs.

A runtime that serves callers keeps the packages it fetches in a store of its own
(`pipelex.methods.fetch_on_miss.runtime_methods_store`), one directory per package and commit, so several versions of one
package stand side by side there. This module records, beside those copies, the one each reference resolved to, so that a
reference is answered by its own copy and never by one another reference fetched:

- a reference pinning a tag runs the commit the tag pointed at when its repository was last asked, at most
  ``TAG_CHECK_SECONDS`` ago (:attr:`HeldCopy.is_current`); past that, the runtime asks again, and a tag that moved runs its
  new commit;
- a reference pinning none keeps the first copy an unpinned reference fetched, for as long as the store holds it. Of two
  processes fetching it for the first time at once, the later to finish decides.

A record is a file of ``.references/`` in the store, named by the digest of the reference and holding the name of the
copy's directory; its modification time says when the tag was last checked, so of two checks the later one decides,
whichever ends first. An empty record is a tag known to name no copy of the store. Every process sharing the store reads the same
records. One that is lost costs a check or a fetch, never another version, so writing one never fails a load.
"""

import hashlib
import os
import tempfile
import threading
import time
from operator import itemgetter
from pathlib import Path
from typing import NamedTuple

from pipelex import log
from pipelex.cli.installed_methods import InstalledMethod, discover_method_at
from pipelex.methods.fetch_limits import MAX_KEPT_FETCHED_PACKAGES, TAG_CHECK_SECONDS
from pipelex.methods.fetched_copies import mark_fetched_copy_used
from pipelex.methods.method_ref import MethodRef
from pipelex.system.telemetry.otel_constants import OTelLogAttr
from pipelex.tools.log.error_fields import error_fields

# Dot-prefixed, so neither the discovery of methods nor the bound on the copies takes it for a package.
_REFERENCES_DIR_NAME = ".references"

# Several tags may name one commit, and so one copy: the store keeps this many records for each copy it may keep.
_RECORDS_PER_KEPT_COPY = 4

# One record is written at a time in the process, so the first copy an unpinned reference fetched stays the first.
_RECORDING_LOCK = threading.Lock()


class HeldCopy(NamedTuple):
    """The copy the store holds for a reference.

    Attributes:
        method: The copy, its provenance naming the tag of the reference, whichever reference it was fetched for.
        commit_sha: The commit it is a copy of.
        is_current: Whether the copy answers the reference without asking its repository: always for a reference pinning no
            tag, and for one pinning a tag while the tag was checked within ``TAG_CHECK_SECONDS``.
    """

    method: InstalledMethod
    commit_sha: str
    is_current: bool


def reference_key(*, ref: MethodRef) -> str:
    """The key of a reference: its address case-folded, as packages are matched, and its tag as written, since git tags are
    case-sensitive.
    """
    folded_address = ref.address.casefold()
    return folded_address if ref.tag is None else f"{folded_address}@{ref.tag}"


def _record_path(*, store_root: Path, ref: MethodRef) -> Path:
    return store_root / _REFERENCES_DIR_NAME / hashlib.sha256(reference_key(ref=ref).encode("utf-8")).hexdigest()


def _read_copy(*, copy_dir: Path, ref: MethodRef) -> InstalledMethod | None:
    """The fetched copy at `copy_dir` as `ref` finds it, or None when there is none, such as one the store's bound removed."""
    try:
        method = discover_method_at(copy_dir, seen_dirs=set())
    except OSError:
        # Removed from the store while it was read.
        return None
    if method is None or method.provenance is None:
        return None
    # Two tags may name one commit: the copy records the tag it was fetched at, and this reference's names it as well.
    return method.model_copy(update={"provenance": method.provenance.model_copy(update={"tag": ref.tag})})


def find_held_copy(*, store_root: Path, ref: MethodRef) -> HeldCopy | None:
    """The copy recorded for a reference, or None when none was, or when the store no longer holds it."""
    record_path = _record_path(store_root=store_root, ref=ref)
    try:
        copy_name = record_path.read_text(encoding="utf-8")
        checked_seconds_ago = time.time() - record_path.stat().st_mtime
    except OSError:
        return None
    if not copy_name:
        return None
    method = _read_copy(copy_dir=store_root / copy_name, ref=ref)
    if method is None or method.provenance is None:
        return None
    # A check dated in the future, by a clock set back since, says nothing of how long ago it was made.
    is_current = ref.tag is None or 0 <= checked_seconds_ago < TAG_CHECK_SECONDS
    return HeldCopy(method=method, commit_sha=method.provenance.commit_sha, is_current=is_current)


def find_copy_at_commit(*, store_root: Path, ref: MethodRef, commit_sha: str) -> InstalledMethod | None:
    """The copy of the package `ref` names at `commit_sha`, whichever reference it was fetched for, or None."""
    if not store_root.is_dir():
        return None
    for copy_dir in store_root.iterdir():
        if copy_dir.name.startswith(".") or not copy_dir.name.endswith(f"-{commit_sha}"):
            continue
        method = _read_copy(copy_dir=copy_dir, ref=ref)
        if method is not None and method.provenance is not None and method.provenance.address.casefold() == ref.address.casefold():
            return method
    return None


def mark_held_copy_used(*, store_root: Path, ref: MethodRef, method: InstalledMethod) -> None:
    """Record that a load used the copy held for `ref`, so the bounds on the store remove it, and its record, last."""
    mark_fetched_copy_used(method_dir=method.path)
    if ref.tag is not None:
        # The date of a tag's record is that of its last check, which a use is not.
        return
    try:
        os.utime(_record_path(store_root=store_root, ref=ref))
    except OSError:
        return


def record_reference(*, store_root: Path, ref: MethodRef, method: InstalledMethod, checked_at_ns: int) -> InstalledMethod:
    """Record that `ref` resolved to the copy `method`, and return the copy it runs.

    That is `method`, except when another load recorded a copy in the meantime: the first copy fetched is kept for a
    reference pinning no tag, and the copy of the latest check for one pinning a tag.

    Args:
        store_root: The runtime's own store.
        ref: The reference.
        method: The copy it resolved to.
        checked_at_ns: When its repository was asked, in nanoseconds since the epoch.
    """
    with _RECORDING_LOCK:
        if ref.tag is None or _is_checked_since(store_root=store_root, ref=ref, checked_at_ns=checked_at_ns):
            recorded = find_held_copy(store_root=store_root, ref=ref)
            if recorded is not None:
                return recorded.method
            if ref.tag is not None:
                # A later check found that the tag names no copy of the store: this load runs what its own check found.
                return method
        _write_record(store_root=store_root, ref=ref, copy_name=method.path.name, checked_at_ns=checked_at_ns)
    return method


def forget_reference(*, store_root: Path, ref: MethodRef, checked_at_ns: int) -> None:
    """Record that the tag of `ref`, asked at `checked_at_ns`, no longer names the copy recorded for it.

    The copy itself stays, for the bound to remove.
    """
    with _RECORDING_LOCK:
        if not _is_checked_since(store_root=store_root, ref=ref, checked_at_ns=checked_at_ns):
            _write_record(store_root=store_root, ref=ref, copy_name="", checked_at_ns=checked_at_ns)


def _is_checked_since(*, store_root: Path, ref: MethodRef, checked_at_ns: int) -> bool:
    """Whether the record of `ref` is of a check made after `checked_at_ns`."""
    try:
        recorded_at_ns = _record_path(store_root=store_root, ref=ref).stat().st_mtime_ns
    except OSError:
        return False
    # A record dated in the future, by a clock set back since, gives way to any check.
    return checked_at_ns < recorded_at_ns <= time.time_ns()


def _write_record(*, store_root: Path, ref: MethodRef, copy_name: str, checked_at_ns: int) -> None:
    record_path = _record_path(store_root=store_root, ref=ref)
    try:
        record_path.parent.mkdir(exist_ok=True)
        # Written whole beside its place, then moved into it: a record is never read half-written.
        descriptor, written_name = tempfile.mkstemp(dir=record_path.parent)
        written_path = Path(written_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as record_file:
                record_file.write(copy_name)
            os.utime(written_path, ns=(checked_at_ns, checked_at_ns))
            written_path.replace(record_path)
        finally:
            written_path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning(
            "Could not record which fetched copy a method reference runs",
            fields={"method_ref": ref.ref_str, OTelLogAttr.FILE_PATH: str(record_path), **error_fields(exc=exc)},
        )


def bound_references(*, store_root: Path) -> None:
    """Remove the records of copies the store no longer holds, then the oldest ones past a few for each copy it may keep."""
    dated_records: list[tuple[float, Path]] = []
    try:
        for record_path in (store_root / _REFERENCES_DIR_NAME).iterdir():
            try:
                copy_name = record_path.read_text(encoding="utf-8")
                recorded_at = record_path.stat().st_mtime
                # An empty file is the record of a tag naming no copy, or one another load is writing: it leaves among the oldest.
                if copy_name and not (store_root / copy_name).is_dir():
                    record_path.unlink(missing_ok=True)
                    continue
            except OSError:
                # Removed by another process meanwhile, or not readable: the next pass sees it again if it is still there.
                continue
            dated_records.append((recorded_at, record_path))
        dated_records.sort(key=itemgetter(0))
        excess_count = max(len(dated_records) - MAX_KEPT_FETCHED_PACKAGES * _RECORDS_PER_KEPT_COPY, 0)
        for _recorded_at, record_path in dated_records[:excess_count]:
            record_path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning(
            "Could not bring the records of fetched methods within their bound",
            fields={OTelLogAttr.FILE_PATH: str(store_root), **error_fields(exc=exc)},
        )
