"""The path a command writes to when the caller names none, kept inside the folder it is a default of."""

from pathlib import Path

import typer


def default_output_path_or_exit(*, base_dir: Path, relative_path: Path, command: str, exit_code: int = 1) -> Path:
    """The default output path of a command, refused when a symbolic link takes it out of the folder it is a default of.

    A method's folder, or a project cloned from someone else, may hold a link where a default file goes, such as
    `inputs.json` or `results`, and writing through it would replace a file elsewhere on this machine that nobody named.
    A link staying inside the folder is followed, and so is the folder itself when it is reached through one. A path the
    caller gives with `--output` never comes here: it is written as given.

    Args:
        base_dir: The folder the default belongs to: the method's, the bundle file's, or the working directory.
        relative_path: The default path inside that folder.
        command: The human command name (e.g. ``"build inputs"``), which the refusal names.
        exit_code: The exit code the command gives its refusals.

    Returns:
        `base_dir / relative_path`, spelled from `base_dir` as given.

    Raises:
        typer.Exit: If the path leads out of the folder.
    """
    output_path = base_dir / relative_path
    try:
        resolved_path = output_path.resolve()
        is_inside = resolved_path.is_relative_to(base_dir.resolve())
    except (OSError, RuntimeError) as exc:
        # Python 3.11 and 3.12 raise a RuntimeError for links that lead back to themselves.
        typer.secho(f"Failed to {command}: the default output path '{output_path}' cannot be resolved: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(exit_code) from exc
    if not is_inside:
        typer.secho(
            f"Failed to {command}: the default output path '{output_path}' leads out of its folder through a symbolic link, to '{resolved_path}'. "
            "Remove the link, or name the file to write with --output.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(exit_code)
    return output_path
