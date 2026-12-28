"""No reader of the project layer sees a `.pipelex/` whose folder is not trusted, and all of them see a trusted one."""

from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.system.environment import PIPELEX_HOME_ENV_KEY
from pipelex.system.folder_trust import record_trusted_folder
from pipelex.system.usage_stats.usage_stats_switches import project_setting_says_off


def _paths_read(*, loader: ConfigLoader) -> list[Path]:
    return [
        *loader.config_file_paths(),
        *loader.backends_file_paths(),
        *loader.routing_profiles_file_paths(),
        loader.backends_dir_path,
        loader.model_decks_dir_path,
        loader.resolve_config_file("telemetry.toml"),
        *loader.existing_config_dirs,
    ]


class TestProjectConfigTrust:
    @pytest.mark.usefixtures("home_dir")
    def test_an_untrusted_project_is_read_by_nobody(self, project_dir: Path) -> None:
        loader = ConfigLoader()

        assert loader.project_config_dir is None
        assert loader.ignored_project_config_dir == project_dir / ".pipelex"
        assert not [path for path in _paths_read(loader=loader) if path.is_relative_to(project_dir / ".pipelex")]
        assert loader.load_config()["runtime"]["log"]["default_log_level"] != "ERROR"

    def test_a_trusted_project_applies(self, home_dir: Path, project_dir: Path) -> None:
        record_trusted_folder(folder=project_dir, home_dir=home_dir)
        loader = ConfigLoader()

        assert loader.project_config_dir == project_dir / ".pipelex"
        assert loader.ignored_project_config_dir is None
        assert loader.backends_file_path == project_dir / ".pipelex" / "inference" / "backends.toml"
        assert loader.load_config()["runtime"]["log"]["default_log_level"] == "ERROR"

    def test_a_configuration_found_in_a_parent_needs_the_parent_trusted(
        self, home_dir: Path, project_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        nested = project_dir / "methods" / "nested"
        nested.mkdir(parents=True)
        monkeypatch.chdir(nested)
        record_trusted_folder(folder=nested, home_dir=home_dir)

        assert ConfigLoader().ignored_project_config_dir == project_dir / ".pipelex"

        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert ConfigLoader().project_config_dir == project_dir / ".pipelex"

    @pytest.mark.usefixtures("home_dir")
    def test_the_home_directory_applies_wherever_it_stands(self, project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(PIPELEX_HOME_ENV_KEY, str(project_dir / ".pipelex"))
        loader = ConfigLoader()

        assert loader.ignored_project_config_dir is None
        assert loader.existing_config_dirs == [project_dir / ".pipelex"]

    @pytest.mark.usefixtures("home_dir")
    def test_a_directory_of_run_outputs_is_no_configuration(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A run in a project with no configuration creates `.pipelex/` itself, for the files it stores and its traces."""
        project = tmp_path / "bare"
        (project / ".git").mkdir(parents=True)
        for name in ("storage", "traces"):
            (project / ".pipelex" / name).mkdir(parents=True)
        monkeypatch.chdir(project)

        assert ConfigLoader().ignored_project_config_dir is None

        (project / ".pipelex" / "telemetry.toml").write_text("", encoding="utf-8")

        assert ConfigLoader().ignored_project_config_dir == project / ".pipelex"

    @pytest.mark.usefixtures("home_dir")
    def test_an_unread_dotenv_keeps_statistics_off(self, tmp_path: Path, mocker: MockerFixture) -> None:
        assert not project_setting_says_off(cwd=tmp_path)

        mocker.patch("pipelex.system.usage_stats.usage_stats_switches.get_ignored_dotenv", return_value=tmp_path / ".env")

        assert project_setting_says_off(cwd=tmp_path)

    def test_an_unread_project_setting_keeps_statistics_off(self, home_dir: Path, project_dir: Path) -> None:
        """The file may refuse statistics, and pipelex has not read it: it is a file that cannot be read, which says off."""
        assert project_setting_says_off(cwd=project_dir)

        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert not project_setting_says_off(cwd=project_dir)
