"""The environment of every git command a method fetch runs: none of the git configuration or credentials of its user.

A method fetch, by `method_ref` on the API server or on a miss while a library loads, runs git against the repository an
address names, an address the method or the request wrote. Left to itself, git reads the system's and the user's
configuration, asks the credential helpers they name for a password, reads `~/.netrc`, falls back on an askpass program
or a terminal prompt, and lets its environment variables rewrite any of that. A fetch uses none of it: every git
command it runs gets the environment :func:`isolated_git_environment` builds, which reads no system or global
configuration and no `GIT_*` variable of the process, names no credential helper and no askpass program, and turns
terminal prompts off. A fetch so reaches the public repositories, and the repositories of the GitHub owners the
operator names a token for in `PIPELEX_METHOD_FETCH_TOKENS`, with that owner's token alone.

`PIPELEX_METHOD_FETCH_TOKENS` holds a JSON object mapping a GitHub owner, a user or an organization, to the token git
sends for that owner's repositories, `{"acme": "github_pat_..."}`. Owners are matched without regard to case, as GitHub
matches them. The token rides the environment of the git command, as an HTTP header git sends to
`https://github.com/<owner>/` alone, never its arguments, so it does not appear in the process list.
"""

import base64
import json
import os
import re
from urllib.parse import urlsplit

from pipelex.base_exceptions import PipelexConfigError
from pipelex.system.environment import get_optional_env

METHOD_FETCH_TOKENS_ENV_VAR = "PIPELEX_METHOD_FETCH_TOKENS"

_GITHUB_HOST = "github.com"
# A GitHub user or organization name: letters, digits and hyphens, at most 39 characters, starting with a letter or a
# digit. The check keeps a configured owner, written into a configuration key, from being anything but a name.
_GITHUB_OWNER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
# The characters a token may not hold: it is written into an HTTP header.
_TOKEN_FORBIDDEN_CHARACTERS = frozenset("\r\n\0")
# The username GitHub reads beside a token sent over basic authentication.
_TOKEN_USERNAME = "x-access-token"
# Variables of the process git, or the ssh it may run, reads to ask for a credential, besides the `GIT_*` ones.
_STRIPPED_VARIABLES = frozenset({"SSH_ASKPASS", "SSH_ASKPASS_REQUIRE"})
_GIT_VARIABLE_PREFIX = "GIT_"


def _refuse_tokens_setting(*, reason: str) -> PipelexConfigError:
    msg = f"{METHOD_FETCH_TOKENS_ENV_VAR} must be a JSON object mapping GitHub owners to tokens: {reason}"
    return PipelexConfigError(msg, surface="environment", setting=METHOD_FETCH_TOKENS_ENV_VAR)


def method_fetch_tokens() -> dict[str, str]:
    """The tokens the operator names for the repositories of GitHub owners, keyed by the owner in lower case.

    Read from `PIPELEX_METHOD_FETCH_TOKENS` at each call; empty when it is unset or empty. No message names a token.

    Raises:
        PipelexConfigError: The variable is not a JSON object mapping owner names to non-empty tokens, or names an owner
            twice.
    """
    raw = get_optional_env(METHOD_FETCH_TOKENS_ENV_VAR)
    if not raw:
        return {}
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError:
        # Not chained: the decode error holds the variable's text, tokens included.
        raise _refuse_tokens_setting(reason="it is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise _refuse_tokens_setting(reason="it is not a JSON object")
    tokens: dict[str, str] = {}
    for owner, token in parsed.items():  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(owner, str) or not _GITHUB_OWNER_PATTERN.fullmatch(owner):
            raise _refuse_tokens_setting(reason="one of its keys is not a GitHub user or organization name")
        if not isinstance(token, str) or not token or any(character in _TOKEN_FORBIDDEN_CHARACTERS for character in token):
            raise _refuse_tokens_setting(reason=f"the token of '{owner}' is not a non-empty string on one line")
        owner_key = owner.casefold()
        if owner_key in tokens:
            raise _refuse_tokens_setting(reason=f"it names the owner '{owner}' twice")
        tokens[owner_key] = token
    return tokens


def _github_owner_of(*, clone_url: str) -> str | None:
    """The owner of the GitHub repository an `https://github.com/<owner>/<repository>` URL names, else `None`."""
    parts = urlsplit(clone_url)
    if parts.scheme != "https" or parts.netloc != _GITHUB_HOST:
        return None
    segments = parts.path.split("/")
    # `/<owner>/<repository>` splits into an empty first segment, the owner and the rest.
    if len(segments) < 3 or not _GITHUB_OWNER_PATTERN.fullmatch(segments[1]):
        return None
    return segments[1]


def isolated_git_environment(*, clone_url: str | None) -> dict[str, str]:
    """The environment a git command of a method fetch runs with, isolated from the git configuration of its user.

    The process's environment without its `GIT_*` and askpass variables, with no system or global configuration (and
    no home directory for git or curl to find a `.netrc` in), no credential helper, no askpass program and no terminal
    prompt. When `clone_url` names a repository of a GitHub owner `PIPELEX_METHOD_FETCH_TOKENS` holds a token for, git
    sends that token to that owner's repositories, and to nothing else.

    Args:
        clone_url: The URL of the repository the command reaches over the network, or `None` for a command that reads
            a local clone.

    Raises:
        PipelexConfigError: `PIPELEX_METHOD_FETCH_TOKENS` is malformed.
    """
    environment = {
        name: value for name, value in os.environ.items() if not name.upper().startswith(_GIT_VARIABLE_PREFIX) and name not in _STRIPPED_VARIABLES
    }
    # An empty `credential.helper` clears every helper a configuration git still reads, the clone's own, may name.
    config: list[tuple[str, str]] = [("credential.helper", "")]
    owner = _github_owner_of(clone_url=clone_url) if clone_url is not None else None
    if owner is not None:
        token = method_fetch_tokens().get(owner.casefold())
        if token is not None:
            credentials = base64.b64encode(f"{_TOKEN_USERNAME}:{token}".encode()).decode("ascii")
            config.append((f"http.https://{_GITHUB_HOST}/{owner}/.extraHeader", f"Authorization: Basic {credentials}"))
    environment.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            # Set and empty: git then runs no askpass program, neither `core.askpass` nor `SSH_ASKPASS`.
            "GIT_ASKPASS": "",
            # curl, which git fetches over HTTP with, reads `.netrc` in the home directory: there is none here.
            "HOME": os.devnull,
            # A git older than `GIT_CONFIG_GLOBAL` reads its global configuration in here as well as in the home directory.
            "XDG_CONFIG_HOME": os.devnull,
            "GIT_CONFIG_COUNT": str(len(config)),
        }
    )
    for index, (key, value) in enumerate(config):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    return environment
