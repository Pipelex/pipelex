from __future__ import annotations

import json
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
    from pytest_mock import MockerFixture

    from tests.unit.pipelex.cli.dev.conftest import GitRepo

STAMP = DeploymentStamp(version="0.11.1", alias="latest", commit="abc", deployment="1-1")
PAGE_SIZE = 1000


@pytest.fixture
def site_repo(git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch) -> GitRepo:
    """A repository whose gh-pages branch holds a small site, checked out on another branch, as a deployment finds it."""
    git_repo.git("checkout", "--quiet", "-b", "gh-pages")
    versions = ["0.11.1", "0.11.0", "0.10.0"]
    for version in versions:
        git_repo.write(f"{version}/index.html", content="x" * PAGE_SIZE)
    (git_repo.root / "latest").symlink_to("0.11.1")
    entries = [{"version": version, "title": version, "aliases": ["latest"] if version == "0.11.1" else []} for version in versions]
    git_repo.write("versions.json", content=json.dumps(entries))
    git_repo.add_all()
    git_repo.commit("Site")
    git_repo.git("checkout", "--quiet", "-b", "main")
    (git_repo.root / "docs").mkdir()
    git_repo.write("mkdocs.yml", content="site_name: Test\n")
    monkeypatch.chdir(git_repo.root)
    return git_repo


class TestDocsSiteBranch:
    def test_an_aliased_version_counts_twice(self, site_repo: GitRepo):
        sizes = measure_site(repo_root=site_repo.root, ref="gh-pages")
        assert sizes.by_version == {"0.11.1": 2 * PAGE_SIZE, "0.11.0": PAGE_SIZE, "0.10.0": PAGE_SIZE}
        assert sizes.total == 4 * PAGE_SIZE + (site_repo.root / "versions.json").stat().st_size

    def test_pruning_removes_the_old_versions_in_one_commit(self, site_repo: GitRepo):
        docs_site_prune_cmd()
        assert [entry.version for entry in read_versions(repo_root=site_repo.root, ref="gh-pages")] == ["0.11.1", "0.10.0"]
        assert site_repo.git("ls-tree", "--name-only", "gh-pages").split() == ["0.10.0", "0.11.1", "latest", "versions.json"]
        assert site_repo.git("rev-list", "--count", "gh-pages").strip() == "2"

        docs_site_prune_cmd()
        assert site_repo.git("rev-list", "--count", "gh-pages").strip() == "2"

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

    def test_the_stamp_written_is_the_one_read(self, site_repo: GitRepo):
        assert read_stamp(repo_root=site_repo.root, ref="gh-pages") is None
        site_repo.git("checkout", "--quiet", "gh-pages")
        docs_site_stamp_cmd(site_root=site_repo.root, stamp=STAMP)
        site_repo.add("published.json")
        site_repo.commit("Stamp")
        assert read_stamp(repo_root=site_repo.root, ref="gh-pages") == STAMP
