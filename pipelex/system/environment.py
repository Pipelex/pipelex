import os
from pathlib import Path
from typing import NamedTuple

from dotenv import dotenv_values, load_dotenv

from pipelex import log
from pipelex.system.exceptions import EnvVarNotFoundError
from pipelex.system.folder_trust import TRUSTED_FOLDERS_ENV_KEY, is_folder_trusted
from pipelex.tools.misc.placeholder import value_is_placeholder

# The name of a configuration directory, in the user's home directory and in a project
CONFIG_DIR_NAME = ".pipelex"

# Environment variable relocating the home configuration directory, which is ~/.pipelex otherwise
PIPELEX_HOME_ENV_KEY = "PIPELEX_HOME"

# Environment variable for specifying library directories (PATH-style, colon-separated on Unix, semicolon on Windows)
PIPELEXPATH_ENV_KEY = "PIPELEXPATH"


def get_pipelex_home_dir() -> Path:
    """The home configuration directory: `PIPELEX_HOME` when it is set and not empty, else `~/.pipelex`.

    This is the one place that locates it. The `.env` loaded below asks, and so does
    `ConfigLoader.global_config_dir`, through which every other reader goes, so the variable moves
    the configuration layers, the inference files and their overrides, the first-boot copy of the
    kit, `pipelex init` and `pipelex doctor` with `--global`, and `pipelex migrate` together.

    The variable names the directory itself, the equivalent of `~/.pipelex`, not its parent. `~` is
    expanded and a relative value resolves against the working directory.
    """
    configured_home = os.environ.get(PIPELEX_HOME_ENV_KEY)
    if not configured_home:
        return Path.home() / CONFIG_DIR_NAME
    return Path(configured_home).expanduser().resolve()


class _DotenvLoad(NamedTuple):
    """What loading the `.env` files did."""

    #: Each variable whose value now differs from the one the process was started with, a variable it did not hold
    #: included, mapped to the file that set the value it holds: the last of the two to name it. No value is kept.
    setters: dict[str, Path]
    #: The working directory's `.env` when it was left unread because its folder is not trusted.
    ignored: Path | None


def _load_dotenv_files() -> _DotenvLoad:
    """Load the home `.env`, then the working directory's, which wins, when the person trusts that folder.

    A `.env` in a folder the person has not trusted (`pipelex.system.folder_trust`) is not read at all.

    `PIPELEX_HOME` and `PIPELEX_TRUSTED_FOLDERS` are read from the process environment only: whatever either file says
    about them is discarded. The home `.env` is found through the first, so a `.env` that set it would leave the process
    reading its configuration from one directory and its credentials from another, and a `.env` that set the second would
    be a project declaring trust. A relative `PIPELEX_HOME` is pinned to the absolute path it resolves to at import, so
    that a later change of directory, or a subprocess started from elsewhere, finds the same home directory as this load did.
    """
    home_dir = get_pipelex_home_dir()
    process_only_values = {key: os.environ.get(key) for key in (PIPELEX_HOME_ENV_KEY, TRUSTED_FOLDERS_ENV_KEY)}
    configured_home = process_only_values[PIPELEX_HOME_ENV_KEY]
    if configured_home and not Path(configured_home).is_absolute():
        process_only_values[PIPELEX_HOME_ENV_KEY] = str(home_dir)

    home_env_path = home_dir / ".env"
    env_paths = [home_env_path]
    ignored: Path | None = None
    if Path(".env").is_file():
        working_dir = Path.cwd()
        working_env_path = working_dir / ".env"
        # From the home configuration directory itself, the working directory's `.env` is the home one.
        if working_env_path.resolve() != home_env_path.resolve():
            # Decided before any file is loaded, on the environment the process was started with.
            if is_folder_trusted(folder=working_dir, home_dir=home_dir):
                env_paths.append(working_env_path)
            else:
                ignored = working_env_path

    process_environment = dict(os.environ)
    setters: dict[str, Path] = {}
    for env_path in env_paths:
        if not env_path.is_file():
            continue
        # `load_dotenv` sets every variable the file gives a value, so these are the ones it sets, but for those read from
        # the process alone, whose values are restored below: a relative home comes back absolute, which no file set.
        setters.update(
            {key: env_path.resolve() for key, value in dotenv_values(env_path).items() if value is not None and key not in process_only_values}
        )
        load_dotenv(dotenv_path=str(env_path), override=True)

    for key, value in process_only_values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    return _DotenvLoad(
        setters={key: env_path for key, env_path in setters.items() if os.environ.get(key) != process_environment.get(key)},
        ignored=ignored,
    )


