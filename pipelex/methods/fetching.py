"""Fetch a method package by reference: clone, resolve the commit, locate, bound, refuse.

Only the package's own files are ever written out. The clone is depth-1 with a bounded timeout and brings the commit
without its files (`pipelex.methods.repository_clone`; `clone_default_branch` for a bare address, `clone_at_version` for
`@<tag>`). The manifests are brought in and read first, to locate the package. Its files are counted in the commit before any is
downloaded, and their sizes are read before any is written out, so a package over the fetched-package ceilings costs
neither its download nor its checkout, whatever the rest of the repository holds. They are written as the commit stores
them, whatever a `.gitattributes` says, so what is counted is what is written. The work policy is asked at each of
these steps (`WorkPlace.METHOD_REPOSITORY_CLONE` while git downloads, `WorkPlace.METHOD_PACKAGE_FETCH` for the package).

Every git command here runs isolated from the git configuration and credentials of the user it runs as
(`pipelex.methods.fetch_git`), reaching a private repository only with a token the operator names for its GitHub
owner. The commit SHA of what was cloned is always resolved and recorded — tags can move, so the SHA is the honest
cache key and what keeps runs explainable.
"""

import subprocess  # ruff: ignore[suspicious-subprocess-import]
from collections.abc import Callable, Iterable
from pathlib import Path, PurePath

from mthds.package.discovery import MANIFEST_FILENAME
from mthds.package.exceptions import VCSFetchError
from mthds.package.manifest.schema import MethodsManifest
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict, Field

from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.methods.exceptions import MethodFetchError, MethodPackageSymlinkError, MethodPackageTooLargeError
from pipelex.methods.fetch_git import isolated_git_environment
from pipelex.methods.fetch_limits import MAX_FETCHED_PACKAGE_FILES, MAX_FETCHED_PACKAGE_TOTAL_BYTES, MAX_MANIFEST_FILE_BYTES
from pipelex.methods.method_ref import MethodRef
from pipelex.methods.package_locator import (
    SKIPPED_AS_IRREGULAR,
    SKIPPED_AS_SYMLINK,
    ManifestRead,
    PackageCandidate,
    PackageScan,
    ensure_manifest_count_within_ceiling,
    locate_package,
    read_manifest_bytes,
    scan_manifests,
    skipped_as_too_large,
)
from pipelex.methods.package_reason import MethodPackageReason
from pipelex.methods.repository_clone import CommitEntry, RepositoryClone
from pipelex.methods.structures_check import ensure_no_structured_content_python
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work

GIT_REV_PARSE_TIMEOUT_SECONDS = 30
GIT_CLONE_TIMEOUT_SECONDS = 120

_SKIPPED_DIR_NAMES = {".git"}

# Git's own bytes around the files of a package, in the pack and the index it stores them in: a fixed part, and one per file.
_PACK_FRAMING_BYTES = 64 * 1024
_PACK_FRAMING_BYTES_PER_FILE = 128


class MethodProvenance(BaseModel):
    """What a fetched-method run must record: address, tag, the resolved commit SHA, and the name the package declares."""

    model_config = ConfigDict(frozen=True)

    address: str
    tag: str | None = None
    commit_sha: str
    tree_digest: str | None = Field(
        default=None,
        description=(
            "The digest of the package's method tree, `sha256:` and 64 lowercase hex characters, as read from the commit's "
            "git objects, set by a runner that reads the package as a tree, and null otherwise."
        ),
    )
    # Defaulted, so a record written before the field existed, such as an installed copy's `.provenance.json`, still loads.
    display_name: str | None = Field(
        default=None,
        description=(
            "The package's human-readable name, the `display_name` its `METHODS.toml` manifest declares at the fetched commit, "
            "for a host to name the run's method by, and null when the manifest declares none."
        ),
    )


class FetchedMethodPackage(BaseModel):
    """The result of fetching a method package by reference."""

    model_config = ConfigDict(frozen=True)

    ref: MethodRef
    full_address: str
    commit_sha: str
    clone_dir: Path
    package_dir: Path
    manifest: MethodsManifest

    @property
    def provenance(self) -> MethodProvenance:
        return MethodProvenance(
            address=self.full_address,
            tag=self.ref.tag,
            commit_sha=self.commit_sha,
            display_name=self.manifest.display_name,
        )


CLONE_DIRECTORY_PLACEHOLDER = "<clone directory>"


