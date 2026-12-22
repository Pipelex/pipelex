"""Fix convergence loop — validate → collect SAFE fixes → apply per file → re-validate.

Reuses ``validate_bundle`` wholesale (THE validator — no parallel validation pipeline).
Cascades are expected: fixing one pipe can surface the next mismatch, so the loop runs to a
fixed point bounded by ``max_iterations``. Non-convergence is a first-class, loudly-reported
outcome: a fix fingerprint proposed twice (e.g. its ops target a synthetic pipe the applier
skips) ends the loop with a ``bail_reason`` instead of spinning.

Multi-file targeting: each fix carries the declaring file as ``source`` (backfilled at the
``validate_bundle`` catch boundary from the library manager's pipe-source map), and the loop
applies it to that file — grouping the iteration's fixes per target, one tomlkit DOM per file.
Two scoping rules bound what gets touched:

- **Single-file gate** (source-less fixes): derived from the RESOLVED library dirs
  (``resolve_library_dirs``), not the raw argument — an explicit ``[]`` is genuinely
  single-file, while a ``None`` that falls through to ambient dirs (hub defaults,
  ``PIPELEXPATH``) is multi-file, where a source-less fix could patch the wrong same-named
  table and is conservatively dropped.
- **Write scope**: only files the user passed to THIS command are ever written — the entry
  file plus ``.mthds`` files under the per-call ``library_dirs``. Fixes sourced at files
  loaded via ambient resolution are excluded; when every fix is out of scope the loop bails
  loudly, naming the files and the ``-L`` remedy.

A method's folder is fixed the same way (``fix_method_folder``): the loop validates the whole
method tree, as ``validate_bundle(method_dir=...)`` judges it, with no entry file. The tree is
rooted at the nearest ``METHODS.toml`` at or above the folder, so its root is in the write scope,
not only the folder named, and so are the ``library_dirs`` passed beside it.

Each round lists the method's trees once (``pipelex.libraries.method_tree_listing``): the snapshot
and the validation of the round read the same listing, so the files a fix is bound to are those the
validation loaded. A round that writes a file ends its listing, and the next round lists anew. The
first round's listing is the caller's, when it listed the trees to resolve what it fixes.
"""

import os
from collections.abc import Awaitable, Iterable, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Protocol, Self, cast

import tomlkit
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipelex.base_exceptions import ValidationErrorItem
from pipelex.config import get_config
from pipelex.fix_ops.applier import apply_fix_ops, serialize_and_format
from pipelex.fix_ops.exceptions import FixWriteConflictError, FixWriteFailedError
from pipelex.fix_ops.file_transaction import (
    FileSnapshot,
    PendingFileUpdate,
    assert_snapshot_unchanged,
    commit_file_updates,
    read_file_snapshot,
)
from pipelex.interpreter_hub import resolve_library_dirs
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.libraries.method_trees import library_bundle_files_of, method_tree_root
from pipelex.pipe_machinery.pipe_blueprint import SIGNATURE_ONLY_KEYS
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.fixes.applicability import is_safe_fix_for_load_scope, is_target_in_write_scope
from pipelex.pipeline.validate_bundle import ValidateBundleResult, dirs_beside_method, validate_bundle
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.pipeline.validation_errors import ValidationItemCode
from pipelex.suggested_fix import DeleteKeyOp, DeleteTableOp, EnsureTableOp, FixOp, MoveKeyOp, RemapValueOp, RenameTableKeyOp, SetKeyOp, SuggestedFix
from pipelex.tools.misc.exceptions import TomlError
from pipelex.tools.misc.toml_utils import load_toml_from_path
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of

_MAIN_PIPE_KEY = "main_pipe"


class _BoundFix(NamedTuple):
    """A suggested fix pinned to the source identity snapshotted before validation."""

    fix: SuggestedFix
    snapshot: FileSnapshot

    @property
    def target_path(self) -> Path:
        return self.snapshot.path


