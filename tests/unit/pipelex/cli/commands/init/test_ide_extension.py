"""Finding an editor's command line from the folders PATH names, never from the folder `pipelex init` runs in."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from pipelex.cli.commands.init.ide_extension import (
    EXTENSION_ID,
    _find_on_path,  # pyright: ignore[reportPrivateUsage]
    _get_available_ide_commands,  # pyright: ignore[reportPrivateUsage]
    suggest_extension_install_if_needed,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

MODULE = "pipelex.cli.commands.init.ide_extension"


def _write_command(*, folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    command_path = folder / name
    command_path.write_text("#!/bin/sh\necho Pipelex.pipelex\n", encoding="utf-8")
    command_path.chmod(0o755)
    return command_path


class TestIdeExtension:
    @pytest.mark.parametrize("relative_entry", ["", ".", "tools"])
    def test_an_editor_in_the_current_folder_is_not_found(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relative_entry: str) -> None:
        """A `code` in the project is not the user's editor, even when PATH holds an entry relative to the current folder."""
        _write_command(folder=tmp_path / "project" / relative_entry, name="code")
        monkeypatch.chdir(tmp_path / "project")
        monkeypatch.setenv("PATH", os.pathsep.join([relative_entry, str(tmp_path / "bin")]))

        assert _get_available_ide_commands() == {}

    def test_an_editor_on_path_is_started_by_its_absolute_path(self, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture, tmp_path: Path) -> None:
        _write_command(folder=tmp_path / "project", name="code")
        editor = _write_command(folder=tmp_path / "bin", name="code")
        monkeypatch.chdir(tmp_path / "project")
        monkeypatch.setenv("PATH", os.pathsep.join([".", str(tmp_path / "bin")]))
        run = mocker.patch(f"{MODULE}.subprocess.run", return_value=mocker.Mock(returncode=0, stdout="", stderr=""))
        mocker.patch(f"{MODULE}.Confirm.ask", return_value=True)

        suggest_extension_install_if_needed(console=Console(quiet=True))

        assert [call.args[0] for call in run.call_args_list] == [
            [str(editor), "--list-extensions"],
            [str(editor), "--install-extension", EXTENSION_ID],
        ]

    def test_windows_looks_for_the_suffixes_of_pathext(self, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture, tmp_path: Path) -> None:
        """VS Code ships a shell script named `code` beside `code.cmd`, and Windows starts the second."""
        _write_command(folder=tmp_path / "bin", name="code")
        editor = _write_command(folder=tmp_path / "bin", name="code.cmd")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))
        monkeypatch.setenv("PATHEXT", ".exe;.cmd")
        mocker.patch(f"{MODULE}.sys.platform", "win32")

        found = _find_on_path(cmd="code")

        assert found == str(editor)