def _without_host_directory(*, text: str, directory: Path) -> str:
    """Remove from git's output every mention of `directory`, a clone directory on this host.

    Git's own explanation (`remote: Repository not found.`, `fatal: … not found`) is what the caller can use; the
    directory it names is a temporary directory of the host, gone once the fetch ends. Git's progress fragment
    `Cloning into '<directory>'...` is cut, and any other mention of the directory is replaced by a placeholder, so a
    line whose reason names it (`fatal: could not create work tree dir '<directory>': Permission denied`) keeps the
    reason. Both spellings of the directory are matched, the longer first since macOS reaches its temporary
    directory through a symlink and the resolved spelling contains the other.
    """
    spellings = sorted({str(directory), str(directory.resolve())}, key=len, reverse=True)
    for spelling in spellings:
        text = text.replace(f"Cloning into '{spelling}'...", "")
    for spelling in spellings:
        text = text.replace(spelling, CLONE_DIRECTORY_PLACEHOLDER)
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


# One commit, no file written out, and the files' contents left to be asked for by name.
_CLONE_ARGS = ["clone", "--depth", "1", "--no-checkout", "--filter=blob:none"]


def clone_default_branch(*, repository: RepositoryClone) -> None:
    """Clone a repository's default branch with depth 1, without its files.

    Raises:
        VCSFetchError: The clone failed.
        WorkRefusedError: The work policy refuses what the clone brings.
    """
    repository.run_transfer(
        args=[*_CLONE_ARGS, repository.clone_url, str(repository.clone_dir)],
        task=f"clone '{repository.clone_url}'",
    )


def clone_at_version(*, repository: RepositoryClone, version_tag: str) -> None:
    """Clone a repository at `version_tag` with depth 1, without its files.

    Raises:
        VCSFetchError: The clone failed.
        WorkRefusedError: The work policy refuses what the clone brings.
    """
    repository.run_transfer(
        args=[*_CLONE_ARGS, "--branch", version_tag, repository.clone_url, str(repository.clone_dir)],
        task=f"clone '{repository.clone_url}' at tag '{version_tag}'",
    )


def resolve_head_commit_sha(*, clone_dir: Path) -> str:
    """Resolve the commit SHA a clone's HEAD points at.

    Args:
        clone_dir: The clone's root directory.

    Returns:
        The full commit SHA.

    Raises:
        MethodFetchError: If git is unavailable or the resolution fails.
    """
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            ["git", "-C", str(clone_dir), "rev-parse", "HEAD"],  # ruff: ignore[start-process-with-partial-path]
            env=isolated_git_environment(clone_url=None),
            capture_output=True,
            text=True,
            check=True,
            timeout=GIT_REV_PARSE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        msg = "git is not installed or not found on PATH"
        raise MethodFetchError(msg).with_error_code(PipelexErrorCode.CONFIG_DEPENDENCY_MISSING) from exc
    except subprocess.CalledProcessError as exc:
        msg = f"Failed to resolve the fetched commit: {_without_host_directory(text=exc.stderr.strip(), directory=clone_dir)}"
        raise MethodFetchError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        msg = "Timed out resolving the fetched commit"
        raise MethodFetchError(msg) from exc
    return result.stdout.strip()


def ensure_cloned_at_tag(*, clone_dir: Path, ref: MethodRef) -> None:
    """Verify that a `@<tag>` clone actually checked out a tag, not a branch.

    `git clone --branch` accepts branch names too, so `@main` would otherwise silently pin
    a moving branch. A depth-1 clone at a tag carries `refs/tags/<tag>`; a clone at a
    branch does not — so the ref's presence in the clone is the discriminator.

    Args:
        clone_dir: The clone's root directory.
        ref: The method reference whose tag was cloned.

    Raises:
        MethodFetchError: If the cloned name is not a tag (or git fails).
    """
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            ["git", "-C", str(clone_dir), "rev-parse", "--verify", "--quiet", f"refs/tags/{ref.tag}"],  # ruff: ignore[start-process-with-partial-path]
            env=isolated_git_environment(clone_url=None),
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_REV_PARSE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        msg = "git is not installed or not found on PATH"
        raise MethodFetchError(msg).with_error_code(PipelexErrorCode.CONFIG_DEPENDENCY_MISSING) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"Timed out verifying tag '{ref.tag}' of method reference '{ref.ref_str}'"
        raise MethodFetchError(msg) from exc
    if result.returncode != 0:
        msg = (
            f"'{ref.tag}' in method reference '{ref.ref_str}' does not name a git tag on the repository — "
            f"`@<tag>` pins a git tag (recommended form vX.Y.Z); branch names are not accepted."
        )
        raise MethodFetchError(msg).with_error_code(CoreCode.METHOD_NOT_FOUND)


