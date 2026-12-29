"""The version check of a release pull request reads the branch name and the version as text, and compares them.

The workflow runs only on a pull request into `main`. The test takes its shell steps out of the workflow file and runs them in order
as a runner does: each expression is written into the script before the shell reads it, and `env` reaches the step as its environment.
"""

from __future__ import annotations

import os
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

#: Anchored on `tests/` by name rather than by a parent count, for the reason `test_hub_layering_guard.py` gives.
_REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents if parent.name == "tests").parent
_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "version-check.yml"

#: The file a value holding shell syntax creates when the shell runs it. `${IFS}` stands for the space a branch name cannot hold.
MARKER = "marker"
SHELL_SYNTAX = f'"$(touch${{IFS}}{MARKER})"'


def _run_version_check(*, source_branch: str, version: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the job's shell steps in order, up to the first that fails, and return the last one run."""
    (tmp_path / "pyproject.toml").write_text(f'[project]\nname = "pipelex"\nversion = "{version}"\n', encoding="utf-8")
    values = {
        "github.event.pull_request.html_url": "https://github.com/Pipelex/pipelex/pull/1",
        "github.event.pull_request.number": "1",
        "github.event.pull_request.base.ref": "main",
        "github.event.pull_request.head.ref": source_branch,
    }

    def expand(text: str) -> str:
        return re.sub(r"\$\{\{\s*(.+?)\s*\}\}", lambda match: values.get(match[1], ""), text)

    document: dict[str, Any] = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps = [step for step in document["jobs"]["version-check"]["steps"] if "run" in step]
    assert steps, "version-check.yml has no shell step"
    result: subprocess.CompletedProcess[str] | None = None
    for step in steps:
        output = tmp_path / "output"
        output.write_text("", encoding="utf-8")
        step_env = {name: expand(str(value)) for name, value in step.get("env", {}).items()}
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            ["bash", "-e", "-c", expand(step["run"])],  # ruff: ignore[start-process-with-partial-path]
            cwd=tmp_path,
            env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(output), **step_env},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if result.returncode != 0:
            break
        for line in output.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            values[f"steps.{step['id']}.outputs.{name}"] = value
    assert result is not None
    return result


@pytest.mark.skipif(sys.platform == "win32", reason="The steps are bash scripts for a Linux runner")
class TestVersionCheckWorkflow:
    def test_a_release_branch_named_for_its_version_passes(self, tmp_path: Path) -> None:
        result = _run_version_check(source_branch="release/v1.2.3", version="1.2.3", tmp_path=tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_release_branch_named_for_another_version_is_refused(self, tmp_path: Path) -> None:
        result = _run_version_check(source_branch="release/v1.2.3", version="1.2.4", tmp_path=tmp_path)
        assert result.returncode == 1
        assert "(1.2.4) does not match release branch version (1.2.3)" in result.stdout

    @pytest.mark.parametrize(
        ("source_branch", "version"),
        [(f"fix/a{SHELL_SYNTAX}b", "1.2.3"), ("release/v1.2.3", f"{SHELL_SYNTAX}1.2.3")],
        ids=["branch", "version"],
    )
    def test_shell_syntax_in_a_value_is_text(self, source_branch: str, version: str, tmp_path: Path) -> None:
        result = _run_version_check(source_branch=source_branch, version=version, tmp_path=tmp_path)
        assert not (tmp_path / MARKER).exists()
        assert result.returncode == 1
        assert version in result.stdout
