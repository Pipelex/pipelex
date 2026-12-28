"""The usage statistics of a `pipelex` or `pipelex-agent` command: read before it runs, reported once it ends.

Both CLIs' root groups run every invocation through `run_with_usage_stats`, which, before the command does any work,
finds the command's path in the command tree (never its arguments), reads every switch and prints the notice; and once
the command ends, whatever its outcome, records one `command_completed` and delivers what the command recorded. The
contract is `conformance/specs/usage-statistics.md`, "`command_completed`" and "Notice".

No event is sent for `--help`, `--version`, an invocation with no command, or the `usage-stats` group itself, whose
commands never send, queue or print the notice.
"""

import time
from collections.abc import Callable, Sequence
from enum import Enum
from typing import Any, NamedTuple, Protocol, TypeAlias, TypeVar, cast, runtime_checkable

import typer
from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption

from pipelex import log
from pipelex.base_exceptions import PipelexError
from pipelex.system.usage_stats.usage_stats_client import UsageStatsClient, configure_usage_stats_for_cli, get_usage_stats_client
from pipelex.system.usage_stats.usage_stats_contract import (
    INIT_COMMAND,
    OTHER_COMMAND,
    PIPELEX_AGENT_COMMANDS,
    PIPELEX_COMMANDS,
    UsageStatsEventName,
    UsageStatsOutcome,
    UsageStatsSurface,
)
from pipelex.system.usage_stats.usage_stats_events import CommandCompletedProperties, UsageStatsEvent, bounded_duration_ms
from pipelex.system.usage_stats.usage_stats_runs import usage_stats_error
from pipelex.tools.log.error_fields import error_fields

#: The statistics command group, `pipelex usage-stats`.
STATISTICS_GROUP_NAME = "usage-stats"
#: The exit code of a command interrupted by Ctrl-C, as Typer and the shells report it.
INTERRUPTED_EXIT_CODE = 130

_FORMAT_OPTION = "--format"
_ERROR_FORMAT_OPTION = "--error-format"
_JSON = "json"
#: The formats a `pipelex-agent` error stream is written in, which a command's `--format` must offer for its errors to follow it.
_ERROR_FORMATS = frozenset({"json", "markdown"})

ResultT = TypeVar("ResultT")

# typer's own base classes of these are private.
CliCommand: TypeAlias = TyperCommand | TyperGroup
CliParameter: TypeAlias = TyperOption | TyperArgument


@runtime_checkable
class RoutesToDefaultCommand(Protocol):
    """A command group that runs one of its commands when an invocation names none, as `pipelex validate --all` runs `validate pipe`."""

    def default_command_for(self, *, args: Sequence[str]) -> str | None:
        """The command `args`, the arguments after the group's name, are routed to when they name none; `None` otherwise."""
        ...


class CliInvocation(NamedTuple):
    """What an invocation is, as far as statistics go: the command it runs, if one is counted, and who reads its stderr."""

    command: str | None
    is_statistics_group: bool
    is_machine_read: bool


def _find_param(*, command: CliCommand, token: str) -> CliParameter | None:
    for param in cast("list[CliParameter]", command.params):
        if token in param.opts or token in param.secondary_opts:
            return param
    return None


def _takes_value(*, param: CliParameter) -> bool:
    if isinstance(param, TyperOption):
        return not param.is_flag and not param.count
    return True


def _option_value(*, args: Sequence[str], option: str) -> str | None:
    """The last value given to `option` among a leaf command's arguments, as `--option value` or `--option=value`."""
    value: str | None = None
    index_arg = 0
    while index_arg < len(args):
        token = args[index_arg]
        if token == "--":
            break
        if token == option and index_arg + 1 < len(args):
            value = args[index_arg + 1]
            index_arg += 2
            continue
        if token.startswith(f"{option}="):
            value = token.split("=", 1)[1]
        index_arg += 1
    return value


def _default_of(*, command: CliCommand, option: str) -> str | None:
    param = _find_param(command=command, token=option)
    if param is None or param.default is None or callable(param.default):
        return None
    return str(param.default)


def _format_feeds_errors(*, param: CliParameter | None) -> bool:
    """Whether a command's `--format` decides its errors when nothing else does: a presentation format, markdown or json.

    `inputs`' `--format` chooses a template's serialization, json or toml, and its errors never follow it.
    """
    # Every `--format` defaults to a member of the enum it takes, which names its formats without typer's private types.
    if param is None or not isinstance(param.default, Enum):
        return False
    return frozenset(str(choice.value) for choice in type(param.default)) == _ERROR_FORMATS