class FixBundleResult(BaseModel):
    """Outcome of one fix run: the final verdict, the work done, and what remains."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_valid: bool
    iterations: int
    """Number of apply rounds performed (0 when the bundle was already valid)."""
    fixes_applied: list[SuggestedFix]
    """Fixes with at least one op actually applied, in application order."""
    files_written: list[str] = Field(default_factory=list)
    """Distinct files written, in first-write order across iterations (resolved paths)."""
    remaining_errors: list[ValidationErrorItem]
    """The last failed validation's structured errors; empty when ``is_valid``."""
    remaining_error_codes: list[ValidationItemCode] = Field(default_factory=empty_list_factory_of(ValidationItemCode))
    """The code each of ``remaining_errors`` takes, in its order, as ``validate`` codes the same errors: a surface that
    reports them as a problem's items reads its codes here, never re-derived without the verdict that decided them."""
    pending_signatures: list[str] | None = None
    """Qualified refs still declared as ``PipeSignature`` after a successful validation."""
    is_runnable: bool | None = None
    """Whether the fixed bundle has no pending ``PipeSignature`` placeholders."""
    bail_reason: str | None = None
    """Why the loop stopped early (no-progress repeat, out-of-scope targets, cross-file
    collision, max_iterations), if it did."""

    @model_validator(mode="after")
    def _each_remaining_error_has_its_code(self) -> Self:
        if len(self.remaining_error_codes) != len(self.remaining_errors):
            msg = (
                f"{len(self.remaining_errors)} remaining error(s) but {len(self.remaining_error_codes)} code(s): each remaining error takes one code"
            )
            raise ValueError(msg)
        return self


def _fix_fingerprint(fix: SuggestedFix) -> str:
    """Stable identity of a fix attempt: ``fix_code`` + ``source`` + every op serialized whole.

    Serializing each op rather than listing chosen fields means every field of every variant
    participates by construction — two ``rename_table_key`` ops differing only in their target
    name stay distinct fingerprints (they would otherwise collide and trip the no-progress
    bail), and a new op kind cannot silently collapse two different fixes into one identity.
    """
    op_parts = [op.model_dump_json() for op in fix.ops]
    return f"{fix.fix_code}|{fix.source}|{'|'.join(op_parts)}"


def _validation_error_items(exc: ValidateBundleError) -> list[ValidationErrorItem]:
    """Project the error's categorized lists into wire items — the same channels as its problem's items."""
    return exc.validation_error_items()


def unfixable_method_result(*, error: ValidateBundleError) -> FixBundleResult:
    """The fix verdict on a method refused before anything of it loads, such as a folder whose tree is refused.

    Invalid, with nothing applied and nothing to fix: the refusal's items are the remaining errors, as they are when
    the loop itself cannot list the trees it is about to load.
    """
    return FixBundleResult(
        is_valid=False,
        iterations=0,
        fixes_applied=[],
        files_written=[],
        remaining_errors=_validation_error_items(error),
        remaining_error_codes=error.item_codes(),
    )


def _pending_signatures_from_validation_result(validation_result: Any) -> list[str]:
    """Pending signatures reported by validation, defaulting to none for success-only mocks."""
    pending_signatures = getattr(validation_result, "pending_signatures", None)
    if not isinstance(pending_signatures, list):
        return []
    typed_pending_signatures = cast("list[Any]", pending_signatures)
    validated_pending_signatures: list[str] = []
    for pipe_ref in typed_pending_signatures:
        if not isinstance(pipe_ref, str):
            return []
        validated_pending_signatures.append(pipe_ref)
    return validated_pending_signatures


def _write_failure_path(*, error: OSError, targets: Sequence[Path]) -> Path:
    """What a failed commit could not write: the target the error names, else the directory of the file it names.

    A target is replaced from a copy staged beside it, so an error naming a file that is no target names that copy, and
    its directory is what refused the write. An error naming no file names the round's first target.
    """
    if error.filename is None:
        return targets[0]
    named = Path(os.fsdecode(error.filename))
    return named if named in targets else named.parent


def _absolute_source_path(path: Path) -> Path:
    """Normalize a source pathname without following symlinks."""
    return Path(os.path.abspath(path))


