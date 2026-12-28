"""What pipelex says of the project files it ignored: what they are, and the exact command that trusts their folder."""

import shlex
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.system.configuration import ignored_project_files
from pipelex.system.configuration.ignored_project_files import IgnoredProjectFiles, find_ignored_project_files, log_ignored_project_files
from pipelex.system.folder_trust import TRUSTED_FOLDERS_ENV_KEY, record_trusted_folder, trusted_folders_file_path


class TestIgnoredProjectFiles:
    @pytest.fixture(autouse=True)
    def nothing_reported_yet(self, mocker: MockerFixture) -> None:
        reported: set[IgnoredProjectFiles] = set()
        mocker.patch.object(ignored_project_files, "_reported", reported)
        mocker.patch.object(ignored_project_files, "get_ignored_dotenv", return_value=None)

    @pytest.mark.usefixtures("home_dir")
    def test_each_folder_is_named_once_in_the_command(self, project_dir: Path, mocker: MockerFixture) -> None:
        nested = project_dir / "my methods"
        env_paths = [project_dir / ".env", nested / ".env"]
        expected_folders = [[project_dir], [project_dir, nested]]
        for env_path, folders in zip(env_paths, expected_folders, strict=True):
            mocker.patch.object(ignored_project_files, "get_ignored_dotenv", return_value=env_path)

            ignored = find_ignored_project_files()

            assert ignored is not None
            assert ignored.paths == (project_dir / ".pipelex", env_path)
            assert shlex.split(ignored.trust_command) == ["pipelex", "trust", *map(str, folders)]
            assert ignored.trust_command in ignored.message
            assert TRUSTED_FOLDERS_ENV_KEY in ignored.message

    def test_a_trusted_project_ignores_nothing(self, home_dir: Path, project_dir: Path) -> None:
        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert find_ignored_project_files() is None

    @pytest.mark.usefixtures("project_dir")
    def test_an_unusable_record_is_named(self, home_dir: Path) -> None:
        home_dir.mkdir()
        trusted_folders_file_path(home_dir=home_dir).write_text("folders = [", encoding="utf-8")

        ignored = find_ignored_project_files()

        assert ignored is not None
        assert str(trusted_folders_file_path(home_dir=home_dir)) in ignored.message

    @pytest.mark.usefixtures("home_dir", "project_dir")
    def test_a_process_logs_it_once(self, mocker: MockerFixture) -> None:
        warning = mocker.patch("pipelex.system.configuration.ignored_project_files.log.warning")

        log_ignored_project_files()
        log_ignored_project_files()

        warning.assert_called_once()