def _errors_are_json(*, command: CliCommand, args: Sequence[str], root_error_format: str | None) -> bool:
    """Whether a `pipelex-agent` command's errors are JSON, with the precedence the command itself settles them by.

    The command's own `--error-format`, else the program's (`root_error_format`, given before the command), else the
    command's `--format` when it is a presentation format, given or by default, else JSON: the order
    `pipelex.cli.agent_cli.commands.agent_output.use_agent_cli_error_format` applies, so the notice is kept off a
    stream that will carry a JSON problem, wherever the flag that made it JSON was written.
    """
    chosen: str | None = None
    if _find_param(command=command, token=_ERROR_FORMAT_OPTION) is not None:
        chosen = _option_value(args=args, option=_ERROR_FORMAT_OPTION) or _default_of(command=command, option=_ERROR_FORMAT_OPTION)
    chosen = chosen or root_error_format
    if chosen is None and _format_feeds_errors(param=_find_param(command=command, token=_FORMAT_OPTION)):
        chosen = _option_value(args=args, option=_FORMAT_OPTION) or _default_of(command=command, option=_FORMAT_OPTION)
    return chosen is None or chosen.strip().lower() == _JSON


def _allowed_commands(*, surface: UsageStatsSurface) -> frozenset[str]:
    match surface:
        case UsageStatsSurface.PIPELEX:
            return PIPELEX_COMMANDS
        case UsageStatsSurface.PIPELEX_AGENT:
            return PIPELEX_AGENT_COMMANDS
        case UsageStatsSurface.API | UsageStatsSurface.PYTHON:
            return frozenset({OTHER_COMMAND})


def _is_machine_read_surface(*, surface: UsageStatsSurface) -> bool:
    match surface:
        case UsageStatsSurface.PIPELEX_AGENT:
            return True
        case UsageStatsSurface.PIPELEX | UsageStatsSurface.API | UsageStatsSurface.PYTHON:
            return False


def resolve_invocation(*, root: TyperGroup, args: Sequence[str], surface: UsageStatsSurface) -> CliInvocation:
    """Find the command an invocation runs by walking its arguments down the command tree, reading no argument's value.

    The command is its path of names in the tree, aliases and a group's default routing resolved, `other` when the schema
    does not list it (or no command has that name), and `None` when nothing is counted: help, the version, no command at
    all, or the statistics group. The only values read are the formats the errors will be written in, the program's
    `--error-format` and the command's own options, so a notice is never printed ahead of a JSON problem.
    """
    not_counted = CliInvocation(command=None, is_statistics_group=False, is_machine_read=False)
    help_names = {"--help"}
    current: CliCommand = root
    path: list[str] = []
    # The program's own `--error-format`, given before the command, which the command's errors follow unless it has its own.
    root_error_format: str | None = None
    index_arg = 0
    while isinstance(current, TyperGroup):
        if isinstance(current, RoutesToDefaultCommand):
            default_name = current.default_command_for(args=args[index_arg:])
            default_command = current.commands.get(default_name) if default_name is not None else None
            if default_name is not None and default_command is not None:
                # The group routes the arguments to its default command, whose path is what ran: no argument is consumed.
                path.append(default_name)
                current = cast("CliCommand", default_command)
                continue
        if index_arg >= len(args):
            # A group with no command under it: its help, or a usage error, but no command was run.
            return not_counted
        token = args[index_arg]
        if token in help_names or token == "--":
            return not_counted
        if token.startswith("-"):
            param = _find_param(command=current, token=token.split("=", 1)[0])
            if param is not None and isinstance(param, TyperOption) and param.is_eager:
                # `--version` and `-V`: they print and exit before any command runs.
                return not_counted
            consumed = 2 if param is not None and "=" not in token and _takes_value(param=param) else 1
            if param is not None and _ERROR_FORMAT_OPTION in param.opts:
                root_error_format = _option_value(args=args[index_arg : index_arg + consumed], option=_ERROR_FORMAT_OPTION)
            index_arg += consumed
            continue
        if not path and token == STATISTICS_GROUP_NAME:
            return CliInvocation(command=None, is_statistics_group=True, is_machine_read=False)
        subcommand = current.commands.get(token)
        if subcommand is None:
            # An unknown command is refused in the program's error format, JSON unless `--error-format` said otherwise.
            is_unknown_machine_read = _is_machine_read_surface(surface=surface) and (root_error_format or _JSON).strip().lower() == _JSON
            return CliInvocation(command=OTHER_COMMAND, is_statistics_group=False, is_machine_read=is_unknown_machine_read)
        path.append(token)
        current = cast("CliCommand", subcommand)
        index_arg += 1

    leaf_args = list(args[index_arg:])
    before_separator = leaf_args[: leaf_args.index("--")] if "--" in leaf_args else leaf_args
    if any(token in help_names for token in before_separator):
        return not_counted
    command_path = " ".join(path)
    command = command_path if command_path in _allowed_commands(surface=surface) else OTHER_COMMAND
    is_machine_read = _is_machine_read_surface(surface=surface) and _errors_are_json(
        command=current, args=leaf_args, root_error_format=root_error_format
    )
    return CliInvocation(command=command, is_statistics_group=False, is_machine_read=is_machine_read)


def outcome_for_exit_code(*, code: object) -> UsageStatsOutcome:
    """A command's outcome by its exit code: 0 succeeded, 130 cancelled by Ctrl-C, anything else failed."""
    if code is None or code == 0:
        return UsageStatsOutcome.SUCCEEDED
    if code == INTERRUPTED_EXIT_CODE:
        return UsageStatsOutcome.CANCELLED
    return UsageStatsOutcome.FAILED


