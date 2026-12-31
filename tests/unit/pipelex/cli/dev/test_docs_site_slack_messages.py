"""The documentation workflows post to Slack when the site is not published, from a shell step no pull request runs.

The test takes the step out of each workflow file and runs it with a `curl` that keeps what it is given.
"""

from __future__ import annotations

import json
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

FAKE_CURL = '#!/usr/bin/env bash\ncat > "$POSTED"\n'


def _run_notify_step(*, workflow: str, result: str, webhook: str, tmp_path: Path) -> tuple[int, str | None]:
    """Run the step that posts, and give its exit code and the text posted."""
    document: dict[str, Any] = yaml.safe_load((_REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
    (step,) = document["jobs"]["notify"]["steps"]
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(FAKE_CURL, encoding="utf-8")
    fake_curl.chmod(0o755)
    posted = tmp_path / "posted.json"
    values = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "POSTED": str(posted),
        "WEBHOOK": webhook,
        "RESULT": result,
        "RUN_URL": "https://run.example",
        "GUIDE_URL": "https://guide.example",
        "GITHUB_REPOSITORY": "Pipelex/pipelex",
        "GITHUB_REF_NAME": "main",
        "GITHUB_SHA": "0123456789abcdef",
    }
    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        ["bash", "-c", step["run"]],  # ruff: ignore[start-process-with-partial-path]
        env=values,
        capture_output=True,
        check=False,
    )
    return completed.returncode, json.loads(posted.read_text(encoding="utf-8"))["text"] if posted.exists() else None


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("jq") is None, reason="The step needs bash and `jq`")
@pytest.mark.parametrize("workflow", ["deploy-docs.yml", "docs-site-check.yml"])
class TestDocsSiteSlackMessages:
    @pytest.mark.parametrize("result", ["failure", "cancelled"])
    def test_a_failure_links_the_run_and_what_to_do(self, workflow: str, result: str, tmp_path: Path):
        exit_code, text = _run_notify_step(workflow=workflow, result=result, webhook="https://hook.example", tmp_path=tmp_path)
        assert exit_code == 0
        assert text is not None
        assert text.startswith(":red_circle:")
        assert "<https://run.example|Open the run>" in text
        assert "<https://guide.example|What to do>" in text

    def test_a_success_says_it_is_a_test(self, workflow: str, tmp_path: Path):
        exit_code, text = _run_notify_step(workflow=workflow, result="success", webhook="https://hook.example", tmp_path=tmp_path)
        assert exit_code == 0
        assert text is not None
        assert text.startswith(":large_green_circle:")
        assert "tests the Slack notification" in text

    def test_a_missing_webhook_fails_the_job(self, workflow: str, tmp_path: Path):
        assert _run_notify_step(workflow=workflow, result="failure", webhook="", tmp_path=tmp_path) == (1, None)
