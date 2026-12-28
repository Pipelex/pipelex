"""Resolve a method reference to the commit it names on its remote repository, with `git ls-remote` and no clone.

A tag can move, so a store of fetched packages is keyed by the commit a reference resolves to, never by the tag. Both
stores this repository keeps ask here: the API server's clone cache for `method_ref`, and the runtime's own store of the
packages fetched on a miss (`pipelex.methods.fetched_references`). The git command runs isolated from the git
configuration and credentials of the user it runs as, as every command of a method fetch does (`pipelex.methods.fetch_git`).
"""

import subprocess  # ruff: ignore[suspicious-subprocess-import]
from typing import NamedTuple

from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.methods.exceptions import MethodFetchError
from pipelex.methods.fetch_git import isolated_git_environment
from pipelex.methods.method_ref import MethodRef

LS_REMOTE_TIMEOUT_SECONDS = 60


class _RemoteRef(NamedTuple):
    """One ref of the remote repository, as `git ls-remote` lists it."""

    commit_sha: str
    name: str


def _run_ls_remote(*, clone_url: str, ref_patterns: list[str], ref_str: str, timeout_seconds: float) -> list[_RemoteRef]:
    """Run `git ls-remote` for the given ref patterns.

    Raises:
        MethodFetchError: If git is unavailable, the remote cannot be reached, or the call times out.
    """
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            ["git", "ls-remote", clone_url, *ref_patterns],  # ruff: ignore[start-process-with-partial-path]
            env=isolated_git_environment(clone_url=clone_url),
            capture_output=True,
            text=True,
            check=True,
            timeout=timeout_seconds,
        )
    except FileNotFoundError as exc:
        msg = "git is not installed or not found on PATH"
        raise MethodFetchError(msg).with_error_code(PipelexErrorCode.CONFIG_DEPENDENCY_MISSING) from exc
    except subprocess.CalledProcessError as exc:
        # One exit status covers a repository that does not exist and a host that does not answer, so the code is the
        # transient one until the fetch tells them apart (L-261015-09d338).
        reason = f"could not reach the repository ({exc.stderr.strip()})"
        msg = f"Failed to fetch method '{ref_str}': {reason}"
        raise (
            MethodFetchError(msg)
            .with_error_code(CoreCode.METHOD_FETCH_FAILED)
            .for_method_ref(method_ref=ref_str)
            .for_whole_repository(reason=reason, at_every_tag=True)
        ) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"Timed out resolving method '{ref_str}' against the remote repository"
        raise (
            MethodFetchError(msg)
            .with_error_code(CoreCode.METHOD_FETCH_FAILED)
            .for_method_ref(method_ref=ref_str)
            .for_whole_repository(reason=f"the repository did not answer within {timeout_seconds:g} seconds", at_every_tag=True)
        ) from exc

    remote_refs: list[_RemoteRef] = []
    for line in result.stdout.strip().splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            remote_refs.append(_RemoteRef(commit_sha=parts[0], name=parts[1]))
    return remote_refs


def find_remote_commit_sha(*, ref: MethodRef, clone_url: str | None = None, timeout_seconds: float = LS_REMOTE_TIMEOUT_SECONDS) -> str | None:
    """The commit a reference points at right now on its repository, or None when the repository answers that it has none.

    For a `@<tag>` reference, only `refs/tags/<tag>` is consulted: a branch of the same name does not count, the tags-only
    rule `pipelex.methods.fetching.ensure_cloned_at_tag` enforces after a clone. An annotated tag gives the commit it
    points at, which is what `rev-parse HEAD` reports inside a clone at that tag. A bare reference gives the commit of the
    default branch.

    Args:
        ref: The parsed method reference.
        clone_url: Override for the derived clone URL (tests, non-default remotes).
        timeout_seconds: How long to wait for the repository's answer.

    Raises:
        MethodFetchError: If git is unavailable or the remote cannot be reached, so nothing is known of the reference.
    """
    # The names git may list the commit under, the first one listed being the answer: an annotated tag is listed twice,
    # its peeled name (`^{}`) giving the commit and its own name giving the tag object.
    names = [f"refs/tags/{ref.tag}^{{}}", f"refs/tags/{ref.tag}"] if ref.tag else ["HEAD"]
    remote_refs = _run_ls_remote(clone_url=clone_url or ref.clone_url, ref_patterns=names, ref_str=ref.ref_str, timeout_seconds=timeout_seconds)
    commits_by_name = {remote_ref.name: remote_ref.commit_sha for remote_ref in remote_refs}
    return next((commits_by_name[name] for name in names if name in commits_by_name), None)


def no_such_commit_error(*, ref: MethodRef) -> MethodFetchError:
    """The refusal of a reference its repository holds no commit for: a name that is no tag, or an empty repository."""
    if ref.tag:
        msg = (
            f"'{ref.tag}' in method reference '{ref.ref_str}' does not name a git tag on the repository — "
            f"`@<tag>` pins a git tag (recommended form vX.Y.Z); branch names are not accepted."
        )
    else:
        msg = f"The repository behind method reference '{ref.ref_str}' has no HEAD (empty repository?)"
    return MethodFetchError(msg).with_error_code(CoreCode.METHOD_NOT_FOUND).for_method_ref(method_ref=ref.ref_str)


def resolve_remote_commit_sha(*, ref: MethodRef, clone_url: str | None = None) -> str:
    """Resolve a method reference to the commit it currently points at, without cloning (:func:`find_remote_commit_sha`).

    Args:
        ref: The parsed method reference.
        clone_url: Override for the derived clone URL (tests, non-default remotes).

    Returns:
        The full commit SHA the reference resolves to right now.

    Raises:
        MethodFetchError: If the remote cannot be reached, or `@<tag>` does not name a tag.
    """
    commit_sha = find_remote_commit_sha(ref=ref, clone_url=clone_url)
    if commit_sha is None:
        raise no_such_commit_error(ref=ref)
    return commit_sha
