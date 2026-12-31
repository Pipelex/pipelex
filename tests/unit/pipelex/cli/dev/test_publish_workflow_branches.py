"""The publish workflows ship from `main` and from `pre-release/v…` branches, a name with no further slash.

Each workflow checks it in a shell step, which no pull request runs. The test takes the step out of the workflow file and runs it
with a `gh` that answers from the test.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

#: Anchored on `tests/` by name rather than by a parent count, for the reason `test_hub_layering_guard.py` gives.
_REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents if parent.name == "tests").parent

PYPI_WORKFLOW = ("publish-pypi.yml", "build", "Verify the ref and the commit may be published")
DOCKER_HUB_WORKFLOW = ("publish-docker-hub.yml", "publish", "Resolve the release commit from its tag, and whether latest moves")

RELEASE_SHA = "0123456789abcdef0123456789abcdef01234567"

#: Answers the questions the two steps ask GitHub: one release commit, held by the branch `COMMIT_BRANCH` names alone.
FAKE_GH = f"""\
#!/usr/bin/env bash
case "$*" in
  *"/pulls?state=closed"*) echo '[{{"merged_at": "2026-01-01T00:00:00Z", "merge_commit_sha": "{RELEASE_SHA}", "number": 1}}]' ;;
  *"/commits/v"*) echo '{{"sha": "{RELEASE_SHA}"}}' ;;
  *"/matching-refs/heads/pre-release/v"*) if [ "$COMMIT_BRANCH" != main ]; then echo "refs/heads/$COMMIT_BRANCH"; fi ;;
  *"/matching-refs/tags/v"*) echo "refs/tags/v1.2.3" ;;
  *"/compare/{RELEASE_SHA}...${{COMMIT_BRANCH//\\//%2F}}?"*) echo identical ;;
  *"/compare/"*) echo diverged ;;
  *) echo "unexpected call: $*" >&2; exit 1 ;;
esac
"""


#: The steps read GitHub's answers with `jq`, which a runner has and a developer's machine may not. A refused branch never gets that far.
needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="The step reads GitHub's answers with `jq`, which is not on the PATH")


def _step_script(*, workflow: tuple[str, str, str]) -> str:
    file_name, job, step_name = workflow
    document: dict[str, Any] = yaml.safe_load((_REPO_ROOT / ".github" / "workflows" / file_name).read_text(encoding="utf-8"))
    scripts = [step["run"] for step in document["jobs"][job]["steps"] if step.get("name") == step_name]
    assert len(scripts) == 1, f"{file_name} has no single step named {step_name!r} in its job {job!r}"
    return str(scripts[0])


def _run_step(
    *, workflow: tuple[str, str, str], started_from: str, commit_branch: str, tmp_path: Path, version: str = "1.2.3"
) -> subprocess.CompletedProcess[str]:
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(FAKE_GH, encoding="utf-8")
    fake_gh.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "COMMIT_BRANCH": commit_branch,
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_REF": f"refs/heads/{started_from}",
        "GITHUB_REF_NAME": started_from,
        "GITHUB_REPOSITORY": "Pipelex/pipelex",
        "GITHUB_SHA": RELEASE_SHA,
        "VERSION": version,
    }
    script = _step_script(workflow=workflow)
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        ["bash", "-c", script],  # ruff: ignore[start-process-with-partial-path]
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="The steps are bash scripts for a Linux runner")
class TestPublishWorkflowBranches:
    @needs_jq
    @pytest.mark.parametrize("workflow", [PYPI_WORKFLOW, DOCKER_HUB_WORKFLOW], ids=["pypi", "docker-hub"])
    @pytest.mark.parametrize("branch", ["main", "pre-release/v1.2.3rc1", "pre-release/v1.2.3-rc.1"])
    def test_a_release_branch_publishes(self, workflow: tuple[str, str, str], branch: str, tmp_path: Path) -> None:
        result = _run_step(workflow=workflow, started_from=branch, commit_branch=branch, tmp_path=tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize("workflow", [PYPI_WORKFLOW, DOCKER_HUB_WORKFLOW], ids=["pypi", "docker-hub"])
    @pytest.mark.parametrize("branch", ["dev", "pre-release/v", "pre-release/v1.2.3/notes", "feature/pre-release/v1.2.3"])
    def test_a_run_started_from_another_branch_is_refused(self, workflow: tuple[str, str, str], branch: str, tmp_path: Path) -> None:
        result = _run_step(workflow=workflow, started_from=branch, commit_branch="main", tmp_path=tmp_path)
        assert result.returncode == 1
        assert f"Got: refs/heads/{branch}" in result.stdout

    @needs_jq
    def test_the_image_of_a_pre_release_can_be_retried_from_main(self, tmp_path: Path) -> None:
        """The image gets its own tag, and `latest` stays where it is."""
        result = _run_step(
            workflow=DOCKER_HUB_WORKFLOW, started_from="main", commit_branch="pre-release/v1.2.3rc1", tmp_path=tmp_path, version="1.2.3rc1"
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"{RELEASE_SHA} is on pre-release/v1.2.3rc1" in result.stdout
        assert (tmp_path / "output").read_text(encoding="utf-8").splitlines() == [f"sha={RELEASE_SHA}", "push_latest=false"]

    @needs_jq
    def test_the_image_of_a_stable_version_on_a_pre_release_branch_can_be_retried_from_main(self, tmp_path: Path) -> None:
        """The branch is found by its name alone, however it spells the candidate and whatever the version."""
        result = _run_step(workflow=DOCKER_HUB_WORKFLOW, started_from="main", commit_branch="pre-release/v1.2.3-rc.1", tmp_path=tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"{RELEASE_SHA} is on pre-release/v1.2.3-rc.1" in result.stdout

    @needs_jq
    def test_the_image_of_a_commit_on_no_release_branch_is_refused(self, tmp_path: Path) -> None:
        result = _run_step(workflow=DOCKER_HUB_WORKFLOW, started_from="main", commit_branch="pre-release/v1.2.3/notes", tmp_path=tmp_path)
        assert result.returncode == 1
        assert "Refusing to publish it" in result.stdout
