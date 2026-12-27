"""The root group each CLI shares: a `PipelexCLIError` is its message in a panel on stderr, and exit code 1."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import typer
from typer.testing import CliRunner

from pipelex.cli._cli import PipelexCLI
from pipelex.cli.agent_cli._agent_cli import PipelexAgentCLI
from pipelex.cli.dev_cli._dev_cli import PipelexDevCLI
from pipelex.cli.exceptions import PipelexCLIError

if TYPE_CHECKING:
    from pipelex.cli.root_group import PipelexRootGroup

_MESSAGE = "'[run]' in pipelex.toml is not a table"


def _fail() -> None:
    raise PipelexCLIError(_MESSAGE)


def _app(*, root_class: type[PipelexRootGroup]) -> typer.Typer:
    app = typer.Typer(cls=root_class)
    app.command(name="fail")(_fail)
    app.command(name="other")(_fail)
    return app


@pytest.mark.parametrize("root_class", [PipelexCLI, PipelexAgentCLI, PipelexDevCLI])
class TestRootGroup:
    def test_a_cli_error_is_a_panel_on_stderr_and_exits_one(self, root_class: type[PipelexRootGroup]) -> None:
        result = CliRunner().invoke(_app(root_class=root_class), ["fail"])

        assert result.exit_code == 1
        assert result.stdout == ""
        assert "Error" in result.stderr
        assert _MESSAGE in result.stderr
        assert "Traceback" not in result.stderr

    def test_outside_standalone_mode_the_error_reaches_the_caller(self, root_class: type[PipelexRootGroup]) -> None:
        with pytest.raises(PipelexCLIError, match="is not a table"):
            _app(root_class=root_class)(["fail"], standalone_mode=False)


class TestRootGroupTraceback:
    @pytest.mark.parametrize("args", [["--traceback", "fail"], ["fail", "--traceback"]])
    def test_the_traceback_asked_for_comes_before_the_panel(self, args: list[str]) -> None:
        """`PipelexCLI` is the only root that takes the flag."""
        result = CliRunner().invoke(_app(root_class=PipelexCLI), args)

        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr.index("Traceback") < result.stderr.index("─ Error ─")
        assert "Traceback" not in CliRunner().invoke(_app(root_class=PipelexCLI), ["fail"]).stderr