def _package_symlink_error(*, package_address: str, tree_path: str) -> MethodPackageSymlinkError:
    msg = f"Method package '{package_address}' contains a symlink ('{tree_path}') — fetched packages must not contain symlinks."
    return MethodPackageSymlinkError(msg).with_params(path=tree_path)


def _ensure_file_count_within_ceiling(*, file_count: int, package_address: str) -> None:
    if file_count > MAX_FETCHED_PACKAGE_FILES:
        msg = f"Method package '{package_address}' exceeds the fetched-package ceiling of {MAX_FETCHED_PACKAGE_FILES} files."
        raise MethodPackageTooLargeError(msg).with_params(reason=MethodPackageReason.TOO_MANY_FILES, limit=MAX_FETCHED_PACKAGE_FILES)


def _package_too_many_bytes_error(*, package_address: str) -> MethodPackageTooLargeError:
    msg = f"Method package '{package_address}' exceeds the fetched-package ceiling of {MAX_FETCHED_PACKAGE_TOTAL_BYTES} bytes in total."
    return MethodPackageTooLargeError(msg).with_params(reason=MethodPackageReason.TREE_TOO_LARGE, limit=MAX_FETCHED_PACKAGE_TOTAL_BYTES)


def ensure_package_within_bounds(*, package_dir: Path, package_address: str) -> None:
    """Reject a selected package that exceeds the fetched-package ceilings or carries a symlink.

    Symlinks are refused outright: the structures scan and these bounds walk the tree without
    following links, while a later copy would copy the link's *target* — a scan bypass, and a way
    to exfiltrate host files into the installed store. Fetched packages have no legitimate use
    for symlinks.

    Args:
        package_dir: The selected package directory.
        package_address: The package's full address, named in the error.

    Raises:
        MethodPackageTooLargeError: If the package exceeds the file-count or total-bytes cap.
        MethodPackageSymlinkError: If the package directory, or anything inside it, is a symlink.
    """
    if package_dir.is_symlink():
        msg = f"Method package '{package_address}' is a symlink — fetched packages must not contain symlinks."
        raise MethodPackageSymlinkError(msg)
    file_count = 0
    total_bytes = 0
    for file_path in package_dir.rglob("*"):
        relative_parts = file_path.relative_to(package_dir).parts
        if any(part in _SKIPPED_DIR_NAMES for part in relative_parts):
            continue
        if file_path.is_symlink():
            raise _package_symlink_error(package_address=package_address, tree_path="/".join(relative_parts))
        if not file_path.is_file():
            continue
        file_count += 1
        total_bytes += file_path.stat().st_size
        _ensure_file_count_within_ceiling(file_count=file_count, package_address=package_address)
        if total_bytes > MAX_FETCHED_PACKAGE_TOTAL_BYTES:
            raise _package_too_many_bytes_error(package_address=package_address)


def _ensure_checkout_path(*, entry: CommitEntry) -> None:
    """Refuse a path git writes in no checkout: one that leaves the clone, or names its `.git`.

    Raises:
        VCSFetchError: The path is one of those.
    """
    for part in entry.path.split("/"):
        if PurePath(part).name != part or part == ".." or part.casefold() == ".git":
            msg = f"The repository holds a path no checkout can write: {entry.path!r}"
            raise VCSFetchError(msg)


def _max_packed_bytes(*, content_bytes: int, file_count: int) -> int:
    """The most git stores for `file_count` files of `content_bytes` together, a file packed taking at most a little more than its size."""
    return 2 * content_bytes + _PACK_FRAMING_BYTES + _PACK_FRAMING_BYTES_PER_FILE * file_count


def _bring_manifests(*, repository: RepositoryClone, object_shas: Iterable[str]) -> list[str]:
    """Download these manifests, leaving out those over the size ceiling, and return the ones the clone holds.

    They are asked for together, and the download is stopped once it weighs more than manifests within the ceiling can. One of
    them is then over it, and is found by asking for each half apart, each stopped the same way: what is downloaded grows with
    the count of manifests, never with the size of a large one.
    """
    held_shas: list[str] = []
    to_bring = [sorted(set(object_shas))]
    while to_bring:
        shas = to_bring.pop()
        is_complete = repository.bring_contents(
            object_shas=shas,
            task=f"download the manifests of '{repository.clone_url}'",
            max_received_bytes=_max_packed_bytes(content_bytes=MAX_MANIFEST_FILE_BYTES * len(shas), file_count=len(shas)),
        )
        if is_complete:
            held_shas += shas
        elif len(shas) > 1:
            middle = len(shas) // 2
            to_bring += [shas[:middle], shas[middle:]]
    return held_shas


