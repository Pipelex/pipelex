"""Local git repositories holding method packages, for the tests that fetch a package without a network."""

import subprocess  # ruff: ignore[suspicious-subprocess-import]
from pathlib import Path

_GIT_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false")


def run_git(*args: str, repo_dir: Path) -> str:
    """Run a git command in `repo_dir` under a test identity, and return what it printed."""
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        ["git", *_GIT_IDENTITY, "-C", str(repo_dir), *args],  # ruff: ignore[start-process-with-partial-path]
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return result.stdout.strip()


def commit_directory(repo_dir: Path, *, tag: str | None = None) -> str:
    """Commit every file under `repo_dir`, made a repository when it is none yet, with an annotated `tag` when given.

    Returns:
        The commit's id.
    """
    if not (repo_dir / ".git").exists():
        run_git("init", "--quiet", "--initial-branch=main", repo_dir=repo_dir)
        # A GitHub repository leaves out what a partial clone filters; a local one ignores the filter unless told not to.
        run_git("config", "uploadpack.allowFilter", "true", repo_dir=repo_dir)
    run_git("add", "--all", repo_dir=repo_dir)
    run_git("commit", "--quiet", "--allow-empty", "-m", "state of the directory", repo_dir=repo_dir)
    if tag is not None:
        run_git("tag", "-a", tag, "-m", tag, repo_dir=repo_dir)
    return run_git("rev-parse", "HEAD", repo_dir=repo_dir)
