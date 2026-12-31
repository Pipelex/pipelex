"""The published site as its branch holds it: its versions, its deployment stamp and its size, read with git plumbing."""

from __future__ import annotations

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, ValidationError

from pipelex.cli.dev_cli.commands.docs_site.exceptions import DocsSiteError
from pipelex.cli.dev_cli.commands.docs_site.retention import PublishedVersion

VERSIONS_FILE = "versions.json"
#: Written at the root of the site by every deployment, so that the live site tells which deployment it serves.
STAMP_FILE = "published.json"
SITE_BRANCH = "gh-pages"

COMMAND_TIMEOUT_SECONDS = 300
_SYMLINK_MODE = "120000"


class DeploymentStamp(BaseModel):
    """Which deployment a site is: what it published, from which commit, in which attempt of which workflow run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    alias: str
    commit: str
    deployment: str


class SiteSizes(BaseModel):
    """The size of the site as GitHub Pages packs it, following symlinks: a version counts again for each alias naming it."""

    model_config = ConfigDict(frozen=True)

    total: int
    by_version: dict[str, int]


def _run_command(*, args: list[str], repo_root: Path) -> str:
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            args,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        msg = f"'{args[0]}' was not found"
        raise DocsSiteError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"'{Path(args[0]).name} {args[1]}' timed out after {COMMAND_TIMEOUT_SECONDS}s"
        raise DocsSiteError(msg) from exc
    if result.returncode != 0:
        msg = f"'{Path(args[0]).name} {args[1]}' failed (exit {result.returncode}): {result.stderr.strip()}"
        raise DocsSiteError(msg)
    return result.stdout


def parse_versions(*, text: str, source: str) -> list[PublishedVersion]:
    """The versions a ``versions.json`` lists.

    Raises:
        DocsSiteError: When the text is not such a list.
    """
    try:
        document = json.loads(text)
        if not isinstance(document, list):
            msg = f"{source} does not hold a list of versions"
            raise DocsSiteError(msg)
        return [PublishedVersion.model_validate(entry) for entry in cast("list[Any]", document)]
    except (json.JSONDecodeError, ValidationError) as exc:
        msg = f"{source} cannot be read: {exc}"
        raise DocsSiteError(msg) from exc


def parse_stamp(*, text: str, source: str) -> DeploymentStamp:
    """The deployment a ``published.json`` names.

    Raises:
        DocsSiteError: When the text is no such stamp.
    """
    try:
        return DeploymentStamp.model_validate_json(text)
    except ValidationError as exc:
        msg = f"{source} cannot be read: {exc}"
        raise DocsSiteError(msg) from exc


def read_versions(*, repo_root: Path, ref: str) -> list[PublishedVersion]:
    """The versions the branch lists."""
    text = _run_command(args=["git", "show", f"{ref}:{VERSIONS_FILE}"], repo_root=repo_root)
    return parse_versions(text=text, source=f"{VERSIONS_FILE} on {ref}")


def read_stamp(*, repo_root: Path, ref: str) -> DeploymentStamp | None:
    """The deployment the branch holds, or None when none has stamped it yet."""
    if not _run_command(args=["git", "ls-tree", "--name-only", ref, STAMP_FILE], repo_root=repo_root).strip():
        return None
    text = _run_command(args=["git", "show", f"{ref}:{STAMP_FILE}"], repo_root=repo_root)
    return parse_stamp(text=text, source=f"{STAMP_FILE} on {ref}")


def read_pushed_at(*, repo_root: Path, ref: str) -> datetime:
    """When the branch's last commit was made."""
    return datetime.fromisoformat(_run_command(args=["git", "log", "-1", "--format=%cI", ref], repo_root=repo_root).strip())


def measure_site(*, repo_root: Path, ref: str) -> SiteSizes:
    """Measure the branch as GitHub Pages packs it, which copies what a symlink points to."""
    entry_sizes: dict[str, int] = {}
    symlinks: list[str] = []
    for record in _run_command(args=["git", "ls-tree", "-r", "-l", "-z", ref], repo_root=repo_root).split("\0"):
        if not record:
            continue
        details, _, path = record.partition("\t")
        mode, _, _, size = details.split()
        if mode == _SYMLINK_MODE:
            symlinks.append(path)
            continue
        top_entry = path.split("/", maxsplit=1)[0]
        entry_sizes[top_entry] = entry_sizes.get(top_entry, 0) + int(size)

    copies = dict.fromkeys(entry_sizes, 1)
    for symlink in symlinks:
        target = _run_command(args=["git", "show", f"{ref}:{symlink}"], repo_root=repo_root).strip().strip("/")
        if target in copies:
            copies[target] += 1
    sizes = {entry: size * copies[entry] for entry, size in entry_sizes.items()}
    versions = {published.version for published in read_versions(repo_root=repo_root, ref=ref)}
    return SiteSizes(total=sum(sizes.values()), by_version={version: sizes.get(version, 0) for version in versions})


def delete_versions(*, repo_root: Path, versions: list[str]) -> None:
    """Remove versions, and the aliases naming them, from the local branch in one commit, without pushing it."""
    mike = Path(sys.executable).parent / "mike"
    message = f"Remove old documentation versions: {', '.join(versions)}"
    _run_command(args=[str(mike), "delete", "--branch", SITE_BRANCH, "--message", message, *versions], repo_root=repo_root)
