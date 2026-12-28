"""What the CLIs do about project trust: print what was ignored, and decide when `init` and `update` may touch a project."""

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import typer
from pydantic import BaseModel

from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.configuration.ignored_project_files import find_ignored_project_files, note_ignored_project_files_reported
from pipelex.system.environment import CONFIG_DIR_NAME
from pipelex.system.folder_trust import holds_configuration, is_folder_trusted, record_trusted_folder, render_trust_command


def print_ignored_project_files() -> None:
    """Print on stderr which project files this command ignores and the command that trusts their folder."""
    ignored = find_ignored_project_files()
    if ignored is None:
        return
    note_ignored_project_files_reported(ignored=ignored)
    typer.echo(ignored.message, err=True)


def trust_command(*, folder: Path) -> str:
    """The exact command that trusts a folder."""
    return render_trust_command(folders=[folder])


def _holds_home_config(*, project_folder: Path) -> bool:
    """Whether the folder's `.pipelex` is the home configuration directory, which `PIPELEX_HOME` may put in a project.

    A link to that directory is not: a command that writes to the project would write to the person's home through it.
    """
    config_dir = project_folder / CONFIG_DIR_NAME
    return not config_dir.is_symlink() and config_dir.resolve() == config_manager.global_config_dir.resolve()


def holds_untrusted_config(*, project_folder: Path) -> bool:
    """Whether a folder already holds a `.pipelex` that the person has not trusted, which a command must not build upon."""
    config_dir = project_folder / CONFIG_DIR_NAME
    if not os.path.lexists(config_dir) or not holds_configuration(config_dir=config_dir) or _holds_home_config(project_folder=project_folder):
        return False
    return not is_folder_trusted(folder=project_folder, home_dir=config_manager.global_config_dir)


class CreatedConfigTrust(BaseModel):
    """What became of the trust in a project folder whose `.pipelex/` an `init` created."""

    #: Why the configuration does not apply yet; `None` when it does.
    untrusted_because: str | None = None


@contextmanager
def trust_created_config(*, project_folder: Path | None) -> Generator[CreatedConfigTrust, None, None]:
    """Trust the project folder in which the body creates a `.pipelex/`, since the person's own `init` wrote it.

    The trust is recorded once the `.pipelex/` is there, and also when the body then fails, so that the person can run
    `init` again. A `.env` the folder already holds was not written by `init`, and it would start to apply with the
    rest: that folder is left for the person to trust by name. So is one whose trust cannot be recorded.

    Args:
        project_folder: The folder that will hold the `.pipelex/`, or `None` for the home configuration.

    Raises:
        FileExistsError: Before the body runs, when the folder holds a `.pipelex` that is not trusted.
    """
    outcome = CreatedConfigTrust()
    home_dir = config_manager.global_config_dir
    if project_folder is None or _holds_home_config(project_folder=project_folder) or is_folder_trusted(folder=project_folder, home_dir=home_dir):
        yield outcome
        return
    if holds_untrusted_config(project_folder=project_folder):
        msg = f"{project_folder} holds a .pipelex that is not trusted"
        raise FileExistsError(msg)
    try:
        yield outcome
    finally:
        if os.path.lexists(project_folder / CONFIG_DIR_NAME):
            if (project_folder / ".env").is_file():
                outcome.untrusted_because = "the folder also holds a .env, which would apply with it and has to be read first"
            else:
                try:
                    record_trusted_folder(folder=project_folder, home_dir=home_dir)
                except (OSError, ValueError) as exc:
                    outcome.untrusted_because = f"the trust in its folder could not be recorded ({exc})"