def _snapshot_loaded_sources(
    *, entry_source_path: Path | None, effective_dirs: Sequence[Path], tree_listing: MethodTreeListing
) -> dict[Path, FileSnapshot]:
    """Snapshot every source identity validation is about to load.

    Keys are lexical absolute source names, while each snapshot is pinned to the destination
    resolved at the same time. The resolved destination is also an alias when unambiguous, which
    accommodates injected managers that already report canonical source paths. A method's folder
    has no entry file: its bundles are those of its directory, among ``effective_dirs``. The trees
    are listed through ``tree_listing``, the listing the validation that follows loads them from.
    """
    source_paths: set[Path] = set()
    if entry_source_path is not None:
        source_paths.add(_absolute_source_path(entry_source_path))
    library_trees = tree_listing.library_dir_trees(library_dirs=sorted({_absolute_source_path(directory) for directory in effective_dirs}))
    source_paths.update(_absolute_source_path(bundle_file.path) for bundle_file in library_bundle_files_of(library_trees=library_trees))
    snapshots_by_source: dict[Path, FileSnapshot] = {}
    for source_path in sorted(source_paths, key=str):
        target_path = source_path.resolve()
        snapshot = read_file_snapshot(target_path)
        snapshots_by_source[source_path] = snapshot
        snapshots_by_source.setdefault(target_path, snapshot)
    return snapshots_by_source


def _bind_fixes_to_snapshots(
    fixes: list[SuggestedFix],
    *,
    entry_source_path: Path | None,
    snapshots_by_source: dict[Path, FileSnapshot],
) -> list[_BoundFix]:
    """Bind each fix once to the pre-validation file identity that supplied its source.

    A source-less fix targets the entry file. A method's folder has none, but its load is never single-file, so
    ``_safe_fixes`` has already dropped every source-less fix.
    """
    bound_fixes: list[_BoundFix] = []
    for fix in fixes:
        source_path: Path
        if fix.source is not None:
            source_path = Path(fix.source)
        elif entry_source_path is not None:
            source_path = entry_source_path
        else:
            msg = f"refusing to apply fix '{fix.fix_code}': it names no file, and a method's folder has no entry file to apply it to"
            raise FixWriteConflictError(msg)
        absolute_source = _absolute_source_path(source_path)
        snapshot = snapshots_by_source.get(absolute_source)
        if snapshot is None:
            msg = f"refusing to apply fix from '{absolute_source}': its source identity changed during validation"
            raise FixWriteConflictError(msg)
        try:
            current_target = absolute_source.resolve(strict=True)
        except FileNotFoundError as exc:
            msg = f"refusing to apply fix from '{absolute_source}': its source was removed during validation"
            raise FixWriteConflictError(msg) from exc
        if current_target != snapshot.path:
            msg = f"refusing to apply fix from '{absolute_source}': its source was retargeted during validation"
            raise FixWriteConflictError(msg)
        assert_snapshot_unchanged(snapshot)
        bound_fixes.append(_BoundFix(fix=fix, snapshot=snapshot))
    return bound_fixes


def _safe_fixes(
    items: list[ValidationErrorItem],
    *,
    is_single_file: bool,
    select_codes: Sequence[str] | None,
    ignore_codes: Sequence[str] | None,
) -> list[SuggestedFix]:
    """SAFE fixes whose target file is provable, filtered by the caller's rule selection.

    A source-less fix is only trustworthy under single-file validation: with library files
    merged in, a same-named pipe from another domain could resolve to this file's table
    (pipe codes are only unique per domain), so source-less fixes are dropped rather than
    risk patching an unrelated pipe.

    ``select_codes`` keeps only the named rules; ``ignore_codes`` drops them. Code validation
    (unknown code → loud rejection) belongs to the CLI layer, not here — the loop just filters.
    """
    fixes: list[SuggestedFix] = []
    for item in items:
        suggested_fix = item.suggested_fix
        if suggested_fix is None or not is_safe_fix_for_load_scope(suggested_fix, is_single_file=is_single_file):
            continue
        if select_codes is not None and suggested_fix.fix_code not in select_codes:
            continue
        if ignore_codes is not None and suggested_fix.fix_code in ignore_codes:
            continue
        fixes.append(suggested_fix)
    return fixes


