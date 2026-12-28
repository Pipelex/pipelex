"""Unit tests: a hosted run on a broken configuration is refused in each CLI's own form, never as a traceback.

A run naming where it executes reads no configuration to find out, so the first read is the listing of the method it
sends, whose limits the configuration sets. The files are real ones, in a home and a project of the test's own.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from pipelex.cli._cli import app as pipelex_app
from pipelex.cli.agent_cli._agent_cli import app as agent_app
from pipelex.system.configuration.config_loader import CONFIG_DIR_NAME, CONFIG_NAME
from pipelex.system.environment import PIPELEXPATH_ENV_KEY

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

pytestmark = pytest.mark.usefixtures("every_folder_trusted")

BUNDLE = """domain = "probe"
main_pipe = "summarize"

[pipe.summarize]
type = "PipeLLM"
description = "Summarize"
inputs = { text = "Text" }
output = "Text"
prompt = "Summarize $text"
"""
MANIFEST = """[package]
name = "probe"
address = "github.com/acme/probe"
version = "1.0.0"
description = "A probe"
main_pipe = "summarize"

[exports.probe]
pipes = ["summarize"]
"""
INVALID_CONFIG = '[interpreter.method_tree_limits]\nmax_files = "many"\n'
UNPARSABLE_CONFIG = "[interpreter.method_tree_limits\n"
SETTING = "interpreter.method_tree_limits.max_files"


@pytest.mark.usefixtures("hosted_env", "no_pipelex_home")
@pytest.mark.parametrize("command", ["bundle_folder", "bundle_file", "pipe", "method"])
@pytest.mark.parametrize(
    ("config_text", "code", "named"),
    [
        pytest.param(INVALID_CONFIG, "pipelex.config.invalid", SETTING, id="invalid"),
        pytest.param(UNPARSABLE_CONFIG, "pipelex.config.syntax", "(at line 1, column ", id="unparsable"),
    ],
)
class TestRunHostedBrokenConfig:
    @pytest.fixture
    def method_dir(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config_text: str) -> Path:
        """A method's folder in a project whose `.pipelex/pipelex.toml` is broken, nothing being booted."""
        home_dir = tmp_path / "home"
        project_dir = tmp_path / "project"
        method_dir = project_dir / "method"
        for one_dir in (home_dir, project_dir / ".git", project_dir / CONFIG_DIR_NAME, method_dir):
            one_dir.mkdir(parents=True)
        (project_dir / CONFIG_DIR_NAME / CONFIG_NAME).write_text(config_text, encoding="utf-8")
        (method_dir / "bundle.mthds").write_text(BUNDLE, encoding="utf-8")
        (method_dir / "METHODS.toml").write_text(MANIFEST, encoding="utf-8")
        mocker.patch.object(Path, "home", return_value=home_dir)
        mocker.patch.object(Path, "cwd", return_value=project_dir)
        mocker.patch("pipelex.hosted.execution.get_optional_config", return_value=None)
        mocker.patch("pipelex.cli._cli.check_readiness")
        monkeypatch.delenv(PIPELEXPATH_ENV_KEY, raising=False)
        return method_dir

    def _run_args(self, *, command: str, method_dir: Path) -> list[str]:
        match command:
            case "bundle_folder":
                return ["run", "bundle", str(method_dir)]
            case "bundle_file":
                return ["run", "bundle", str(method_dir / "bundle.mthds")]
            case "pipe":
                return ["run", "pipe", "summarize", "-L", str(method_dir)]
            case _:
                return ["run", "method", str(method_dir)]

    def test_the_human_cli_prints_its_failure_line(self, mocker: MockerFixture, method_dir: Path, command: str, code: str, named: str) -> None:
        run_hosted = mocker.patch("pipelex.cli.commands.run._run_hosted.run_hosted", new=mocker.AsyncMock())

        result = CliRunner().invoke(pipelex_app, ["--no-logo", *self._run_args(command=command, method_dir=method_dir), "--hosted"])

        assert isinstance(result.exception, SystemExit), f"{code} escaped as {result.exception!r}"
        assert result.exit_code == 1
        assert result.stderr.startswith("Failed to run: Could not setup config because of: ")
        assert named in result.stderr
        run_hosted.assert_not_awaited()

    def test_the_agent_cli_answers_the_configuration_s_problem(
        self, mocker: MockerFixture, method_dir: Path, command: str, code: str, named: str
    ) -> None:
        run_hosted = mocker.patch("pipelex.cli.agent_cli.commands.run._run_hosted.run_hosted", new=mocker.AsyncMock())

        result = CliRunner().invoke(
            agent_app, [*self._run_args(command=command, method_dir=method_dir), "--runner", "hosted", "--error-format", "json"]
        )

        assert isinstance(result.exception, SystemExit), f"{code} escaped as {result.exception!r}"
        assert result.exit_code == 1
        assert result.stdout == ""
        problem = json.loads(result.stderr)
        assert problem["code"] == code
        assert problem["domain"] == "operator"
        assert problem["diagnostics"]["error_class"] == "PipelexConfigError"
        assert named in problem["message"]
        run_hosted.assert_not_awaited()
