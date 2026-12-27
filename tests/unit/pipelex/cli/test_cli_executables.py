"""What the installed `pipelex`, `pipelex-agent` and `pipelex-dev` commands print, exit with and record.

Each is run as the person runs it, in a process of its own. What a command does with an error, and which command an
invocation counts as, both depend on Typer's own classes, and a test runner replaces part of what is at stake.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] -- runs the real commands on purpose
import sys
from pathlib import Path
from typing import Any

import pytest

from pipelex.kit.paths import get_kit_configs_dir
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsEnvVar
from pipelex.system.usage_stats.usage_stats_core import UsageStatsState
from tests.helpers.usage_stats_process import make_project_dir, stats_on_environment


def _run(*args: str, home: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run an installed command with statistics on, each event printed on stderr in place of being sent."""
    environment = stats_on_environment() | {
        UsageStatsEnvVar.DEBUG: "1",
        "HOME": str(home),
        "USERPROFILE": str(home),
        "COLUMNS": "200",
        "PIPELEX_NO_DECK_NOTICE": "1",
    }
    program = shutil.which(args[0], path=str(Path(sys.executable).parent)) or shutil.which(args[0], path=os.environ.get("PATH"))
    assert program is not None, f"`{args[0]}` is not installed next to the interpreter or on PATH"
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] -- fixed, trusted argv
        [program, *args[1:]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        env=environment,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
    )


def _events(*, stderr: str) -> list[dict[str, Any]]:
    return [json.loads(line)["usage_stats_debug"] for line in stderr.splitlines() if line.startswith('{"usage_stats_debug"')]


class TestCliExecutables:
    def test_a_cli_error_of_pipelex_is_its_message_and_exits_one(self, tmp_path: Path) -> None:
        """A backend file that is not TOML: the person reads what is wrong, and the statistics name the error.

        vertexai is the backend the shipped configuration disables, so only `--all` reads its file.
        """
        config_dir = tmp_path / ".pipelex"
        shutil.copytree(str(get_kit_configs_dir()), config_dir)
        (config_dir / "inference" / "backends" / "vertexai.toml").write_text("broken = [", encoding="utf-8")

        result = _run("pipelex", "--no-logo", "show", "backends", "--all", home=tmp_path, cwd=make_project_dir(parent=tmp_path))

        assert result.returncode == 1, result.stderr
        assert "Error accessing backend or routing configuration" in result.stderr
        assert "Traceback" not in result.stderr
        events = _events(stderr=result.stderr)
        assert len(events) == 1
        assert events[0]["properties"]["command"] == "show backends"
        assert events[0]["properties"]["outcome"] == "failed"
        assert events[0]["properties"]["error_code"] == "pipelex.config.syntax"

    def test_a_cli_error_of_pipelex_dev_is_its_message_and_exits_one(self, tmp_path: Path) -> None:
        result = _run("pipelex-dev", "kit", "rules", "--targets", "bogus", home=tmp_path, cwd=make_project_dir(parent=tmp_path))

        assert result.returncode == 1, result.stderr
        assert "'bogus' is not a valid AgentTarget" in result.stderr
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize(
        "args",
        [
            ("pipelex", "--version"),
            ("pipelex-agent", "--version"),
            ("pipelex", "usage-stats", "status"),
            ("pipelex", "usage-stats", "disable"),
        ],
    )
    def test_an_invocation_that_is_not_counted_records_nothing(self, args: tuple[str, ...], tmp_path: Path) -> None:
        result = _run(*args, home=tmp_path, cwd=make_project_dir(parent=tmp_path))

        assert result.returncode == 0, result.stderr
        assert _events(stderr=result.stderr) == []
        assert not UsageStatsState(home=tmp_path).id_file.exists()

    @pytest.mark.parametrize("program", ["pipelex", "pipelex-agent"])
    def test_a_counted_invocation_records_its_command(self, program: str, tmp_path: Path) -> None:
        """The same reading finds an event when there is one to find."""
        result = _run(program, "doctor", home=tmp_path, cwd=make_project_dir(parent=tmp_path))

        assert [event["properties"]["command"] for event in _events(stderr=result.stderr)] == ["doctor"], result.stderr