def _partition_by_write_scope(
    fixes: list[_BoundFix],
    *,
    entry_path: Path | None,
    writable_dirs: Sequence[Path],
) -> tuple[list[_BoundFix], list[Path]]:
    """Split fixes into (writable, out-of-scope target paths).

    Writable = the entry file, plus anything under a per-call ``library_dirs`` directory.
    Files loaded via ambient resolution (hub defaults, ``PIPELEXPATH``) are read-only: the
    user did not pass them to THIS command, so their fixes are excluded rather than applied.
    """
    in_scope: list[_BoundFix] = []
    out_of_scope_paths: list[Path] = []
    for fix in fixes:
        target_path = fix.target_path
        if is_target_in_write_scope(target_path, entry_path=entry_path, writable_dirs=writable_dirs):
            in_scope.append(fix)
        else:
            out_of_scope_paths.append(target_path)
    return in_scope, out_of_scope_paths


def _is_signature_pipe_section(pipe_section: Any) -> bool:
    """Whether a raw ``[pipe.<code>]`` section is a typeless contract-only signature."""
    if not isinstance(pipe_section, dict):
        return False
    typed_section = cast("dict[Any, Any]", pipe_section)
    return "type" not in typed_section and all(key in SIGNATURE_ONLY_KEYS for key in typed_section)


class _FilePipeCodes(NamedTuple):
    """One loaded bundle file's declared domain and its concrete pipe declaration keys."""

    domain: str | None
    codes: set[str]


def _pipe_codes_by_file(*, loaded_paths: Iterable[Path]) -> dict[Path, _FilePipeCodes]:
    """Concrete pipe declaration keys (with the declaring domain) of every loaded bundle file.

    ``loaded_paths`` are the files this round's snapshot took, the entry included, so the method's trees are not
    listed again between the validation and the fixes.

    The domain is recorded because the collision scope is **per-domain**: in-body refs resolve
    within their own domain and the library keys pipes by ``domain.code``, so a same-named
    declaration in another domain is not a collision at all — only two files of the same domain
    writing the same bare code can create a state the loop cannot repair. A file whose ``domain``
    cannot be read keeps the conservative cross-domain behavior (``None`` collides with
    everything). Signature-only headers are excluded: a matching concrete definition is allowed
    to replace a ``PipeSignature`` during crate merge, so treating the header as a hard collision
    would block a valid fix. Rebuilt each iteration: multiple files can now mutate per round. A
    file that fails to parse contributes nothing here — its own problems surface through
    validation, not this scan.
    """
    all_paths: set[Path] = {loaded_path.resolve() for loaded_path in loaded_paths}
    codes_by_file: dict[Path, _FilePipeCodes] = {}
    for mthds_path in all_paths:
        try:
            toml_doc = load_toml_from_path(mthds_path)
        except TomlError:
            continue
        raw_domain = toml_doc.get("domain")
        file_domain = raw_domain if isinstance(raw_domain, str) else None
        pipe_section = toml_doc.get("pipe")
        if isinstance(pipe_section, dict):
            file_codes = {
                key
                for key, section in cast("dict[Any, Any]", pipe_section).items()
                if isinstance(key, str) and not _is_signature_pipe_section(section)
            }
        else:
            file_codes = set[str]()
        codes_by_file[mthds_path] = _FilePipeCodes(domain=file_domain, codes=file_codes)
    return codes_by_file


def _colliding_op_name(
    fix_op: FixOp,
    *,
    target_file_pipe_codes: set[str],
    other_file_pipe_codes: set[str],
) -> str | None:
    """The pipe code this op would collide with across files, or ``None`` when it cannot.

    Two op shapes can write a bare pipe code that another loaded file of the same domain already
    declares (``other_file_pipe_codes`` is built domain-scoped by the caller — see
    ``_split_cross_file_collisions``):

    - a ``[pipe]`` ``rename_table_key`` whose ``new_key`` is declared elsewhere — applying it
      would create a duplicate declaration (same domain) that the loop can never repair;
    - a root ``main_pipe`` ``set_key`` whose value is declared elsewhere while the target file
      does NOT declare that value — its paired declaration rename is exactly the case above
      (dropped), so applying the ``set_key`` alone would write an orphaned ``main_pipe``
      pointing at a pipe this file will never declare. If the target file already declares the
      value, the ``main_pipe`` remains bundle-local and safe despite same-named sibling pipes.
      The categorizer cannot see cross-file state, so this suppression lives here.
    """
    match fix_op:
        case RenameTableKeyOp():
            if fix_op.table_path == ["pipe"] and fix_op.new_key in other_file_pipe_codes:
                return fix_op.new_key
            return None
        case SetKeyOp():
            if (
                not fix_op.table_path
                and fix_op.key == _MAIN_PIPE_KEY
                and isinstance(fix_op.value, str)
                and fix_op.value in other_file_pipe_codes
                and fix_op.value not in target_file_pipe_codes
            ):
                return fix_op.value
            return None
        case EnsureTableOp() | DeleteKeyOp() | DeleteTableOp() | MoveKeyOp() | RemapValueOp():
            return None


