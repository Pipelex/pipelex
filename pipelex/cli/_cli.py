import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import typer
from typing_extensions import override

from pipelex.cli.commands.build.app import build_app
from pipelex.cli.commands.codegen.app import codegen_app
from pipelex.cli.commands.doctor_cmd import doctor_cmd
from pipelex.cli.commands.fix.app import fix_app
from pipelex.cli.commands.graph_cmd import graph_app
from pipelex.cli.commands.init.command import init_cmd
from pipelex.cli.commands.init.ui.types import InitFocus
from pipelex.cli.commands.login.command import login_cmd
from pipelex.cli.commands.migrate_cmd import migrate_cmd
from pipelex.cli.commands.plugins_cmd import plugins_app
from pipelex.cli.commands.resolve_cmd import resolve_cmd
from pipelex.cli.commands.run.app import run_app
from pipelex.cli.commands.show_cmd import show_app
from pipelex.cli.commands.trust_cmd import trust_cmd
from pipelex.cli.commands.update_cmd import update_cmd
from pipelex.cli.commands.usage_stats_cmd import usage_stats_app
from pipelex.cli.commands.validate.app import validate_app
from pipelex.cli.commands.which_cmd import which_cmd
from pipelex.cli.deck_notice import warn_if_deck_stale
from pipelex.cli.error_handlers import set_traceback_requested
from pipelex.cli.project_trust import print_ignored_project_files
from pipelex.cli.readiness import check_readiness
from pipelex.cli.root_group import PipelexRootGroup
from pipelex.cli.usage_stats_cli import STATISTICS_GROUP_NAME, run_with_usage_stats
from pipelex.cli.version_report import version_report_lines
from pipelex.runtime_hub import get_console
from pipelex.system.usage_stats.usage_stats_client import show_usage_stats_notice
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsSurface
from pipelex.tools.misc.package_utils import get_package_version

# Core commands in display order (natural ordering doesn't work between Typer groups and commands).
_CORE_COMMAND_ORDER: list[str] = [
    "init",
    "login",
    "trust",
    "doctor",
    "update",
    "migrate",
    "build",
    "validate",
    "fix",
    "resolve",
    "codegen",
    "run",
    "graph",
    "show",
    "which",
    "plugins",
    "usage-stats",
]

#: The global flags `PipelexCLI.make_context` removes wherever they appear on the command line.
_GLOBAL_FLAGS: frozenset[str] = frozenset({"--no-logo", "--traceback"})
#: The commands that run before the readiness checks, which they diagnose, repair or do not need.
_COMMANDS_WITHOUT_READINESS_CHECKS: frozenset[str] = frozenset(
    {"init", "login", "trust", "doctor", "update", "migrate", "which", STATISTICS_GROUP_NAME}
)


class PipelexCLI(PipelexRootGroup):
    """Custom CLI group that handles global options like --no-logo."""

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
        """Run the command between the start and the end of its usage statistics (`pipelex.cli.usage_stats_cli`)."""
        return run_with_usage_stats(
            root=self,
            args=list(args) if args is not None else sys.argv[1:],
            surface=UsageStatsSurface.PIPELEX,
            strip_flags=_GLOBAL_FLAGS,
            invoke=lambda: super(PipelexCLI, self).main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=standalone_mode,
                windows_expand_args=windows_expand_args,
                **extra,
            ),
        )

    @override
    def list_commands(self, ctx: Any) -> list[str]:
        return list(_CORE_COMMAND_ORDER)

    @override
    def get_command(self, ctx: Any, cmd_name: str) -> Any:
        cmd = super().get_command(ctx, cmd_name)
        if cmd is None:
            typer.echo(f"Unknown command: {cmd_name}")
            typer.echo(ctx.get_help())
            ctx.exit(1)
        return cmd

    @override
    def make_context(
        self,
        info_name: str | None,
        args: list[str],
        parent: Any = None,
        **extra: Any,
    ) -> Any:
        """Intercept global flags from args before Typer processes them.

        This allows --no-logo and --traceback to be placed anywhere in the
        command line (before or after subcommands) while keeping the CLI
        architecture clean.
        """
        no_logo = "--no-logo" in args
        if no_logo:
            args = [arg for arg in args if arg != "--no-logo"]

        traceback = "--traceback" in args
        if traceback:
            args = [arg for arg in args if arg != "--traceback"]

        ctx = super().make_context(info_name, args, parent, **extra)
        ctx.ensure_object(dict)
        ctx.obj["no_logo"] = no_logo
        ctx.obj["traceback"] = traceback
        # Record at parse time, for the error handlers, which are handed no context.
        set_traceback_requested(value=traceback)
        return ctx