# What the `.env` files changed when this module was first imported (`get_dotenv_source`, `get_ignored_dotenv`).
_DOTENV_LOAD = _load_dotenv_files()


def get_ignored_dotenv() -> Path | None:
    """The `.env` left unread when pipelex was first imported, because the person had not trusted its folder, or `None`."""
    return _DOTENV_LOAD.ignored


def get_dotenv_source(*, env_var: str) -> Path | None:
    """The `.env` file whose value of `env_var` replaced the process environment's when pipelex was first imported.

    The runtime loads the home `.env` and then, in a trusted folder, the working directory's over the environment it was
    started with, so a key saved in either wins over the one a caller exported. A caller that must use exactly what it was handed,
    a test acting as a given account above all, asks here whether that happened.

    Args:
        env_var: The variable's name.

    Returns:
        The absolute path of the file that set the variable's current value, when a `.env` set it to a value the
        process environment did not hold, as when the process did not hold the variable at all; `None` when the
        variable holds what the process was started with. A later change to the environment is not tracked.
    """
    return _DOTENV_LOAD.setters.get(env_var)


def get_required_env(key: str) -> str:
    value = os.getenv(key)
    if not value:
        msg = f"Environment variable '{key}' is required but not set"
        raise EnvVarNotFoundError(msg).with_params(variable=key, source="env")
    return value


def get_optional_env(key: str) -> str | None:
    return os.getenv(key)


def is_env_var_set(key: str) -> bool:
    return os.getenv(key) is not None


def all_env_vars_are_set(keys: list[str]) -> bool:
    return all(is_env_var_set(each_key) for each_key in keys)


def any_env_var_is_placeholder(keys: list[str]) -> bool:
    for each_key in keys:
        env_value = os.getenv(each_key)
        if value_is_placeholder(env_value):
            return True
    return False


def set_env(key: str, value: str) -> None:
    os.environ[key] = value


def get_positive_int_env(*, env_var: str, default: int) -> int:
    """The positive integer an environment variable holds, or ``default`` when it holds none.

    An unset or empty variable gives the default silently. A value that is not a positive integer gives it with a
    warning, which names the variable and the default and never the value, whatever the environment holds there.
    The one reader of an env-tunable size or count, for the library's ceilings and the API server's limits alike.
    """
    raw = get_optional_env(env_var)
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        parsed = 0
    if parsed <= 0:
        log.warning(
            "An environment variable holding no positive integer was ignored for its default",
            fields={"env_var": env_var, "default_value": default},
        )
        return default
    return parsed


def is_env_var_truthy(key: str) -> bool:
    """Return True if the env var is set and not a falsy sentinel ("false" or "0")."""
    value = get_optional_env(key)
    return (value is not None) and (value.lower() not in {"false", "0"})


def get_pipelexpath_dirs() -> list[Path] | None:
    """Get library directories from PIPELEXPATH environment variable.

    PIPELEXPATH uses PATH-style syntax: colon-separated on Unix, semicolon-separated on Windows.

    Returns:
        List of Path objects for each directory in PIPELEXPATH, or None if not set.
    """
    pipelexpath = get_optional_env(PIPELEXPATH_ENV_KEY)
    if pipelexpath is None:
        return None
    return [Path(path_str) for path_str in pipelexpath.split(os.pathsep) if path_str]