def _split_cross_file_collisions(
    fixes: list[_BoundFix],
    *,
    codes_by_file: dict[Path, _FilePipeCodes],
) -> tuple[list[_BoundFix], list[str]]:
    """Split ``fixes`` into (kept, colliding pipe codes of the dropped ones).

    The raise-site collision gate only sees the one file being validated; in a multi-file run a
    bare pipe of the same name may live in another loaded file **of the same domain**, where
    writing it (as a ``[pipe]`` key rename or a ``main_pipe`` value) would create a duplicate
    declaration the loop can never repair. Each fix is checked against the pipe codes of every
    loaded same-domain file OTHER than its own target — a same-named pipe in another domain is
    not a collision, since the library keys pipes by ``domain.code`` and in-body refs never
    search across domains. A file whose domain could not be read is checked against every file
    (conservative). Dropped fixes simply leave their error unfixed (still reported in
    ``remaining_errors``).
    """
    kept: list[_BoundFix] = []
    colliding_names: list[str] = []
    other_codes_cache: dict[Path, set[str]] = {}
    for fix in fixes:
        target_path = fix.target_path
        target_entry = codes_by_file.get(target_path)
        target_codes = target_entry.codes if target_entry else set[str]()
        target_domain = target_entry.domain if target_entry else None
        other_codes = other_codes_cache.get(target_path)
        if other_codes is None:
            other_codes = set[str]()
            for file_path, file_entry in codes_by_file.items():
                if file_path == target_path:
                    continue
                same_domain = file_entry.domain == target_domain
                domain_unknown = file_entry.domain is None or target_domain is None
                if same_domain or domain_unknown:
                    other_codes.update(file_entry.codes)
            other_codes_cache[target_path] = other_codes
        fix_collisions = [
            name
            for fix_op in fix.fix.ops
            if (
                name := _colliding_op_name(
                    fix_op,
                    target_file_pipe_codes=target_codes,
                    other_file_pipe_codes=other_codes,
                )
            )
            is not None
        ]
        if fix_collisions:
            colliding_names.extend(fix_collisions)
        else:
            kept.append(fix)
    return kept, colliding_names


async def fix_bundle_file(
    mthds_file_path: Path,
    *,
    library_dirs: Sequence[Path] | None = None,
    writable_library_dirs: Sequence[Path] | None = None,
    allow_signatures: bool = False,
    max_iterations: int | None = None,
    select_codes: Sequence[str] | None = None,
    ignore_codes: Sequence[str] | None = None,
    tree_listing: MethodTreeListing | None = None,
) -> FixBundleResult:
    """Fix a bundle in place until valid, out of fixes, no progress, or max_iterations.

    Each iteration: validate; on failure collect the SAFE suggested fixes riding the
    structured errors; group the unseen ones by the file they target (declaring file via
    ``source``, entry file for source-less); apply each group to its file's tomlkit DOM
    (style-preserving) and write the changed files; re-validate. Only fixes with at least one
    applied op count in ``fixes_applied``. ``allow_signatures`` mirrors ``validate bundle``:
    signature placeholders are tolerated for the exit gate only, while the success result still
    reports ``pending_signatures`` and ``is_runnable``. ``max_iterations=None`` resolves to the
    ``fix_loop_max_attempts`` builder config. ``select_codes`` / ``ignore_codes`` filter which fix
    rules may apply (see ``_safe_fixes``); the CLI validates the codes before calling.
    ``tree_listing`` is the listing the caller listed the bundle's trees through, which the first
    round reads; None lists them in that round.
    """
    entry_source_path = _absolute_source_path(mthds_file_path)
    effective_dirs, _ = resolve_library_dirs(library_dirs)
    write_scope_dirs = library_dirs if writable_library_dirs is None else writable_library_dirs

    async def validate_the_bundle(*, round_listing: MethodTreeListing) -> ValidateBundleResult:
        return await validate_bundle(
            mthds_file_path=mthds_file_path, library_dirs=library_dirs, allow_signatures=allow_signatures, tree_listing=round_listing
        )

    return await _fix_to_fixed_point(
        validate=validate_the_bundle,
        entry_source_path=entry_source_path,
        effective_dirs=effective_dirs,
        writable_dirs=[Path(writable_dir).resolve() for writable_dir in write_scope_dirs] if write_scope_dirs is not None else [],
        max_iterations=max_iterations,
        select_codes=select_codes,
        ignore_codes=ignore_codes,
        tree_listing=tree_listing,
    )