app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
    cls=PipelexCLI,
)


def version_callback(value: bool) -> None:  # kw-only: ignore — Typer invokes Option callbacks positionally
    """Print the version handshake and exit when --version is passed."""
    if value:
        for line in version_report_lines(program_name="pipelex"):
            typer.echo(line)
        raise typer.Exit


@app.callback(invoke_without_command=True)
def app_callback(
    ctx: typer.Context,
    version: Annotated[  # ruff: ignore[unused-function-argument]
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show version and exit.",
            callback=version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    # The statistics group prints what it was asked for and nothing else: its JSON status is read by other programs.
    if ctx.invoked_subcommand == STATISTICS_GROUP_NAME:
        return

    console = get_console()
    package_version = get_package_version()

    # Get no_logo flag from context (set by PipelexCLI.make_context).
    no_logo = ctx.obj.get("no_logo", False) if ctx.obj else False

    if no_logo:
        console.print(f"Pipelex v{package_version}")
    else:
        console.print(
            f"""

░█████████  ░[bold green4]██[/bold green4]                      ░██
░██     ░██                          ░██
░██     ░██ ░██░████████   ░███████  ░██  ░███████  ░██    ░[bold green4]██[/bold green4]
░█████████  ░██░██    ░██ ░██    ░██ ░██ ░██    ░██  ░██  ░██
░██         ░██░██    ░██ ░█████████ ░██ ░█████████   ░█████
░██         ░██░███   ░██ ░██        ░██ ░██         ░██  ░██
░██         ░██░██░█████   ░███████  ░██  ░███████  ░██    ░██
               ░██
               ░██                                     v[cyan]{package_version}[/cyan]
"""
        )
    # Said by every command, since none of them reads an untrusted folder's files. `trust` is the remedy itself.
    if ctx.invoked_subcommand is not None and ctx.invoked_subcommand != "trust":
        print_ignored_project_files()

    # Skip checks if no command is being run (e.g., just --help) or if running setup/diagnostic commands
    if ctx.invoked_subcommand is None or ctx.invoked_subcommand in _COMMANDS_WITHOUT_READINESS_CHECKS:
        return

    # Check system readiness (dependencies and venv for dev installs)
    check_readiness()

    # Warn if the model deck has fallen behind the installed pipelex version. `run` warns from its local branch
    # instead, once it knows the run executes here: a hosted run reads no deck.
    if ctx.invoked_subcommand != "run":
        warn_if_deck_stale()


@app.command(
    name="init",
    help="Initialize Pipelex: configuration, where runs execute (the hosted Pipelex API or this machine), backends, credentials, and telemetry",
)
def init_command(
    focus: Annotated[
        InitFocus,
        typer.Argument(
            help="What to initialize: 'all' (default), 'config', 'credentials', 'inference', 'routing', or 'telemetry'",
        ),
    ] = InitFocus.ALL,
    local: Annotated[
        bool,
        typer.Option(
            "--local",
            "-l",
            help=(
                "Create project-level .pipelex/ at the detected project root instead of the home configuration directory "
                "(~/.pipelex/, or PIPELEX_HOME)"
            ),
        ),
    ] = False,
) -> None:
    """Initialize Pipelex configuration in the home configuration directory (~/.pipelex, or PIPELEX_HOME) or project .pipelex (--local).

    Focus options:

      all          Full setup (default): config files, then where runs execute: on the hosted Pipelex API
                   (signs you in for a Pipelex API key) or on this machine (backends, routing, provider keys);
                   then telemetry

      config       Reset configuration files; on a first setup, ask where runs execute as 'all' does

      credentials  Prompt for missing API keys only (reads enabled backends, saves to the .env in the home configuration directory)

      inference    Reset the inference backends runs on this machine use and prompt for missing API keys
                   (where runs execute stays as it is)

      routing      Reset routing profile

      telemetry    Reset telemetry preferences
    """
    # `pipelex init` carries the usage statistics notice's text whenever they are on, ahead of its own output.
    show_usage_stats_notice()
    init_cmd(focus=focus, local=local)


@app.command(name="login", help="Get a Pipelex API key through your browser and save it for runs on the hosted Pipelex API")
def login_command(
    paste: Annotated[
        bool,
        typer.Option(
            "--paste",
            help="Paste a key created in the Pipelex Studio instead of opening a browser (for a remote machine or CI)",
        ),
    ] = False,
    label: Annotated[
        str | None,
        typer.Option(
            "--label",
            help=(
                "Name the key: the Studio replaces your key of that label in your active organization, or creates one with it "
                "when you hold none, instead of adding a key labelled 'Pipelex CLI' (1 to 64 characters, no control characters; "
                "not with --paste)"
            ),
            show_default=False,
        ),
    ] = None,
) -> None:
    """Get a Pipelex API key and save it to the .env in the home configuration directory (~/.pipelex/.env, or PIPELEX_HOME) as PIPELEX_API_KEY.

    Opens the Pipelex Studio in your browser, which hands a new key back to this command on a local port once you confirm
    it there. The key is checked with the hosted API before it is saved, and never printed; the command names the
    organization the key acts for. PIPELEX_APP_URL aims the command at another deployment of the Pipelex Studio, PIPELEX_BASE_URL at another
    hosted API.
    """
    login_cmd(paste=paste, label=label)


@app.command(name="trust", help="Trust a project folder, so that its .pipelex/ and its .env apply")
def trust_command(
    folders: Annotated[
        list[Path],
        typer.Argument(help="The folders to trust, each directly holding a .pipelex/ or a .env", show_default=False),
    ],
) -> None:
    """Record in the home configuration directory that you trust a project folder.

    Until you do, nothing in the folder's .pipelex/ or .env applies, whatever the command: those files can send your keys
    to an address they name and replace your environment variables. Read them first. Trust covers that one folder, not
    the folders under it. The record is trusted_folders.toml in ~/.pipelex/, or under PIPELEX_HOME; delete a folder's
    line there to withdraw it.
    """
    trust_cmd(folders=folders)


@app.command(name="doctor", help="Check Pipelex configuration health and suggest fixes")
def doctor_command(
    fix: Annotated[bool, typer.Option("--fix", "-f", help="Offer to fix detected issues interactively")] = False,
) -> None:
    """Check Pipelex configuration health."""
    doctor_cmd(fix=fix)


@app.command(name="update", help="Update the model deck and backends/internal.toml to match the installed pipelex version")
def update_command(
    local: Annotated[
        bool,
        typer.Option(
            "--local",
            "-l",
            help="Force the project-local .pipelex/ files. Default targets the resolved dirs (project if .pipelex/ has them, else global)",
        ),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Apply updates without the interactive confirmation prompt")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show the planned actions without modifying any file")] = False,
    no_backup: Annotated[bool, typer.Option("--no-backup", help="Skip .bak files when overwriting locally-modified managed files")] = False,
) -> None:
    """Refresh the installed deck and backends/internal.toml to match the kit shipped with the running pipelex version."""
    update_cmd(local=local, yes=yes, dry_run=dry_run, no_backup=no_backup)


@app.command(name="migrate", help="Migrate this machine's Pipelex configuration files to the current schema")
def migrate_command(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Report what would change and write nothing")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Apply without the interactive confirmation")] = False,
) -> None:
    """Bring the configuration files in the home configuration directory and the project .pipelex/ up to the current schema.

    The home configuration directory is ~/.pipelex/, or the directory PIPELEX_HOME names.

    Runs on a configuration that cannot load — it needs the migration ledger, the applier and the
    filesystem, and nothing else. Every file it rewrites is backed up beside itself first.
    """
    migrate_cmd(dry_run=dry_run, yes=yes)


