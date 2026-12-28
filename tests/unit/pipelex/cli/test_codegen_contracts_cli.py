"""The `pipelex codegen contracts` CLI: the written document, write-if-changed, output paths and exit codes.

Boot/teardown and the crate loader are mocked out so no real Pipelex is made, and `build_method_contracts` is
stubbed, so these tests pin the command's wiring. The derivation itself is covered against a real library in
`tests/integration/pipelex/codegen/test_method_contracts.py`.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import typer

from pipelex.cli.commands.codegen.contracts_cmd import codegen_contracts_cmd
from pipelex.codegen.contracts import DEFAULT_CONTRACTS_FILE_NAME, MethodContracts
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.pipeline.exceptions import MethodEntryError, PipeIOContractError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture, MockType

CONTRACTS = "pipelex.cli.commands.codegen.contracts_cmd"


def _contracts() -> MethodContracts:
    return MethodContracts(
        engine_version="1.2.3",
        crate_fingerprint="deadbeef",
        default_pipe_ref="scoring.run_scoring",
        pending_signatures=[],
        is_runnable=True,
        is_runnable_by_pipe={"scoring.run_scoring": True},
        pipe_io_contracts={},
        input_form={},
        output_form={},
    )


def _given_roots(library_dirs: list[Path] | None) -> tuple[list[Path], str]:
    """The closure's roots as `resolve_library_dirs` resolves paths given explicitly."""
    return list(library_dirs or []), "per-call"


