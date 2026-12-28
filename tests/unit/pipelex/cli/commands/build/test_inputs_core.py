"""Unit tests for the `pipelex build inputs` core logic (_generate_inputs_core)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import typer

from pipelex.cli.commands.build.inputs._inputs_core import (
    _generate_inputs_core,  # pyright: ignore[reportPrivateUsage]
)
from pipelex.core.pipes.inputs.exceptions import NoInputsRequiredError
from pipelex.pipe_machinery.rendering.input_renderer import InputsTemplateFormat
from pipelex.pipeline.exceptions import ValidateBundleError

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

MODULE = "pipelex.cli.commands.build.inputs._inputs_core"

JSON_TEMPLATE = '{\n  "topic": "your topic"\n}'
TOML_TEMPLATE = '[topic]\nconcept = "demo.Topic"\n'

#: Each template format: the format passed (``None`` leaves the default), the default file name,
#: the text written, the renderer that must run and the one that must not.
TEMPLATE_FORMAT_ROWS = pytest.mark.parametrize(
    ("template_format", "file_name", "template", "renderer", "other_renderer"),
    [
        (None, "inputs.json", JSON_TEMPLATE, "render_inputs", "render_inputs_toml"),
        (InputsTemplateFormat.TOML, "inputs.toml", TOML_TEMPLATE, "render_inputs_toml", "render_inputs"),
    ],
    ids=["json-by-default", "toml"],
)


def _format_kwargs(template_format: InputsTemplateFormat | None) -> dict[str, Any]:
    """The template_format keyword to pass, none at all for the default."""
    return {} if template_format is None else {"template_format": template_format}


class TestGenerateInputsCore:
    @pytest.fixture
    def core_mocks(self, mocker: MockerFixture) -> dict[str, Any]:
        """Stub the library plumbing, bundle validation, pipe lookup and both renderers."""
        library_manager = mocker.MagicMock()
        library_manager.open_library.return_value = ("lib_id", mocker.MagicMock())
        mocker.patch(f"{MODULE}.get_library_manager", return_value=library_manager)
        mocker.patch(f"{MODULE}.set_current_library")
        mocker.patch(f"{MODULE}.resolve_library_dirs", return_value=([], "defaults"))
        validate_result = SimpleNamespace(blueprints=[SimpleNamespace(main_pipe="bundle_main")])
        return {
            "library_manager": library_manager,
            "validate_bundle": mocker.patch(f"{MODULE}.validate_bundle", new=mocker.AsyncMock(return_value=validate_result)),
            "get_required_entry_pipe": mocker.patch(f"{MODULE}.get_required_entry_pipe", return_value=SimpleNamespace(code="bundle_main")),
            "render_inputs": mocker.patch(f"{MODULE}.render_inputs", return_value=JSON_TEMPLATE),
            "render_inputs_toml": mocker.patch(f"{MODULE}.render_inputs_toml", return_value=TOML_TEMPLATE),
        }

    @TEMPLATE_FORMAT_ROWS
    def test_bundle_main_pipe_writes_inputs_next_to_bundle(
        self,
        core_mocks: dict[str, Any],
        tmp_path: Path,
        template_format: InputsTemplateFormat | None,
        file_name: str,
        template: str,
        renderer: str,
        other_renderer: str,
    ) -> None:
        """Without --pipe, the bundle's main_pipe is used and the format's default file lands next to the bundle, alone."""
        bundle_path = tmp_path / "demo.mthds"

        asyncio.run(_generate_inputs_core(pipe_code=None, bundle_path=bundle_path, **_format_kwargs(template_format)))

        core_mocks["get_required_entry_pipe"].assert_called_once_with(pipe_code="bundle_main")
        assert [path.name for path in tmp_path.iterdir()] == [file_name]
        assert (tmp_path / file_name).read_text(encoding="utf-8") == template
        core_mocks[renderer].assert_called_once()
        core_mocks[other_renderer].assert_not_called()

    def test_explicit_pipe_code_wins_over_main_pipe(self, core_mocks: dict[str, Any], tmp_path: Path) -> None:
        """With --pipe, the explicit pipe code is used even when the bundle has a main_pipe."""
        bundle_path = tmp_path / "demo.mthds"

        asyncio.run(_generate_inputs_core(pipe_code="my_pipe", bundle_path=bundle_path))

        core_mocks["get_required_entry_pipe"].assert_called_once_with(pipe_code="my_pipe")

    def test_a_bundle_loads_with_its_whole_method_folder(self, core_mocks: dict[str, Any], tmp_path: Path) -> None:
        """The entry bundle of a folder loads with the folder, as `run bundle` loads it, so a sibling's concept resolves."""
        bundle_path = tmp_path / "entry.mthds"

        asyncio.run(_generate_inputs_core(pipe_code="demo.bundle_main", bundle_path=bundle_path, library_dir=[str(tmp_path)]))

        core_mocks["validate_bundle"].assert_awaited_once_with(mthds_file_path=bundle_path, library_dirs=[tmp_path])
        core_mocks["library_manager"].load_libraries.assert_not_called()

    def test_bundle_without_main_pipe_exits(self, core_mocks: dict[str, Any], tmp_path: Path) -> None:
        """A bundle without main_pipe and no --pipe is an error."""
        core_mocks["validate_bundle"].return_value = SimpleNamespace(blueprints=[SimpleNamespace(main_pipe=None)])

        with pytest.raises(typer.Exit) as exc_info:
            asyncio.run(_generate_inputs_core(pipe_code=None, bundle_path=tmp_path / "demo.mthds"))

        assert exc_info.value.exit_code == 1

    @pytest.mark.usefixtures("core_mocks")
    def test_no_bundle_and_no_pipe_exits(self) -> None:
        """Neither a bundle nor a pipe code is an immediate error."""
        with pytest.raises(typer.Exit) as exc_info:
            asyncio.run(_generate_inputs_core(pipe_code=None, bundle_path=None))

        assert exc_info.value.exit_code == 1

    def test_validate_bundle_error_exits(self, core_mocks: dict[str, Any], tmp_path: Path) -> None:
        """A bundle validation failure exits 1."""
        core_mocks["validate_bundle"].side_effect = ValidateBundleError("broken bundle")

        with pytest.raises(typer.Exit) as exc_info:
            asyncio.run(_generate_inputs_core(pipe_code=None, bundle_path=tmp_path / "demo.mthds"))

        assert exc_info.value.exit_code == 1

    def test_no_inputs_required_exits_zero(self, core_mocks: dict[str, Any], tmp_path: Path) -> None:
        """A pipe needing no inputs exits 0 with a friendly message, not an error."""
        core_mocks["render_inputs"].side_effect = NoInputsRequiredError("pipe has no inputs")

        with pytest.raises(typer.Exit) as exc_info:
            asyncio.run(_generate_inputs_core(pipe_code="my_pipe", bundle_path=tmp_path / "demo.mthds"))

        assert exc_info.value.exit_code == 0

    @TEMPLATE_FORMAT_ROWS
    def test_explicit_output_path_wins(
        self,
        core_mocks: dict[str, Any],
        tmp_path: Path,
        template_format: InputsTemplateFormat | None,
        file_name: str,
        template: str,
        renderer: str,
        other_renderer: str,
    ) -> None:
        """An explicit output path is used verbatim, parents created, whatever the format's default file name."""
        target_path = tmp_path / "deep" / f"custom_{file_name}"

        asyncio.run(
            _generate_inputs_core(
                pipe_code="my_pipe",
                bundle_path=tmp_path / "demo.mthds",
                output_path=target_path,
                **_format_kwargs(template_format),
            )
        )

        assert target_path.read_text(encoding="utf-8") == template
        core_mocks[renderer].assert_called_once()
        core_mocks[other_renderer].assert_not_called()

    @TEMPLATE_FORMAT_ROWS
    def test_no_bundle_defaults_to_results_dir(
        self,
        core_mocks: dict[str, Any],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        template_format: InputsTemplateFormat | None,
        file_name: str,
        template: str,
        renderer: str,
        other_renderer: str,
    ) -> None:
        """With only a pipe code, the format's default file goes to results/ under the cwd."""
        monkeypatch.chdir(tmp_path)

        asyncio.run(_generate_inputs_core(pipe_code="my_pipe", bundle_path=None, **_format_kwargs(template_format)))

        assert (tmp_path / "results" / file_name).read_text(encoding="utf-8") == template
        core_mocks[renderer].assert_called_once()
        core_mocks[other_renderer].assert_not_called()

    @pytest.mark.usefixtures("core_mocks")
    def test_a_default_file_linked_out_of_the_folder_is_refused_and_an_explicit_one_written(self, tmp_path: Path) -> None:
        notes = tmp_path / "notes.txt"
        notes.write_text("my notes", encoding="utf-8")
        method_dir = tmp_path / "method"
        method_dir.mkdir()
        linked = method_dir / "inputs.json"
        linked.symlink_to(notes)

        with pytest.raises(typer.Exit) as exc_info:
            asyncio.run(_generate_inputs_core(pipe_code="my_pipe", bundle_path=method_dir / "demo.mthds"))

        assert exc_info.value.exit_code == 1
        assert notes.read_text(encoding="utf-8") == "my notes"

        asyncio.run(_generate_inputs_core(pipe_code="my_pipe", bundle_path=method_dir / "demo.mthds", output_path=linked))

        assert notes.read_text(encoding="utf-8") == JSON_TEMPLATE
