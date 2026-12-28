"""Says which project files were ignored because their folder is not trusted, and the command that trusts it."""

import shlex
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from pipelex import log
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.environment import get_ignored_dotenv
from pipelex.system.folder_trust import TRUSTED_FOLDERS_ENV_KEY, read_recorded_trust
from pipelex.tools.log.log_fields import USER_ACTION_FIELD


class IgnoredProjectFiles(BaseModel):
    """A project's `.env` and `.pipelex/` that this process left unread, because the person has not trusted their folder."""

    model_config = ConfigDict(frozen=True)

    paths: tuple[Path, ...]
    #: Why the record of the trusted folders could not be read, when that is so: it then trusts nothing.
    trust_record_problem: str | None

    @property
    def folders(self) -> list[Path]:
        """The folders to trust, each once."""
        return list(dict.fromkeys(path.parent for path in self.paths))

    @property
    def trust_command(self) -> str:
        """The exact command that trusts them."""
        return shlex.join(["pipelex", "trust", *(str(folder) for folder in self.folders)])

    @property
    def remedy(self) -> str:
        """What the person does to have them applied."""
        sentences = [
            f"If you trust what is there, run: {self.trust_command}",
            f"(where nobody can answer, such as CI, set the {TRUSTED_FOLDERS_ENV_KEY} environment variable to the folder's absolute path)",
        ]
        if self.trust_record_problem is not None:
            sentences.insert(0, f"The record of the folders you trust is not usable: {self.trust_record_problem}. Repair it first.")
        return " ".join(sentences)

    @property
    def message(self) -> str:
        """The whole notice, in plain text."""
        reason = "their folder is not trusted" if len(self.paths) > 1 else "its folder is not trusted"
        if len(self.folders) > 1:
            reason = "their folders are not trusted"
        return f"Pipelex ignored {' and '.join(str(path) for path in self.paths)}: {reason}. {self.remedy}"


#: What this process already said, so a notice a CLI printed is not logged again by the boot it runs.
_reported: set[IgnoredProjectFiles] = set()


def find_ignored_project_files() -> IgnoredProjectFiles | None:
    """What this process ignores of the project around the working directory, or `None` when it ignores nothing."""
    ignored_config_dir: Path | None
    try:
        ignored_config_dir = config_manager.ignored_project_config_dir
    except OSError:
        # The project cannot be looked for, such as from a deleted working directory: a command that needs it says so.
        ignored_config_dir = None
    paths = tuple(path for path in (ignored_config_dir, get_ignored_dotenv()) if path is not None)
    if not paths:
        return None
    return IgnoredProjectFiles(
        paths=paths,
        trust_record_problem=read_recorded_trust(home_dir=config_manager.global_config_dir).problem,
    )


def note_ignored_project_files_reported(*, ignored: IgnoredProjectFiles) -> None:
    """Record that the person was told, so that nothing later in this process says it again."""
    _reported.add(ignored)


def log_ignored_project_files() -> None:
    """Log what was ignored, once in a process: what a boot says when no CLI has said it already."""
    ignored = find_ignored_project_files()
    if ignored is None or ignored in _reported:
        return
    note_ignored_project_files_reported(ignored=ignored)
    log.warning(
        "Project configuration ignored because its folder is not trusted",
        fields={"ignored_paths": [str(path) for path in ignored.paths], USER_ACTION_FIELD: ignored.remedy},
    )
