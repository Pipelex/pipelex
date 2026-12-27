"""The root command group of the `pipelex`, `pipelex-agent` and `pipelex-dev` CLIs."""

import sys
from collections.abc import Sequence
from typing import Any

from rich.panel import Panel
from rich.text import Text
from typer.core import TyperGroup
from typing_extensions import override

from pipelex.cli.exceptions import PipelexCLIError
from pipelex.runtime_hub import get_error_console
from pipelex.system.usage_stats.usage_stats_client import note_command_error
from pipelex.system.usage_stats.usage_stats_runs import usage_stats_error

#: The exit code of a command ended by a `PipelexCLIError`.
CLI_ERROR_EXIT_CODE = 1


class PipelexRootGroup(TyperGroup):
    """A root group that ends a command raising a `PipelexCLIError` with its message in a panel on stderr, and exit code 1.

    With `--traceback`, the stack trace is printed before the panel.

    Typer does this for the usage errors it raises itself, and gives no public class to raise for another one, so any
    other exception comes out under a traceback. Outside standalone mode the error reaches the caller, as Typer's do.
    """

    @override
    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        try:
            return super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=standalone_mode,
                windows_expand_args=windows_expand_args,
                **extra,
            )
        except PipelexCLIError as cli_error:
            if not standalone_mode:
                raise
            # Imported here so that pipelex-agent, whose own errors never pass here, does not load it at start.
            from pipelex.cli.error_handlers import print_traceback_if_requested  # ruff: ignore[import-outside-top-level]

            note_command_error(error=usage_stats_error(error=cli_error))
            print_traceback_if_requested(console=get_error_console())
            get_error_console().print(Panel(Text(cli_error.message), title="Error", title_align="left", border_style="red"))
            sys.exit(CLI_ERROR_EXIT_CODE)
