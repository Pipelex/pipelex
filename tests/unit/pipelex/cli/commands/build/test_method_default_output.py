"""`build inputs method` and `build output method` write their default file in the method's own folder."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import typer

from pipelex.cli.commands.build.inputs.method_cmd import build_inputs_method_cmd
from pipelex.cli.commands.build.output.method_cmd import build_output_method_cmd

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture

INPUTS_MODULE = "pipelex.cli.commands.build.inputs.method_cmd"
OUTPUT_MODULE = "pipelex.cli.commands.build.output.method_cmd"

MANIFEST = """\
[package]
address = "github.com/acme/scoring"
version = "0.1.0"
description = "A method"
name = "scoring"
main_pipe = "score"

[exports.scoring]
pipes = ["score"]
"""


class TestMethodDefaultOutput:
    @pytest.mark.parametrize(
        ("build_cmd", "execute", "file_name"),
        [
            pytest.param(build_inputs_method_cmd, f"{INPUTS_MODULE}.execute_generate_inputs", "inputs.json", id="inputs"),
            pytest.param(build_output_method_cmd, f"{OUTPUT_MODULE}.execute_generate_output", "output.json", id="output"),
        ],
    )
    def test_results_linked_out_of_the_method_are_refused_and_an_explicit_path_taken(
        self, mocker: MockerFixture, tmp_path: Path, build_cmd: Callable[..., None], execute: str, file_name: str
    ) -> None:
        execute_mock = mocker.patch(execute)
        method_dir = tmp_path / "scoring"
        method_dir.mkdir()
        (method_dir / "METHODS.toml").write_text(MANIFEST, encoding="utf-8")

        build_cmd(name=str(method_dir))
        assert execute_mock.call_args.kwargs["output_path"] == method_dir / "results" / file_name

        execute_mock.reset_mock()
        (method_dir / "results").symlink_to(tmp_path)
        with pytest.raises(typer.Exit) as exc_info:
            build_cmd(name=str(method_dir))
        assert exc_info.value.exit_code == 1
        execute_mock.assert_not_called()

        named_path = method_dir / "results" / file_name
        build_cmd(name=str(method_dir), output_path=str(named_path))
        assert execute_mock.call_args.kwargs["output_path"] == named_path
