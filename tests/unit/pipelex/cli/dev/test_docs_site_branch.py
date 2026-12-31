from __future__ import annotations

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import]
from typing import TYPE_CHECKING

import pytest
import typer

from pipelex.cli.dev_cli.commands.docs_site import docs_site_cmd
from pipelex.cli.dev_cli.commands.docs_site.docs_site_cmd import (
    docs_site_check_size_cmd,
    docs_site_check_version_cmd,
    docs_site_prune_cmd,
    docs_site_stamp_cmd,
)
from pipelex.cli.dev_cli.commands.docs_site.site_branch import DeploymentStamp, measure_site, read_stamp, read_versions

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

STAMP = DeploymentStamp(version="0.11.1", alias="latest", commit="abc", deployment="1-1")
PAGE_SIZE = 1000


def _git(*args: str, repo_root: Path) -> str:
    result = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True, check=True)  # ruff: ignore[subprocess-without-shell-equals-true, start-process-with-partial-path]
    return result.stdout


@pytest.fixture
def site_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository whose gh-pages branch holds a small site, checked out on another branch, as a deployment finds it."""
    _git("init", "--quiet", "--initial-branch=gh-pages", repo_root=tmp_path)
    _git("config", "user.name", "Test", repo_root=tmp_path)
    _git("config", "user.email", "test@example.com", repo_root=tmp_path)
    versions = ["0.11.1", "0.11.0", "0.10.0"]
    for version in versions:
        (tmp_path / version).mkdir()
        (tmp_path / version / "index.html").write_text("x" * PAGE_SIZE, encoding="utf-8")
    (tmp_path / "latest").symlink_to("0.11.1")
    entries = [{"version": version, "title": version, "aliases": ["latest"] if version == "0.11.1" else []} for version in versions]
    (tmp_path / "versions.json").write_text(json.dumps(entries), encoding="utf-8")
    _git("add", "-A", repo_root=tmp_path)
    _git("commit", "--quiet", "-m", "Site", repo_root=tmp_path)
    _git("checkout", "--quiet", "-b", "main", repo_root=tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "mkdocs.yml").write_text("site_name: Test\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


class TestDocsSiteBranch:
    def test_an_aliased_version_counts_twice(self, site_repo: Path):
        sizes = measure_site(repo_root=site_repo, ref="gh-pages")
        assert sizes.by_version == {"0.11.1": 2 * PAGE_SIZE, "0.11.0": PAGE_SIZE, "0.10.0": PAGE_SIZE}
        assert sizes.total == 4 * PAGE_SIZE + (site_repo / "versions.json").stat().st_size

    def test_pruning_removes_the_old_versions_in_one_commit(self, site_repo: Path):
        docs_site_prune_cmd()
        assert [entry.version for entry in read_versions(repo_root=site_repo, ref="gh-pages")] == ["0.11.1", "0.10.0"]
        assert _git("ls-tree", "--name-only", "gh-pages", repo_root=site_repo).split() == ["0.10.0", "0.11.1", "latest", "versions.json"]
        assert _git("rev-list", "--count", "gh-pages", repo_root=site_repo).strip() == "2"

        docs_site_prune_cmd()
        assert _git("rev-list", "--count", "gh-pages", repo_root=site_repo).strip() == "2"

    @pytest.mark.usefixtures("site_repo")
    def test_a_site_over_its_budget_is_refused(self, mocker: MockerFixture):
        docs_site_check_size_cmd()
        mocker.patch.object(docs_site_cmd, "SITE_BUDGET_BYTES", 2 * PAGE_SIZE)
        with pytest.raises(typer.Exit) as exit_info:
            docs_site_check_size_cmd()
        assert exit_info.value.exit_code == 1

    @pytest.mark.usefixtures("site_repo")
    def test_an_older_version_is_refused(self):
        docs_site_check_version_cmd(version="0.11.1", alias="latest", ref="gh-pages")
        with pytest.raises(typer.Exit) as exit_info:
            docs_site_check_version_cmd(version="0.11.0", alias="latest", ref="gh-pages")
        assert exit_info.value.exit_code == 1

    def test_the_stamp_written_is_the_one_read(self, site_repo: Path):
        assert read_stamp(repo_root=site_repo, ref="gh-pages") is None
        _git("checkout", "--quiet", "gh-pages", repo_root=site_repo)
        docs_site_stamp_cmd(site_root=site_repo, stamp=STAMP)
        _git("add", "published.json", repo_root=site_repo)
        _git("commit", "--quiet", "-m", "Stamp", repo_root=site_repo)
        assert read_stamp(repo_root=site_repo, ref="gh-pages") == STAMP
