"""Which project folders the person trusts, so that their `.pipelex/` and their `.env` apply.

A `.pipelex/` can send the person's keys to an endpoint it names, and a `.env` can replace any environment variable, so
pipelex reads neither until the person trusts the folder that directly holds them. Trust is given one folder at a time
and covers that folder alone, not the folders under it: a project cloned inside a trusted one is asked about on its own.

The decision is recorded in `trusted_folders.toml` in the home configuration directory, never in the project. Where nobody
can answer, such as CI or a server, `PIPELEX_TRUSTED_FOLDERS` declares it instead.

`pipelex.system.environment` decides whether to load a project's `.env` with this module while it is first imported, so
it imports nothing of pipelex but the atomic write, which is standard library only.
"""

import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import tomli
import tomlkit

from pipelex.kit.template_copy import write_text_atomically

if TYPE_CHECKING:
    from tomlkit.items import Array

#: The folders whose `.pipelex/` and `.env` apply, PATH-style: absolute paths separated by `os.pathsep`, `~` expanded.
#: Read from the environment the process was started with: `pipelex.system.environment` discards what a `.env` says of it.
TRUSTED_FOLDERS_ENV_KEY = "PIPELEX_TRUSTED_FOLDERS"

#: The file of the home configuration directory that records the folders trusted with `pipelex trust`.
TRUSTED_FOLDERS_FILE_NAME = "trusted_folders.toml"

#: Where a run writes under a project's `.pipelex/` by default (`local_storage_path` and `traces_dir` in `pipelex.toml`).
_RUN_OUTPUT_DIR_NAMES: frozenset[str] = frozenset({"storage", "traces"})

_EXPANDED_IN_WINDOWS_QUOTES: frozenset[str] = frozenset("$`%")

_FOLDERS_KEY = "folders"

_NEW_FILE_TEXT = """\
# The folders whose .pipelex/ and .env pipelex applies. `pipelex trust <folder>` adds one; delete its line to withdraw it.
folders = []
"""


class RecordedTrust(NamedTuple):
    """What `trusted_folders.toml` says."""

    folders: list[Path]
    #: Why the file could not be read, in which case it trusts nothing; `None` when it was read or does not exist.
    problem: str | None


def render_trust_command(*, folders: list[Path]) -> str:
    """The exact command that trusts these folders, quoted for this system's shell.

    On Windows the person may paste it in Command Prompt or in PowerShell. Double quotes hold a path in both, except one
    with a character that either expands inside them: the command then leaves the path for the person to type.
    """
    if os.name != "nt":
        return shlex.join(["pipelex", "trust", *(str(folder) for folder in folders)])
    quoted = ['"<folder>"' if _EXPANDED_IN_WINDOWS_QUOTES.intersection(str(folder)) else f'"{folder}"' for folder in folders]
    return " ".join(["pipelex", "trust", *quoted])


def holds_configuration(*, config_dir: Path) -> bool:
    """Whether a project's `.pipelex` holds anything but what pipelex's own runs write there, so that it is subject to trust.

    A run in a project with no configuration creates the directory for the files it stores and its traces. A link, or a
    directory that cannot be listed, counts as configuration.
    """
    if config_dir.is_symlink():
        return True
    try:
        return any(entry.name not in _RUN_OUTPUT_DIR_NAMES for entry in config_dir.iterdir())
    except OSError:
        return True


def trusted_folders_file_path(*, home_dir: Path) -> Path:
    """Where the decisions are recorded, under the home configuration directory."""
    return home_dir / TRUSTED_FOLDERS_FILE_NAME


