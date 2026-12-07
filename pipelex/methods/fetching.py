"""Fetch a method package by reference: clone, resolve the commit, locate, bound, refuse.

The clone is depth-1 with a bounded timeout (`clone_default_branch` for a bare address, `clone_at_version` for
`@<tag>`). Every git command here runs isolated from the git configuration and credentials of the user it runs as
(`pipelex.methods.fetch_git`), reaching a private repository only with a token the operator names for its GitHub
owner. The commit SHA of what was cloned is always resolved and recorded — tags can move, so the SHA is the honest
cache key and what keeps runs explainable.
"""

import subprocess  # ruff: ignore[suspicious-subprocess-import]
from pathlib import Path

from mthds.package.exceptions import VCSFetchError
from mthds.package.manifest.schema import MethodsManifest
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict, Field

from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.methods.exceptions import MethodFetchError, MethodPackageSymlinkError, MethodPackageTooLargeError
from pipelex.methods.fetch_git import isolated_git_environment
from pipelex.methods.fetch_limits import MAX_FETCHED_PACKAGE_FILES, MAX_FETCHED_PACKAGE_TOTAL_BYTES
from pipelex.methods.method_ref import MethodRef
from pipelex.methods.package_locator import locate_package_in_clone
from pipelex.methods.package_reason import MethodPackageReason
from pipelex.methods.structures_check import ensure_no_structured_content_python

GIT_REV_PARSE_TIMEOUT_SECONDS = 30
GIT_CLONE_TIMEOUT_SECONDS = 120

_SKIPPED_DIR_NAMES = {".git"}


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


def _run_clone(*, args: list[str], clone_url: str, failure: str) -> None:
    """Run `git clone --depth 1` with `args` before the URL and the destination, isolated from the user's git setup.

    Raises:
        VCSFetchError: git is not installed, the clone fails or it times out; `failure` names the clone in the message.
    """
    try:
        subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            ["git", "clone", "--depth", "1", *args],  # ruff: ignore[start-process-with-partial-path]
            env=isolated_git_environment(clone_url=clone_url),
            capture_output=True,
            text=True,
            check=True,
            timeout=GIT_CLONE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        msg = "git is not installed or not found on PATH"
        raise VCSFetchError(msg) from exc
    except subprocess.CalledProcessError as exc:
        msg = f"Failed to clone {failure}: {exc.stderr.strip()}"
        raise VCSFetchError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"Timed out cloning {failure}"
        raise VCSFetchError(msg) from exc


def clone_default_branch(*, clone_url: str, destination: Path) -> None:
    """Clone a repository's default branch with depth 1 into `destination`.

    Raises:
        VCSFetchError: The clone failed.
    """
    _run_clone(args=[clone_url, str(destination)], clone_url=clone_url, failure=f"'{clone_url}'")


def clone_at_version(*, clone_url: str, version_tag: str, destination: Path) -> None:
    """Clone a repository at `version_tag` with depth 1 into `destination`.

    Raises:
        VCSFetchError: The clone failed.
    """
    _run_clone(args=["--branch", version_tag, clone_url, str(destination)], clone_url=clone_url, failure=f"'{clone_url}' at tag '{version_tag}'")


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
            relative = "/".join(relative_parts)
            msg = f"Method package '{package_address}' contains a symlink ('{relative}') — fetched packages must not contain symlinks."
            raise MethodPackageSymlinkError(msg).with_params(path=relative)
        if not file_path.is_file():
            continue
        file_count += 1
        total_bytes += file_path.stat().st_size
        if file_count > MAX_FETCHED_PACKAGE_FILES:
            msg = f"Method package '{package_address}' exceeds the fetched-package ceiling of {MAX_FETCHED_PACKAGE_FILES} files."
            raise MethodPackageTooLargeError(msg).with_params(reason=MethodPackageReason.TOO_MANY_FILES, limit=MAX_FETCHED_PACKAGE_FILES)
        if total_bytes > MAX_FETCHED_PACKAGE_TOTAL_BYTES:
            msg = f"Method package '{package_address}' exceeds the fetched-package ceiling of {MAX_FETCHED_PACKAGE_TOTAL_BYTES} bytes in total."
            raise MethodPackageTooLargeError(msg).with_params(reason=MethodPackageReason.TREE_TOO_LARGE, limit=MAX_FETCHED_PACKAGE_TOTAL_BYTES)


def fetch_method_package(
    *,
    ref: MethodRef,
    dest_dir: Path,
    clone_url: str | None = None,
    refuse_structures: bool = False,
) -> FetchedMethodPackage:
    """Fetch the method package a reference points at.

    Clones the repository (at the tag when the reference names one, at the default branch
    otherwise), resolves the fetched commit SHA, locates the package by manifest identity,
    enforces the fetched-package ceilings, and — when *refuse_structures* is set — refuses
    a package that declares in-process Python structure classes before anything can load it.

    Args:
        ref: The parsed method reference.
        dest_dir: The directory to clone into (must not already contain a clone).
        clone_url: Override for the derived clone URL (tests, non-default remotes).
        refuse_structures: Refuse `StructuredContent`-declaring packages (the runner's
            hard-refusal mode; the CLI scans separately and warns instead).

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
    """
    effective_clone_url = clone_url or ref.clone_url
    try:
        if ref.tag:
            clone_at_version(clone_url=effective_clone_url, version_tag=ref.tag, destination=dest_dir)
        else:
            clone_default_branch(clone_url=effective_clone_url, destination=dest_dir)
    except VCSFetchError as exc:
        msg = f"Failed to fetch method '{ref.ref_str}': {_without_host_directory(text=exc.message, directory=dest_dir)}"
        raise MethodFetchError(msg).for_method_ref(method_ref=ref.ref_str) from exc

    try:
        if ref.tag:
            ensure_cloned_at_tag(clone_dir=dest_dir, ref=ref)
        commit_sha = resolve_head_commit_sha(clone_dir=dest_dir)
    except MethodFetchError as fetch_error:
        # The steps after the clone know the clone, not the reference the caller sent, which the sentences name.
        raise fetch_error.for_method_ref(method_ref=ref.ref_str)  # ruff: ignore[raise-without-from-inside-except]
    located = locate_package_in_clone(clone_root=dest_dir, requested_address=ref.address)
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
