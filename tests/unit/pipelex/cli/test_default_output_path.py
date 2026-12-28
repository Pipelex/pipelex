"""The default output path of a command stays in its folder, whatever links the folder holds."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer

from pipelex.cli.default_output_path import default_output_path_or_exit


class TestDefaultOutputPath:
    @pytest.mark.parametrize("relative_path", [Path("inputs.json"), Path("results/inputs.json")])
    def test_a_path_in_the_folder_is_spelled_from_it(self, tmp_path: Path, relative_path: Path) -> None:
        assert default_output_path_or_exit(base_dir=tmp_path, relative_path=relative_path, command="build inputs") == tmp_path / relative_path

    def test_the_working_directory_keeps_a_relative_spelling(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.chdir(tmp_path)

        output_path = default_output_path_or_exit(base_dir=Path(), relative_path=Path("results/inputs.json"), command="build inputs")

        assert output_path == Path("results/inputs.json")

    @pytest.mark.parametrize("target_exists", [True, False])
    @pytest.mark.parametrize("linked", ["file", "folder"])
    def test_a_link_out_of_the_folder_is_refused(self, capsys: pytest.CaptureFixture[str], tmp_path: Path, linked: str, target_exists: bool) -> None:
        method_dir = tmp_path / "method"
        elsewhere = tmp_path / "elsewhere"
        method_dir.mkdir()
        if target_exists:
            elsewhere.mkdir()
        match linked:
            case "file":
                (method_dir / "results").mkdir()
                (method_dir / "results" / "inputs.json").symlink_to(elsewhere / "notes.json")
            case _:
                (method_dir / "results").symlink_to(elsewhere)

        with pytest.raises(typer.Exit) as exc_info:
            default_output_path_or_exit(base_dir=method_dir, relative_path=Path("results/inputs.json"), command="build inputs", exit_code=2)

        assert exc_info.value.exit_code == 2
        printed = capsys.readouterr().err
        assert "Failed to build inputs" in printed
        assert "--output" in printed

    def test_a_link_inside_the_folder_is_followed(self, tmp_path: Path) -> None:
        (tmp_path / "generated").mkdir()
        (tmp_path / "results").symlink_to(tmp_path / "generated")

        output_path = default_output_path_or_exit(base_dir=tmp_path, relative_path=Path("results/inputs.json"), command="build inputs")

        assert output_path == tmp_path / "results" / "inputs.json"

    def test_a_folder_reached_through_a_link_is_the_folder(self, tmp_path: Path) -> None:
        (tmp_path / "checkout").mkdir()
        linked_dir = tmp_path / "linked"
        linked_dir.symlink_to(tmp_path / "checkout")

        assert (
            default_output_path_or_exit(base_dir=linked_dir, relative_path=Path("inputs.json"), command="build inputs") == linked_dir / "inputs.json"
        )