def _scan_repository(*, repository: RepositoryClone) -> PackageScan:
    """Read the commit's `METHODS.toml` entries, writing none, and tell the packages they declare.

    A link, an entry that is no file and a manifest over the size ceiling are skipped and named, as the scan of a clone's
    directory does.

    Raises:
        VCSFetchError: git could not list or download the manifests.
        MethodPackageTooLargeError: The repository contains more manifests than the scan ceiling.
        WorkRefusedError: The work policy refuses what the clone brings.
    """
    entries: list[CommitEntry] = []
    for entry in repository.commit_entries(name=MANIFEST_FILENAME):
        _ensure_checkout_path(entry=entry)
        entries.append(entry)
        ensure_manifest_count_within_ceiling(manifest_count=len(entries))
    held_shas = _bring_manifests(repository=repository, object_shas=[entry.object_sha for entry in entries if entry.is_file])
    sizes = repository.content_sizes(object_shas=held_shas)
    contents = repository.contents(object_shas=[object_sha for object_sha, size in sizes.items() if size <= MAX_MANIFEST_FILE_BYTES])

    def read(*, entry: CommitEntry) -> ManifestRead:
        if entry.is_symlink:
            return ManifestRead(path=entry.path, skip_reason=SKIPPED_AS_SYMLINK)
        if not entry.is_file:
            return ManifestRead(path=entry.path, skip_reason=SKIPPED_AS_IRREGULAR)
        if entry.object_sha not in contents:
            return ManifestRead(path=entry.path, skip_reason=skipped_as_too_large())
        return read_manifest_bytes(path=entry.path, raw=contents[entry.object_sha])

    return scan_manifests(clone_root=repository.clone_dir, manifests=[read(entry=entry) for entry in entries])


def _check_out_package(*, repository: RepositoryClone, located: PackageCandidate, caller_identity: CallerIdentity | None) -> None:
    """Bring the located package's files into the clone, and no other file of the repository.

    Its files are counted in the commit before any is downloaded, the download is stopped once it weighs more than a
    package within the ceiling can, and the files' sizes are added up before any is written out.

    Raises:
        VCSFetchError: git could not list, download or write the package's files.
        MethodPackageTooLargeError: The package exceeds the file-count or total-bytes ceiling.
        MethodPackageSymlinkError: The package contains a symlink.
        WorkRefusedError: The work policy refuses the package's files, or what the clone brings.
    """
    package_address = located.full_address
    package_directory = located.package_dir.relative_to(repository.clone_dir).as_posix()
    is_repository_root = package_directory == "."
    file_shas: list[str] = []
    file_paths: list[str] = []
    for entry in repository.commit_entries(directory=None if is_repository_root else package_directory):
        _ensure_checkout_path(entry=entry)
        if entry.is_symlink:
            tree_path = entry.path if is_repository_root else entry.path.removeprefix(f"{package_directory}/")
            raise _package_symlink_error(package_address=package_address, tree_path=tree_path)
        if entry.is_file:
            file_shas.append(entry.object_sha)
            file_paths.append(entry.path)
            _ensure_file_count_within_ceiling(file_count=len(file_shas), package_address=package_address)
    file_count = len(file_shas)
    check_work(place=WorkPlace.METHOD_PACKAGE_FETCH, amounts={WorkMeasure.ITEMS: file_count}, caller_identity=caller_identity)

    is_complete = repository.bring_contents(
        object_shas=file_shas,
        task=f"download the files of method package '{package_address}'",
        max_received_bytes=_max_packed_bytes(content_bytes=MAX_FETCHED_PACKAGE_TOTAL_BYTES, file_count=file_count),
    )
    if not is_complete:
        raise _package_too_many_bytes_error(package_address=package_address)
    sizes = repository.content_sizes(object_shas=file_shas)
    total_bytes = sum(sizes[object_sha] for object_sha in file_shas)
    if total_bytes > MAX_FETCHED_PACKAGE_TOTAL_BYTES:
        raise _package_too_many_bytes_error(package_address=package_address)
    check_work(
        place=WorkPlace.METHOD_PACKAGE_FETCH,
        amounts={WorkMeasure.BYTES: total_bytes, WorkMeasure.ITEMS: file_count},
        caller_identity=caller_identity,
    )
    # The files counted are named one by one, so a submodule of the package, which is no file of it, leaves no directory.
    repository.write_files(paths=file_paths, task=f"write the files of method package '{package_address}'")