def is_stopped_by_the_person(*, abort: typer.Abort) -> bool:
    """Whether Typer's `Abort` means the person stopped the command: Ctrl-C at a prompt, or a confirmation declined.

    Typer raises it from a prompt interrupted by Ctrl-C and from a `confirm(abort=True)` answered no; it also raises it
    when a prompt finds its input ended, which is a failure, not a choice.
    """
    reason = abort.__cause__ or abort.__context__
    return not isinstance(reason, EOFError)


def outcome_for_exit(*, exit_signal: SystemExit) -> UsageStatsOutcome:
    """A command's outcome by how it exited.

    Typer turns its `Abort` into exit code 1, the code of a failure, from within its handler of the `Abort`, so the
    exit's context still names it: a command the person stopped that way is `cancelled`, as one stopped by Ctrl-C
    anywhere else, exiting 130, is.
    """
    reason = exit_signal.__context__
    if isinstance(reason, typer.Abort) and is_stopped_by_the_person(abort=reason):
        return UsageStatsOutcome.CANCELLED
    return outcome_for_exit_code(code=exit_signal.code)


def run_with_usage_stats(
    *,
    root: TyperGroup,
    args: Sequence[str],
    surface: UsageStatsSurface,
    strip_flags: frozenset[str],
    invoke: Callable[[], ResultT],
) -> ResultT:
    """Run a CLI invocation between its statistics' start and end.

    Args:
        root: The CLI's root group, whose tree the command is found in.
        args: The invocation's arguments, without the program name.
        surface: Which CLI this is.
        strip_flags: Global flags the root group removes wherever they appear, so they are no command's argument.
        invoke: Runs the invocation, as the root group's `main` does, standalone mode included.
    """
    invocation = resolve_invocation(root=root, args=[arg for arg in args if arg not in strip_flags], surface=surface)
    if invocation.command is None:
        return invoke()

    client = configure_usage_stats_for_cli(surface=surface, is_machine_read=invocation.is_machine_read)
    if client is None:
        return invoke()
    started = time.monotonic()
    outcome = UsageStatsOutcome.FAILED
    failure: PipelexError | None = None
    try:
        result = invoke()
        outcome = UsageStatsOutcome.SUCCEEDED
        return result
    except SystemExit as exit_signal:
        outcome = outcome_for_exit(exit_signal=exit_signal)
        raise
    except KeyboardInterrupt:
        outcome = UsageStatsOutcome.CANCELLED
        raise
    except typer.Abort as abort:
        # Outside standalone mode Typer's `Abort` reaches the caller as it is.
        if is_stopped_by_the_person(abort=abort):
            outcome = UsageStatsOutcome.CANCELLED
        raise
    except PipelexError as pipelex_error:
        failure = pipelex_error
        raise
    finally:
        if client.is_enabled:
            _end_command(client=client, command=invocation.command, outcome=outcome, failure=failure, duration_seconds=time.monotonic() - started)


def _end_command(
    *, client: UsageStatsClient, command: str, outcome: UsageStatsOutcome, failure: PipelexError | None, duration_seconds: float
) -> None:
    """Record the command's `command_completed` and deliver what every client of the process holds; nothing here raises.

    It runs while the command's own exit or error is on its way out, which statistics must never replace, and each step
    runs whatever the one before it did.
    """
    try:
        command_error = None
        if outcome.is_failed:
            command_error = usage_stats_error(error=failure) if failure is not None else client.command_error
        init_properties: dict[str, Any] = {}
        if client.command_init_choices is not None and command == INIT_COMMAND:
            init_properties = client.command_init_choices.as_properties()
        client.record(
            event=UsageStatsEvent(
                name=UsageStatsEventName.COMMAND_COMPLETED,
                properties=CommandCompletedProperties(
                    command=command,
                    outcome=outcome,
                    error_code=command_error.code if command_error is not None else None,
                    error_domain=command_error.domain if command_error is not None else None,
                    duration_ms=bounded_duration_ms(seconds=duration_seconds),
                    hosted=True if client.is_command_hosted else None,
                    **init_properties,
                ),
            )
        )
    except Exception as exc:  # ruff: ignore[blind-except]
        # (1) The root of every command of both CLIs: the command's own exit or error is on its way out, and a
        # statistic that cannot be built must never replace it.
        log.debug("The command's usage statistics could not be recorded", fields=error_fields(exc=exc))
    # The process's client may have been replaced while the command ran, never its events: finish both.
    current_client = get_usage_stats_client()
    finishing = [client] if current_client is None or current_client is client else [client, current_client]
    for each_client in finishing:
        try:
            each_client.finish_command()
        except Exception as exc:  # ruff: ignore[blind-except]
            # (1) The root of every command of both CLIs, as above: delivery never replaces the command's exit, and
            # one client's failure never keeps the other's events from leaving.
            log.debug("The command's usage statistics could not be delivered", fields=error_fields(exc=exc))
