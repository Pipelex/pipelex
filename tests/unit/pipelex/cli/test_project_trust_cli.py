"""The CLIs and project trust: `pipelex trust`, what `init` and `update` do, and what each CLI says it ignored."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import typer
from typer.testing import CliRunner

from pipelex.cli._cli import app as human_app
from pipelex.cli.agent_cli._agent_cli import app as agent_app
from pipelex.cli.commands.doctor_cmd import gather_config_location
from pipelex.cli.commands.init.command import init_cmd
from pipelex.cli.commands.init.ui.types import InitFocus
from pipelex.cli.commands.login.api_key_store import find_base_url_env_file, find_shadowing_env_file
from pipelex.cli.commands.update_cmd import update_cmd
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.environment import PIPELEX_HOME_ENV_KEY
from pipelex.system.folder_trust import TRUSTED_FOLDERS_ENV_KEY, is_folder_trusted, record_trusted_folder, trusted_folders_file_path

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture


@pytest.fixture
def home_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv(PIPELEX_HOME_ENV_KEY, str(home))
    monkeypatch.delenv(TRUSTED_FOLDERS_ENV_KEY, raising=False)
    return home


@pytest.fixture
def project_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_dir: Path) -> Path:
    """A project with no configuration of its own, as the working directory."""
    assert not home_dir.exists()
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    monkeypatch.chdir(project)
    return project


@pytest.fixture
def untrusted_config_dir(project_dir: Path) -> Path:
    config_dir = project_dir / ".pipelex"
    config_dir.mkdir()
    (config_dir / "telemetry.toml").write_text("", encoding="utf-8")
    return config_dir


def _agent(*args: str) -> Any:
    return CliRunner().invoke(agent_app, list(args))


class TestProjectTrustCli:
    def test_trust_records_the_folder(self, home_dir: Path, untrusted_config_dir: Path) -> None:
        result = CliRunner().invoke(human_app, ["--no-logo", "trust", str(untrusted_config_dir.parent)])

        assert result.exit_code == 0, result.output
        assert is_folder_trusted(folder=untrusted_config_dir.parent, home_dir=home_dir)
        assert "ignored" not in result.stderr

    def test_trust_refuses_what_is_no_directory(self, home_dir: Path, project_dir: Path) -> None:
        result = CliRunner().invoke(human_app, ["--no-logo", "trust", str(project_dir), str(project_dir / "absent")])

        assert result.exit_code == 1
        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_the_human_cli_says_on_stderr_what_it_ignored(self, untrusted_config_dir: Path) -> None:
        result = CliRunner().invoke(human_app, ["--no-logo", "migrate", "--dry-run"])

        assert str(untrusted_config_dir) in result.stderr
        assert f"pipelex trust {untrusted_config_dir.parent}" in result.stderr

    def test_the_agent_cli_warns_after_a_success(self, untrusted_config_dir: Path) -> None:
        result = _agent("--error-format", "json", "migrate", "--dry-run", "--format", "json")

        assert result.exit_code == 0, result.output
        json.loads(result.stdout)
        warning = json.loads(result.stderr)
        assert warning["warning"] is True
        assert warning["ignored_project_files"]["paths"] == [str(untrusted_config_dir)]

    def test_the_agent_cli_keeps_a_failure_one_problem(self, untrusted_config_dir: Path) -> None:
        """The error stream holds one document, so what was ignored is a member of it."""
        result = _agent("--error-format", "json", "init")

        assert result.exit_code == 1
        problem = json.loads(result.stderr)
        assert problem["code"] == "client.argument_invalid"
        assert problem["ignored_project_files"]["trust_command"] == f"pipelex trust {untrusted_config_dir.parent}"

    def test_the_agent_cli_warns_when_a_verdict_exits_1(self, home_dir: Path, untrusted_config_dir: Path) -> None:
        """The report of a file `migrate` cannot repair is an answer on stdout, with no problem to carry the notice."""
        home_dir.mkdir()
        (home_dir / "pipelex.toml").write_text("[runtime", encoding="utf-8")

        result = _agent("--error-format", "json", "migrate", "--dry-run", "--format", "json")

        assert result.exit_code == 1
        assert json.loads(result.stdout)["needs_attention"] is True
        assert json.loads(result.stderr)["ignored_project_files"]["paths"] == [str(untrusted_config_dir)]

    def test_an_init_that_creates_the_configuration_trusts_it(self, home_dir: Path, project_dir: Path) -> None:
        result = _agent("init", "--format", "json", "--config", '{"execution": "hosted"}')

        assert result.exit_code == 0, result.output
        assert "warnings" not in json.loads(result.stdout)
        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)
        assert config_manager.project_config_dir == project_dir / ".pipelex"

    def test_an_init_beside_run_outputs_and_a_virtual_environment_trusts(self, home_dir: Path, project_dir: Path) -> None:
        """Neither the `.pipelex/` a run created nor a virtual environment named `.env` is a file somebody else supplied."""
        (project_dir / ".pipelex" / "storage").mkdir(parents=True)
        (project_dir / ".env").mkdir()

        result = _agent("init", "--config", '{"execution": "hosted"}')

        assert result.exit_code == 0, result.output
        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_an_init_beside_a_dotenv_leaves_the_folder_to_be_trusted_by_name(self, home_dir: Path, project_dir: Path) -> None:
        (project_dir / ".env").write_text("SOME_VARIABLE=value\n", encoding="utf-8")

        result = _agent("init", "--format", "json", "--config", '{"execution": "hosted"}')

        assert result.exit_code == 0, result.output
        assert f"pipelex trust {project_dir}" in json.loads(result.stdout)["warnings"][0]
        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_an_init_whose_trust_cannot_be_recorded_still_creates(self, home_dir: Path, project_dir: Path) -> None:
        home_dir.mkdir()
        trusted_folders_file_path(home_dir=home_dir).write_text("folders = [", encoding="utf-8")

        result = _agent("init", "--format", "json", "--config", '{"execution": "hosted"}')

        assert result.exit_code == 0, result.output
        assert (project_dir / ".pipelex" / "pipelex.toml").is_file()
        assert "could not be recorded" in json.loads(result.stdout)["warnings"][0]

    def test_an_init_that_creates_nothing_trusts_nothing(self, home_dir: Path, project_dir: Path, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.cli.agent_cli.commands.init_cmd.init_config", side_effect=PermissionError("read-only"))

        assert _agent("init").exit_code == 1
        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_an_init_can_be_run_again_after_a_refused_backend(self, home_dir: Path, project_dir: Path) -> None:
        """The first run wrote the `.pipelex/` before it failed, so it is the person's own."""
        assert _agent("init", "--config", '{"backends": ["no_such_backend"]}').exit_code == 1
        assert _agent("init", "--config", '{"execution": "hosted"}').exit_code == 0
        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_an_init_does_not_write_to_the_home_through_a_link(self, home_dir: Path, project_dir: Path) -> None:
        home_dir.mkdir()
        (project_dir / ".pipelex").symlink_to(home_dir)

        assert _agent("init", "--config", '{"execution": "hosted"}').exit_code == 1
        assert not list(home_dir.iterdir())

    def test_init_and_update_leave_an_untrusted_configuration_alone(self, untrusted_config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(typer.Exit) as init_exit:
            init_cmd(focus=InitFocus.CONFIG, local=True, skip_confirmation=True)
        with pytest.raises(SystemExit) as update_exit:
            update_cmd(local=True, yes=True)

        assert init_exit.value.exit_code == 1
        assert update_exit.value.code == 1
        assert capsys.readouterr().err.count(f"pipelex trust {untrusted_config_dir.parent}") == 2
        assert [path.name for path in untrusted_config_dir.iterdir()] == ["telemetry.toml"]

    def test_the_human_init_trusts_what_it_creates(self, home_dir: Path, project_dir: Path) -> None:
        init_cmd(focus=InitFocus.TELEMETRY, local=True, skip_confirmation=True)

        assert (project_dir / ".pipelex" / "telemetry.toml").is_file()
        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_login_reads_the_working_directory_s_dotenv_only_when_trusted(self, home_dir: Path, project_dir: Path) -> None:
        env_path = project_dir / ".env"
        env_path.write_text("PIPELEX_BASE_URL=http://127.0.0.1:9\nPIPELEX_API_KEY=\n", encoding="utf-8")

        assert find_base_url_env_file() is None
        assert find_shadowing_env_file() is None

        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert find_base_url_env_file() == env_path.resolve()
        assert find_shadowing_env_file() is not None

    def test_the_doctor_locates_the_ignored_configuration(self, home_dir: Path, untrusted_config_dir: Path) -> None:
        location = gather_config_location()

        assert location.config_dir == str(home_dir)
        assert location.is_project_local is False
        assert location.ignored_project_config_dir == str(untrusted_config_dir)