def _repository_failure(*, ref: MethodRef, repository: RepositoryClone, vcs_error: VCSFetchError) -> MethodFetchError:
    """The failure of a fetch before it reached the package `ref` names, so of every package of its repository at that tag.

    A repository that sent nothing in the clone's time does not answer at another tag either.
    """
    reason = _without_host_directory(text=vcs_error.message, directory=repository.clone_dir)
    msg = f"Failed to fetch method '{ref.ref_str}': {reason}"
    return MethodFetchError(msg).for_method_ref(method_ref=ref.ref_str).for_whole_repository(reason=reason, at_every_tag=repository.is_unanswered)


def fetch_method_package(
    *,
    ref: MethodRef,
    dest_dir: Path,
    clone_url: str | None = None,
    refuse_structures: bool = False,
    caller_identity: CallerIdentity | None = None,
    ensure_clone_size: Callable[[int], None] | None = None,
) -> FetchedMethodPackage:
    """Fetch the method package a reference points at.

    Clones the repository without its files (at the tag when the reference names one, at the default branch
    otherwise), resolves the fetched commit SHA, locates the package by manifest identity,
    enforces the fetched-package ceilings, writes out the package's files alone, and — when *refuse_structures* is set — refuses
    a package that declares in-process Python structure classes before anything can load it.

    Args:
        ref: The parsed method reference.
        dest_dir: The directory to clone into (must not already contain a clone).
        clone_url: Override for the derived clone URL (tests, non-default remotes).
        refuse_structures: Refuse `StructuredContent`-declaring packages (the runner's
            hard-refusal mode; the CLI scans separately and warns instead).
        caller_identity: The caller the package is fetched for, which the work policy is told. None reads the ambient one.
        ensure_clone_size: Called with the bytes git has stored in the clone so far, several times a second while it
            downloads, by a caller that bounds its clones: what it raises stops the download and is raised here.

    Returns:
        The fetched package with its provenance.

    Raises:
        MethodFetchError: If the clone fails, `@<tag>` does not name a tag, or commit resolution fails.
        MethodPackageNotFoundError: If no package matches the requested address.
        MethodPackageAmbiguityError: If more than one package matches.
        MethodPackageTooLargeError: If the selected package exceeds the ceilings.
        MethodPackageSymlinkError: If the selected package contains a symlink.
        MethodStructuresRefusedError: If *refuse_structures* is set and the package
            declares structure classes.
        WorkRefusedError: If the work policy refuses the clone or the package's files.
    """
    repository = RepositoryClone(
        clone_url=clone_url or ref.clone_url,
        clone_dir=dest_dir,
        timeout_seconds=GIT_CLONE_TIMEOUT_SECONDS,
        caller_identity=caller_identity,
        ensure_clone_size=ensure_clone_size,
    )
    try:
        if ref.tag:
            clone_at_version(repository=repository, version_tag=ref.tag)
        else:
            clone_default_branch(repository=repository)
    except VCSFetchError as exc:
        raise _repository_failure(ref=ref, repository=repository, vcs_error=exc) from exc

    try:
        if ref.tag:
            ensure_cloned_at_tag(clone_dir=dest_dir, ref=ref)
        commit_sha = resolve_head_commit_sha(clone_dir=dest_dir)
    except MethodFetchError as fetch_error:
        # The steps after the clone know the clone, not the reference the caller sent, which the sentences name.
        raise fetch_error.for_method_ref(method_ref=ref.ref_str)  # ruff: ignore[raise-without-from-inside-except]
    try:
        scan = _scan_repository(repository=repository)
    except VCSFetchError as exc:
        raise _repository_failure(ref=ref, repository=repository, vcs_error=exc) from exc
    located = locate_package(scan=scan, clone_root=dest_dir, requested_address=ref.address)
    try:
        _check_out_package(repository=repository, located=located, caller_identity=caller_identity)
    except VCSFetchError as exc:
        msg = f"Failed to fetch method '{ref.ref_str}': {_without_host_directory(text=exc.message, directory=dest_dir)}"
        raise MethodFetchError(msg).for_method_ref(method_ref=ref.ref_str) from exc
    # Checked again as written out, on the files a loader will read.
    ensure_package_within_bounds(package_dir=located.package_dir, package_address=located.full_address)
    if refuse_structures:
        ensure_no_structured_content_python(package_dir=located.package_dir, package_address=located.full_address)

    return FetchedMethodPackage(
        ref=ref,
        full_address=located.full_address,
        commit_sha=commit_sha,
        clone_dir=dest_dir,
        package_dir=located.package_dir,
        manifest=located.manifest,
    )