app.add_typer(build_app, name="build", help="Generate example inputs, example outputs and structure classes for a pipe")
app.add_typer(
    validate_app,
    name="validate",
    help="Validate a method or pipe: static validation for syntax and dependencies, dry-run execution for logic and consistency",
)
app.add_typer(
    fix_app,
    name="fix",
    help="Apply deterministic safe fixes to a bundle (.mthds) and re-validate until valid, or migrate a method's function names",
)
app.command(name="resolve", help="Resolve a bundle closure into the normalized library crate (JSON or TOML) on stdout")(resolve_cmd)
app.add_typer(
    codegen_app, name="codegen", help="Project the resolved crate into typed, runnable artifacts (types, inputs, contracts) and check for drift"
)
app.add_typer(run_app, name="run", help="Run a method, a pipe, or a bundle (.mthds), on this machine or on the hosted Pipelex API (--hosted)")
app.add_typer(graph_app, name="graph", help="Generate and render execution graphs")
app.add_typer(show_app, name="show", help="Show configuration, pipes, and list AI models")
app.command(name="which", help="Locate where a pipe is defined, similar to 'which' for executables")(which_cmd)
app.add_typer(plugins_app, name="plugins", help="Inspect the discovered plugins (inference backends, orchestrators) and their contributions")
app.add_typer(
    usage_stats_app,
    name=STATISTICS_GROUP_NAME,
    help="See and change the anonymous usage statistics of every Pipelex tool on this machine (status, disable, enable, reset-id)",
)