async def fix_method_folder(
    *,
    method_dir: Path,
    library_dirs: Sequence[Path] | None = None,
    writable_library_dirs: Sequence[Path] | None = None,
    allow_signatures: bool = False,
    max_iterations: int | None = None,
    select_codes: Sequence[str] | None = None,
    ignore_codes: Sequence[str] | None = None,
    tree_listing: MethodTreeListing | None = None,
) -> FixBundleResult:
    """Fix a method's folder in place, judged whole, until valid, out of fixes, no progress, or max_iterations.

    The loop of ``fix_bundle_file``, validating the folder's method tree, from its entry pipe, as ``validate_bundle``
    judges a method's folder (``method_dir``), with the caller's own ``library_dirs`` loaded beside it. There is no
    entry file: every fix names the file it targets, a source-less one being dropped, since the load is never a single
    file.

    The tree is rooted at the nearest ``METHODS.toml`` at or above the folder, so a fix may target any bundle of it,
    such as a sibling of the folder named: the tree's root and the directories beside it are the write scope, or
    ``writable_library_dirs`` when given, as the ``--diff`` preview's sandbox gives them, having mirrored that root.
    The snapshot taken before each validation lists the same directories the validation loads, the folder's listing
    being its whole tree's, so every file a fix can target was snapshotted under the name the load gives it.
    ``tree_listing`` is the listing the caller listed the folder's tree through, which the first round reads; None
    lists it in that round.
    """
    beside_dirs = dirs_beside_method(method_dir=method_dir, library_dirs=library_dirs)
    loaded_dirs = [method_dir, *beside_dirs]
    write_scope_dirs: Sequence[Path]
    if writable_library_dirs is None:
        try:
            with translate_to_validate_bundle_error():
                tree_root = method_tree_root(handed_over=method_dir)
        except ValidateBundleError as exc:
            return unfixable_method_result(error=exc)
        write_scope_dirs = [tree_root, *beside_dirs]
    else:
        write_scope_dirs = writable_library_dirs

    async def validate_the_method(*, round_listing: MethodTreeListing) -> ValidateBundleResult:
        return await validate_bundle(
            method_dir=method_dir,
            library_dirs=library_dirs,
            library_dirs_are_callers=True,
            allow_signatures=allow_signatures,
            tree_listing=round_listing,
        )

    return await _fix_to_fixed_point(
        validate=validate_the_method,
        entry_source_path=None,
        effective_dirs=loaded_dirs,
        writable_dirs=[Path(writable_dir).resolve() for writable_dir in write_scope_dirs],
        max_iterations=max_iterations,
        select_codes=select_codes,
        ignore_codes=ignore_codes,
        tree_listing=tree_listing,
    )


class _RoundValidation(Protocol):
    """What the fix loop validates in a round: the bundle file or the method's folder, its trees taken from the round's listing."""

    def __call__(self, *, round_listing: MethodTreeListing) -> Awaitable[ValidateBundleResult]: ...


