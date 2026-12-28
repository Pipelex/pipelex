"""What the CLIs do about project trust: print what was ignored, and decide when `init` and `update` may touch a project."""

import os
import shlex
from pathlib import Path

import typer

from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.configuration.ignored_project_files import find_ignored_project_files, note_ignored_project_files_reported
from pipelex.system.environment import CONFIG_DIR_NAME
from pipelex.system.folder_trust import is_folder_trusted, record_trusted_folder


def print_ignored_project_files() -> None:
    """Print on stderr which project files this command ignores and the command that trusts their folder."""
    ignored = find_ignored_project_files()
    if ignored is None:
        return
    note_ignored_project_files_reported(ignored=ignored)
    typer.echo(ignored.message, err=True)


def trust_command(*, folder: Path) -> str:
    """The exact command that trusts a folder."""
    return shlex.join(["pipelex", "trust", str(folder)])


def _holds_home_config(*, project_folder: Path) -> bool:
    """Whether the folder's `.pipelex` is the home configuration directory, which `PIPELEX_HOME` may put in a project."""
    return (project_folder / CONFIG_DIR_NAME).resolve() == config_manager.global_config_dir.resolve()


def holds_untrusted_config(*, project_folder: Path) -> bool:
    """Whether a folder already holds a `.pipelex` that the person has not trusted, which a command must not build upon."""
    if not os.path.lexists(project_folder / CONFIG_DIR_NAME) or _holds_home_config(project_folder=project_folder):
        return False
    return not is_folder_trusted(folder=project_folder, home_dir=config_manager.global_config_dir)


def trust_folder_being_initialized(*, project_folder: Path) -> bool:
    """Record trust in a project folder whose `.pipelex/` is about to be created by the person's own `init`.

    Creating the configuration there is what trusts it, so this is called once the person confirmed and before anything
    is written. A `.env` the folder already holds was not written by `init`, and it would start to apply with the
    rest: that folder is left for the person to trust by name.

    Args:
        project_folder: The folder that will hold the `.pipelex/`, in which `holds_untrusted_config` found none.

    Returns:
        Whether the folder is trusted now.

    Raises:
        OSError: When the decision cannot be written.
        ValueError: When the record of the trusted folders is malformed.
    """
    home_dir = config_manager.global_config_dir
    if _holds_home_config(project_folder=project_folder) or is_folder_trusted(folder=project_folder, home_dir=home_dir):
        return True
    if os.path.lexists(project_folder / ".env"):
        return False
    record_trusted_folder(folder=project_folder, home_dir=home_dir)
    return True