def read_recorded_trust(*, home_dir: Path) -> RecordedTrust:
    """The folders recorded as trusted. A file that cannot be read or is malformed trusts nothing, and says why."""
    file_path = trusted_folders_file_path(home_dir=home_dir)
    try:
        document = tomli.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return RecordedTrust(folders=[], problem=None)
    except (OSError, UnicodeDecodeError, tomli.TOMLDecodeError) as exc:
        return RecordedTrust(folders=[], problem=f"{file_path} cannot be read: {exc}")
    entries: Any = document.get(_FOLDERS_KEY, [])
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in cast("list[Any]", entries)):
        return RecordedTrust(folders=[], problem=f"{file_path} is malformed: `{_FOLDERS_KEY}` must be a list of paths")
    return RecordedTrust(folders=[Path(entry) for entry in cast("list[str]", entries)], problem=None)


def _folders_trusted_by_environment() -> list[Path]:
    folders: list[Path] = []
    for entry in os.environ.get(TRUSTED_FOLDERS_ENV_KEY, "").split(os.pathsep):
        if not entry:
            continue
        try:
            folders.append(Path(entry).expanduser())
        except RuntimeError:
            # `~` or `~user` with no home directory to stand for it names no folder.
            continue
    return folders


def _is_same_folder(*, folder: Path, trusted: Path) -> bool:
    """Whether a trusted entry names this resolved folder. A relative entry names none: it would follow the working directory."""
    if not trusted.is_absolute():
        return False
    try:
        resolved = trusted.resolve()
        if resolved == folder:
            return True
        # A file system that ignores case, macOS's by default, keeps the case each path was typed in.
        return str(resolved).casefold() == str(folder).casefold() and resolved.samefile(folder)
    except (OSError, RuntimeError, ValueError):
        # A path that cannot be looked at, a loop of links, which Python before 3.13 raises as RuntimeError, or no path.
        return False


def _is_recorded_folder(*, folder: Path, recorded: Path) -> bool:
    """Whether a recorded entry names this resolved folder.

    An entry was written with its links resolved. One that now goes through a link names another folder than the person
    trusted, so it trusts nothing.
    """
    try:
        return recorded.resolve() == recorded and _is_same_folder(folder=folder, trusted=recorded)
    except (OSError, RuntimeError, ValueError):
        return False


def is_folder_trusted(*, folder: Path, home_dir: Path) -> bool:
    """Whether the person, or the environment the process was started with, trusts this folder.

    Args:
        folder: The folder that directly holds the `.pipelex/` or the `.env`.
        home_dir: The home configuration directory.
    """
    resolved = folder.resolve()
    if any(_is_same_folder(folder=resolved, trusted=trusted) for trusted in _folders_trusted_by_environment()):
        return True
    return any(_is_recorded_folder(folder=resolved, recorded=recorded) for recorded in read_recorded_trust(home_dir=home_dir).folders)


def record_trusted_folder(*, folder: Path, home_dir: Path) -> None:
    """Record that the person trusts this folder, keeping whatever else the file holds. Does nothing when it is recorded.

    Args:
        folder: The folder, recorded by its resolved path.
        home_dir: The home configuration directory, created when it does not exist.

    Raises:
        ValueError: When the file is there and cannot be read or is malformed, which this never overwrites, or when the
            path cannot be written in it.
        OSError: When the file cannot be written.
    """
    resolved = folder.resolve()
    recorded = read_recorded_trust(home_dir=home_dir)
    if recorded.problem is not None:
        raise ValueError(recorded.problem)
    if any(_is_recorded_folder(folder=resolved, recorded=entry) for entry in recorded.folders):
        return
    file_path = trusted_folders_file_path(home_dir=home_dir)
    text = file_path.read_text(encoding="utf-8") if file_path.is_file() else _NEW_FILE_TEXT
    document = tomlkit.parse(text)
    if _FOLDERS_KEY not in document:
        document[_FOLDERS_KEY] = tomlkit.array()
    folders = cast("Array", document[_FOLDERS_KEY])
    folders.append(str(resolved))  # pyright: ignore[reportUnknownMemberType]
    folders.multiline(multiline=True)
    home_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomically(destination=file_path, text=tomlkit.dumps(document))  # pyright: ignore[reportUnknownMemberType]