class TestCodegenContractsCli:
    def _neutralize_boot(self, mocker: MockerFixture) -> MockType:
        boot = mocker.patch(f"{CONTRACTS}.make_pipelex_for_cli")
        mocker.patch(f"{CONTRACTS}.Pipelex.teardown_if_needed")
        mocker.patch(f"{CONTRACTS}.tag")
        telemetry_manager = mocker.patch(f"{CONTRACTS}.get_telemetry_manager").return_value
        telemetry_manager.telemetry_context.return_value = contextlib.nullcontext()
        # The closure's roots are the paths given, and no manifest is found unless a test says so.
        mocker.patch(f"{CONTRACTS}.resolve_library_dirs", side_effect=_given_roots)
        mocker.patch(f"{CONTRACTS}.find_method_manifest", return_value=None)
        return boot

    def test_writes_the_rendered_document_offline(self, mocker: MockerFixture, tmp_path: Path) -> None:
        boot = self._neutralize_boot(mocker)
        crate = LibraryCrate(fingerprint="deadbeef")
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=crate)
        build = mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())
        destination = tmp_path / "generated" / "contracts.json"

        codegen_contracts_cmd(paths=[tmp_path / "method"], output=str(destination), library_dir=None)

        assert destination.read_text(encoding="utf-8") == _contracts().render()
        assert build.call_args.kwargs["crate"] is crate
        # Contracts need no inference, like every codegen command.
        assert boot.call_args.kwargs["needs_inference"] is False

    @pytest.mark.parametrize(
        ("paths", "library_dir", "expected_library_dirs"),
        [
            pytest.param([Path("method.mthds")], [Path("lib")], [Path("method.mthds"), Path("lib")], id="paths-and-library-dirs-form-the-closure"),
            pytest.param(None, None, None, id="no-paths-falls-back-to-the-default-library-dirs"),
        ],
    )
    def test_the_roots_the_closure_loads_from(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        paths: list[Path] | None,
        library_dir: list[Path] | None,
        expected_library_dirs: list[Path] | None,
    ) -> None:
        self._neutralize_boot(mocker)
        load = mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())

        codegen_contracts_cmd(paths=paths, output=str(tmp_path / "c.json"), library_dir=library_dir)

        assert load.call_args.kwargs["library_dirs"] == expected_library_dirs

    def test_the_method_folder_s_manifest_reaches_the_derivation(self, mocker: MockerFixture, tmp_path: Path) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        manifest = mocker.sentinel.manifest
        find_manifest = mocker.patch(f"{CONTRACTS}.find_method_manifest", return_value=manifest)
        build = mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())
        method_dir = tmp_path / "method"

        codegen_contracts_cmd(paths=[method_dir], output=str(tmp_path / "c.json"), library_dir=None)

        assert find_manifest.call_args.kwargs["library_dirs"] == [method_dir]
        assert build.call_args.kwargs["manifest"] is manifest
        assert build.call_args.kwargs["library_dirs"] == [method_dir]

    def test_an_unreadable_manifest_is_exit_1_before_the_load_and_nothing_is_written(self, mocker: MockerFixture, tmp_path: Path) -> None:
        self._neutralize_boot(mocker)
        load = mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.find_method_manifest", side_effect=MethodEntryError("the METHODS.toml cannot be read"))
        destination = tmp_path / "contracts.json"

        with pytest.raises(typer.Exit) as exc_info:
            codegen_contracts_cmd(paths=[tmp_path], output=str(destination), library_dir=None)

        assert exc_info.value.exit_code == 1
        assert not destination.exists()
        # The load reads the same manifest, and would report it as a fault of this host's library.
        load.assert_not_called()

    def test_a_json_schema_that_cannot_be_rendered_is_exit_2_and_nothing_is_written(self, mocker: MockerFixture, tmp_path: Path) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.build_method_contracts", side_effect=PipeIOContractError("no JSON Schema for 'ProbeThing'"))
        destination = tmp_path / "contracts.json"

        with pytest.raises(typer.Exit) as exc_info:
            codegen_contracts_cmd(paths=[tmp_path], output=str(destination), library_dir=None)

        assert exc_info.value.exit_code == 2
        assert not destination.exists()

    def test_write_if_changed_leaves_a_current_document_untouched(self, mocker: MockerFixture, tmp_path: Path) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())
        destination = tmp_path / "contracts.json"
        destination.write_text(_contracts().render(), encoding="utf-8")
        save = mocker.patch(f"{CONTRACTS}.save_text_to_path")

        codegen_contracts_cmd(paths=None, output=str(destination), library_dir=None)

        save.assert_not_called()

    def test_default_output_is_contracts_json_in_the_current_directory(
        self, mocker: MockerFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())
        monkeypatch.chdir(tmp_path)

        codegen_contracts_cmd(paths=None, library_dir=None)

        assert (tmp_path / DEFAULT_CONTRACTS_FILE_NAME).is_file()

    def test_expands_a_home_relative_output(self, mocker: MockerFixture) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())
        mocker.patch(f"{CONTRACTS}.failable_load_text_from_path", return_value=None)
        mocker.patch(f"{CONTRACTS}.ensure_directory_for_file_path")
        save = mocker.patch(f"{CONTRACTS}.save_text_to_path")

        codegen_contracts_cmd(paths=None, output="~/generated/contracts.json", library_dir=None)

        assert save.call_args.kwargs["path"] == Path.home() / "generated" / "contracts.json"

    @pytest.mark.parametrize("exit_code", [1, 2])
    def test_the_resolve_verdict_exit_code_propagates_and_nothing_is_written(self, mocker: MockerFixture, tmp_path: Path, exit_code: int) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", side_effect=typer.Exit(exit_code))
        destination = tmp_path / "contracts.json"

        with pytest.raises(typer.Exit) as exc_info:
            codegen_contracts_cmd(paths=None, output=str(destination), library_dir=None)

        assert exc_info.value.exit_code == exit_code
        assert not destination.exists()

    def test_a_default_document_linked_out_of_the_folder_is_refused_and_an_explicit_one_written(
        self, mocker: MockerFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._neutralize_boot(mocker)
        mocker.patch(f"{CONTRACTS}.load_normalized_crate_or_exit", return_value=LibraryCrate())
        mocker.patch(f"{CONTRACTS}.build_method_contracts", return_value=_contracts())
        notes = tmp_path / "notes.txt"
        notes.write_text("my notes", encoding="utf-8")
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / DEFAULT_CONTRACTS_FILE_NAME).symlink_to(notes)
        monkeypatch.chdir(project_dir)

        with pytest.raises(typer.Exit) as exc_info:
            codegen_contracts_cmd(paths=None, library_dir=None)

        assert exc_info.value.exit_code == 2
        assert notes.read_text(encoding="utf-8") == "my notes"

        codegen_contracts_cmd(paths=None, output=DEFAULT_CONTRACTS_FILE_NAME, library_dir=None)

        assert notes.read_text(encoding="utf-8") == _contracts().render()
