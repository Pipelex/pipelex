"""Which folders are trusted: the record in the home configuration directory, and the environment variable."""

import os
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.system.folder_trust import (
    TRUSTED_FOLDERS_ENV_KEY,
    is_folder_trusted,
    read_recorded_trust,
    record_trusted_folder,
    render_trust_command,
    trusted_folders_file_path,
)


class TestTrustedFolders:
    def test_nothing_is_trusted_until_it_is_recorded(self, home_dir: Path, project_dir: Path) -> None:
        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)
        assert not home_dir.exists()

        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)
        assert read_recorded_trust(home_dir=home_dir).folders == [project_dir.resolve()]

    def test_trust_covers_the_folder_alone(self, home_dir: Path, project_dir: Path, tmp_path: Path) -> None:
        nested = project_dir / "nested"
        nested.mkdir()
        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert not is_folder_trusted(folder=nested, home_dir=home_dir)
        assert not is_folder_trusted(folder=tmp_path, home_dir=home_dir)

    def test_a_link_to_a_trusted_folder_is_that_folder(self, home_dir: Path, project_dir: Path, tmp_path: Path) -> None:
        link = tmp_path / "link"
        link.symlink_to(project_dir)
        record_trusted_folder(folder=link, home_dir=home_dir)

        assert read_recorded_trust(home_dir=home_dir).folders == [project_dir.resolve()]
        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)

    def test_a_link_in_the_place_of_a_trusted_folder_is_not_trusted(self, home_dir: Path, project_dir: Path, tmp_path: Path) -> None:
        trusted = tmp_path / "trusted"
        trusted.mkdir()
        record_trusted_folder(folder=trusted, home_dir=home_dir)
        trusted.rename(tmp_path / "moved")
        trusted.symlink_to(project_dir)

        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)
        assert not is_folder_trusted(folder=trusted, home_dir=home_dir)

    def test_an_entry_that_is_no_path_trusts_nothing(self, home_dir: Path, project_dir: Path) -> None:
        home_dir.mkdir()
        trusted_folders_file_path(home_dir=home_dir).write_text('folders = ["/a\\u0000b"]\n', encoding="utf-8")

        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)

    @pytest.mark.parametrize(("os_name", "expected"), [("posix", "pipelex trust '/my projects/one'"), ("nt", 'pipelex trust "/my projects/one"')])
    def test_the_command_is_quoted_for_the_system_s_shell(self, mocker: MockerFixture, os_name: str, expected: str) -> None:
        folder = Path("/my projects/one")
        mocker.patch("pipelex.system.folder_trust.os.name", os_name)
        command = render_trust_command(folders=[folder])
        mocker.stopall()

        assert command == expected

    @pytest.mark.parametrize(("folder", "expected"), [("/a&b", '"/a&b"'), ("/a$(b)", '"<folder>"'), ("/%a%", '"<folder>"')])
    def test_a_windows_command_lets_no_path_be_read_as_syntax(self, mocker: MockerFixture, folder: str, expected: str) -> None:
        path = Path(folder)
        mocker.patch("pipelex.system.folder_trust.os.name", "nt")
        command = render_trust_command(folders=[path])
        mocker.stopall()

        assert command == f"pipelex trust {expected}"

    def test_recording_keeps_the_file_s_other_lines_and_adds_no_duplicate(self, home_dir: Path, project_dir: Path, tmp_path: Path) -> None:
        home_dir.mkdir()
        file_path = trusted_folders_file_path(home_dir=home_dir)
        file_path.write_text(f"# my own note\nfolders = ['{tmp_path / 'other'}']\n", encoding="utf-8")

        record_trusted_folder(folder=project_dir, home_dir=home_dir)
        once = file_path.read_text(encoding="utf-8")
        record_trusted_folder(folder=project_dir, home_dir=home_dir)

        assert "# my own note" in once
        assert read_recorded_trust(home_dir=home_dir).folders == [tmp_path / "other", project_dir.resolve()]
        assert file_path.read_text(encoding="utf-8") == once

    @pytest.mark.parametrize("content", ["folders = [", 'folders = "/"', "folders = [1]"])
    def test_a_malformed_record_trusts_nothing_and_is_never_overwritten(self, home_dir: Path, project_dir: Path, content: str) -> None:
        home_dir.mkdir()
        file_path = trusted_folders_file_path(home_dir=home_dir)
        file_path.write_text(content, encoding="utf-8")

        assert read_recorded_trust(home_dir=home_dir).problem is not None
        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)
        with pytest.raises(ValueError, match=r"trusted_folders\.toml"):
            record_trusted_folder(folder=project_dir, home_dir=home_dir)
        assert file_path.read_text(encoding="utf-8") == content

    def test_the_variable_lists_absolute_folders(self, home_dir: Path, project_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(TRUSTED_FOLDERS_ENV_KEY, os.pathsep.join([str(tmp_path / "other"), str(project_dir)]))

        assert is_folder_trusted(folder=project_dir, home_dir=home_dir)
        assert not is_folder_trusted(folder=tmp_path, home_dir=home_dir)

    @pytest.mark.parametrize("value", ["", ".", "1", "true", "*", os.pathsep])
    def test_a_value_naming_no_absolute_folder_trusts_nothing(
        self, home_dir: Path, project_dir: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        """A relative entry would follow the working directory, so it would trust whatever folder a command runs in."""
        monkeypatch.setenv(TRUSTED_FOLDERS_ENV_KEY, value)

        assert not is_folder_trusted(folder=project_dir, home_dir=home_dir)