async def _fix_to_fixed_point(
    *,
    validate: _RoundValidation,
    entry_source_path: Path | None,
    effective_dirs: Sequence[Path],
    writable_dirs: list[Path],
    max_iterations: int | None,
    select_codes: Sequence[str] | None,
    ignore_codes: Sequence[str] | None,
    tree_listing: MethodTreeListing | None,
) -> FixBundleResult:
    """The fix loop over what ``validate`` judges: a bundle file and its entry, or a method's folder with none.

    Each round's snapshot and validation read one listing of the trees: the caller's ``tree_listing`` in the first round,
    and a new one in each round after a write, since the files it listed changed.
    """
    if max_iterations is None:
        max_iterations = get_config().interpreter.builder.fix_loop_max_attempts
    entry_path = entry_source_path.resolve() if entry_source_path is not None else None
    is_single_file = not effective_dirs

    seen_fingerprints: set[str] = set()
    fixes_applied: list[SuggestedFix] = []
    files_written: list[str] = []
    written_paths: set[Path] = set()
    apply_rounds = 0
    last_error_items: list[ValidationErrorItem] = []
    last_error_codes: list[ValidationItemCode] = []

    round_listing = tree_listing if tree_listing is not None else MethodTreeListing()
    for _ in range(max_iterations):
        # The snapshot lists the method's trees: one that cannot be listed is the invalid verdict, with nothing to fix.
        try:
            with translate_to_validate_bundle_error():
                snapshots_by_source = _snapshot_loaded_sources(
                    entry_source_path=entry_source_path, effective_dirs=effective_dirs, tree_listing=round_listing
                )
        except ValidateBundleError as exc:
            return FixBundleResult(
                is_valid=False,
                iterations=apply_rounds,
                fixes_applied=fixes_applied,
                files_written=files_written,
                remaining_errors=_validation_error_items(exc),
                remaining_error_codes=exc.item_codes(),
            )
        try:
            validation_result = await validate(round_listing=round_listing)
            pending_signatures = _pending_signatures_from_validation_result(validation_result)
            return FixBundleResult(
                is_valid=True,
                iterations=apply_rounds,
                fixes_applied=fixes_applied,
                files_written=files_written,
                remaining_errors=[],
                pending_signatures=pending_signatures,
                is_runnable=not pending_signatures,
            )
        except ValidateBundleError as exc:
            last_error_items = _validation_error_items(exc)
            last_error_codes = exc.item_codes()

        safe_fixes = _safe_fixes(last_error_items, is_single_file=is_single_file, select_codes=select_codes, ignore_codes=ignore_codes)
        if not safe_fixes:
            return FixBundleResult(
                is_valid=False,
                iterations=apply_rounds,
                fixes_applied=fixes_applied,
                files_written=files_written,
                remaining_errors=last_error_items,
                remaining_error_codes=last_error_codes,
            )

        bound_fixes = _bind_fixes_to_snapshots(
            safe_fixes,
            entry_source_path=entry_source_path,
            snapshots_by_source=snapshots_by_source,
        )
        in_scope_fixes, out_of_scope_paths = _partition_by_write_scope(bound_fixes, entry_path=entry_path, writable_dirs=writable_dirs)
        if not in_scope_fixes:
            out_of_scope_names = ", ".join(sorted({str(out_path) for out_path in out_of_scope_paths}))
            bail_reason = (
                f"fixes target files outside write scope: {out_of_scope_names} — pass their directory with -L/--library-dir to allow writing"
            )
            return FixBundleResult(
                is_valid=False,
                iterations=apply_rounds,
                fixes_applied=fixes_applied,
                files_written=files_written,
                remaining_errors=last_error_items,
                remaining_error_codes=last_error_codes,
                bail_reason=bail_reason,
            )

        if not is_single_file:
            codes_by_file = _pipe_codes_by_file(loaded_paths=snapshots_by_source)
            in_scope_fixes, colliding_names = _split_cross_file_collisions(in_scope_fixes, codes_by_file=codes_by_file)
            if not in_scope_fixes:
                colliding = ", ".join(f"'{name}'" for name in sorted(set(colliding_names)))
                bail_reason = (
                    f"cross-file collision: every remaining fix would write a pipe code ({colliding}) "
                    "already declared in a same-domain sibling bundle (or a sibling whose domain could not be read)"
                )
                return FixBundleResult(
                    is_valid=False,
                    iterations=apply_rounds,
                    fixes_applied=fixes_applied,
                    files_written=files_written,
                    remaining_errors=last_error_items,
                    remaining_error_codes=last_error_codes,
                    bail_reason=bail_reason,
                )

        new_fixes = [fix for fix in in_scope_fixes if _fix_fingerprint(fix.fix) not in seen_fingerprints]
        if not new_fixes:
            # Author-facing: name the fixes that kept being re-proposed (their descriptions), not the
            # internal fingerprints — a re-proposal that changed nothing means the fix's target could
            # not be applied as written. The remaining errors (with their 💡 lines) print right below.
            repeated_descriptions = ", ".join(sorted({fix.fix.description for fix in in_scope_fixes}))
            bail_reason = (
                f"no progress: the same fix was re-proposed without changing the bundle ({repeated_descriptions}); "
                "its target could not be applied as written — fix the remaining errors manually"
            )
            return FixBundleResult(
                is_valid=False,
                iterations=apply_rounds,
                fixes_applied=fixes_applied,
                files_written=files_written,
                remaining_errors=last_error_items,
                remaining_error_codes=last_error_codes,
                bail_reason=bail_reason,
            )

        fixes_by_target: dict[Path, tuple[FileSnapshot, list[SuggestedFix]]] = {}
        for bound_fix in new_fixes:
            target_group = fixes_by_target.setdefault(bound_fix.target_path, (bound_fix.snapshot, []))
            target_group[1].append(bound_fix.fix)

        pending_updates: list[PendingFileUpdate] = []
        round_fixes_applied: list[SuggestedFix] = []
        round_written_paths: list[Path] = []
        for target_path, (snapshot, target_fixes) in fixes_by_target.items():
            toml_doc = tomlkit.loads(snapshot.content.decode("utf-8"))
            any_op_applied = False
            for target_fix in target_fixes:
                applications = apply_fix_ops(toml_doc=toml_doc, ops=target_fix.ops)
                if any(application.outcome.did_apply for application in applications):
                    round_fixes_applied.append(target_fix)
                    any_op_applied = True
            if any_op_applied:
                pending_updates.append(PendingFileUpdate(snapshot=snapshot, new_content=serialize_and_format(toml_doc)))
                round_written_paths.append(target_path)

        try:
            commit_file_updates(pending_updates)
        except OSError as exc:
            # The round is rolled back; what failed is a write, never a read of the method.
            failed_path = _write_failure_path(error=exc, targets=[update.snapshot.path for update in pending_updates])
            reason = exc.strerror.lower() if exc.strerror else "cannot be written"
            msg = f"The fix could not write '{failed_path}': {reason}"
            raise FixWriteFailedError(msg, path=failed_path, reason=reason) from exc
        seen_fingerprints.update(_fix_fingerprint(fix.fix) for fix in new_fixes)
        fixes_applied.extend(round_fixes_applied)
        for target_path in round_written_paths:
            if target_path not in written_paths:
                written_paths.add(target_path)
                files_written.append(str(target_path))
        apply_rounds += 1
        # The round wrote files its listing hashed, so the next validation lists the trees anew.
        round_listing = MethodTreeListing()

    # max_iterations apply rounds done — the final verdict comes from one last validation.
    try:
        validation_result = await validate(round_listing=round_listing)
        pending_signatures = _pending_signatures_from_validation_result(validation_result)
        return FixBundleResult(
            is_valid=True,
            iterations=apply_rounds,
            fixes_applied=fixes_applied,
            files_written=files_written,
            remaining_errors=[],
            pending_signatures=pending_signatures,
            is_runnable=not pending_signatures,
        )
    except ValidateBundleError as exc:
        return FixBundleResult(
            is_valid=False,
            iterations=apply_rounds,
            fixes_applied=fixes_applied,
            files_written=files_written,
            remaining_errors=_validation_error_items(exc),
            remaining_error_codes=exc.item_codes(),
            bail_reason=f"max_iterations ({max_iterations}) reached without convergence",
        )
