"""`pipelex trust`: record that the person trusts a project folder, so that its `.pipelex/` and `.env` apply."""

from pathlib import Path

import typer
from rich.markup import escape

from pipelex.runtime_hub import get_console
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.environment import CONFIG_DIR_NAME
from pipelex.system.folder_trust import record_trusted_folder, trusted_folders_file_path


def trust_cmd(*, folders: list[Path]) -> None:
    """Record each folder as trusted in the home configuration directory.

    Args:
        folders: The folders that directly hold a `.pipelex/` or a `.env`. Each must be an existing directory.

    Raises:
        typer.Exit: With code 1 when a folder is not a directory, or when the decision could not be recorded.
    """
    console = get_console()
    for folder in folders:
        if not folder.is_dir():
            typer.echo(f"{folder} is not a directory. Nothing was recorded.", err=True)
            raise typer.Exit(1)
    home_dir = config_manager.global_config_dir
    for folder in folders:
        resolved = folder.resolve()
        try:
            record_trusted_folder(folder=resolved, home_dir=home_dir)
        except (OSError, ValueError) as exc:
            typer.echo(f"{resolved} could not be recorded as trusted: {exc}", err=True)
            raise typer.Exit(1) from exc
        held = [CONFIG_DIR_NAME] if (resolved / CONFIG_DIR_NAME).is_dir() else []
        if (resolved / ".env").is_file():
            held.append(".env")
        applies: str
        match held:
            case []:
                applies = "a .pipelex/ or a .env created there will apply"
            case [name]:
                applies = f"its {name} now applies"
            case _:
                applies = f"its {' and '.join(held)} now apply"
        console.print(f"[green]✓[/green] Trusted {escape(str(resolved))}: {applies}.", soft_wrap=True)
    console.print(f"[dim]Recorded in {escape(str(trusted_folders_file_path(home_dir=home_dir)))}[/dim]", soft_wrap=True)
