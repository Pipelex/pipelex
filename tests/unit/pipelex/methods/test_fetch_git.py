import base64
import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import]
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexConfigError
from pipelex.methods.fetch_git import METHOD_FETCH_TOKENS_ENV_VAR, isolated_git_environment, method_fetch_tokens
from pipelex.methods.fetching import clone_default_branch
from pipelex.methods.repository_clone import RepositoryClone

_ACME_URL = "https://github.com/acme/methods.git"
_OTHER_URL = "https://github.com/someone-else/methods.git"
_ACME_TOKEN = "acme-token-value"


def _extra_headers(environment: dict[str, str]) -> dict[str, str]:
    """The `http.<url>.extraHeader` settings the environment gives git, by key."""
    headers: dict[str, str] = {}
    for index in range(int(environment["GIT_CONFIG_COUNT"])):
        key = environment[f"GIT_CONFIG_KEY_{index}"]
        if key.endswith(".extraHeader"):
            headers[key] = environment[f"GIT_CONFIG_VALUE_{index}"]
    return headers


class TestFetchGit:
    def test_the_environment_reads_none_of_the_user_git_setup(self, mocker: MockerFixture):
        mocker.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": "/home/runner/.gitconfig",
                "GIT_ASKPASS": "/usr/bin/helper",
                "SSH_ASKPASS": "/usr/bin/helper",
                "XDG_CONFIG_HOME": "/home/runner/.config",
                "LANG": "C.UTF-8",
            },
        )
        os.environ.pop(METHOD_FETCH_TOKENS_ENV_VAR, None)

        environment = isolated_git_environment(clone_url=_ACME_URL)

        assert environment["GIT_CONFIG_GLOBAL"] == os.devnull
        assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
        assert environment["GIT_TERMINAL_PROMPT"] == "0"
        assert environment["GIT_ASKPASS"] == ""
        assert environment["HOME"] == os.devnull
        assert environment["XDG_CONFIG_HOME"] == os.devnull
        assert "SSH_ASKPASS" not in environment
        assert environment["LANG"] == "C.UTF-8"
        assert environment["GIT_CONFIG_COUNT"] == "1"
        assert (environment["GIT_CONFIG_KEY_0"], environment["GIT_CONFIG_VALUE_0"]) == ("credential.helper", "")
        assert _extra_headers(environment) == {}

    @pytest.mark.parametrize("clone_url", [_ACME_URL, "https://github.com/ACME/methods.git"])
    def test_a_named_owner_gets_its_own_token(self, mocker: MockerFixture, clone_url: str):
        mocker.patch.dict(os.environ, {METHOD_FETCH_TOKENS_ENV_VAR: json.dumps({"Acme": _ACME_TOKEN})})
        owner = clone_url.split("/")[3]

        environment = isolated_git_environment(clone_url=clone_url)

        expected = base64.b64encode(f"x-access-token:{_ACME_TOKEN}".encode()).decode("ascii")
        assert _extra_headers(environment) == {f"http.https://github.com/{owner}/.extraHeader": f"Authorization: Basic {expected}"}
        assert _ACME_TOKEN not in json.dumps([value for key, value in environment.items() if key != METHOD_FETCH_TOKENS_ENV_VAR])

    @pytest.mark.parametrize("clone_url", [_OTHER_URL, "https://gitlab.com/acme/methods.git", "http://github.com/acme/methods.git", None])
    def test_no_token_reaches_another_repository(self, mocker: MockerFixture, clone_url: str | None):
        mocker.patch.dict(os.environ, {METHOD_FETCH_TOKENS_ENV_VAR: json.dumps({"acme": _ACME_TOKEN})})

        environment = isolated_git_environment(clone_url=clone_url)

        assert _extra_headers(environment) == {}

    @pytest.mark.parametrize(
        "setting",
        [
            "not json",
            json.dumps(["acme", _ACME_TOKEN]),
            json.dumps({"acme/methods": _ACME_TOKEN}),
            json.dumps({"acme": ""}),
            json.dumps({"acme": f"{_ACME_TOKEN}\nX-Other: value"}),
            json.dumps({"acme": 42}),
            '{"acme": "acme-token-value", "ACME": "acme-token-value"}',
        ],
    )
    def test_a_malformed_tokens_setting_is_refused_without_naming_a_token(self, mocker: MockerFixture, setting: str):
        mocker.patch.dict(os.environ, {METHOD_FETCH_TOKENS_ENV_VAR: setting})

        with pytest.raises(PipelexConfigError) as refused:
            method_fetch_tokens()

        assert METHOD_FETCH_TOKENS_ENV_VAR in str(refused.value)
        assert _ACME_TOKEN not in str(refused.value)
        assert refused.value.__cause__ is None

    def test_an_unset_tokens_setting_names_no_token(self, mocker: MockerFixture):
        mocker.patch.dict(os.environ, {METHOD_FETCH_TOKENS_ENV_VAR: ""})

        assert method_fetch_tokens() == {}

    def test_a_clone_follows_none_of_the_user_url_rewrites(self, tmp_path: Path, mocker: MockerFixture):
        origin = tmp_path / "origin"
        origin.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=origin, check=True)  # ruff: ignore[start-process-with-partial-path]
        subprocess.run(
            ["git", "-c", "user.email=test@example.com", "-c", "user.name=test", "commit", "-q", "--allow-empty", "-m", "seed"],  # ruff: ignore[start-process-with-partial-path]
            cwd=origin,
            check=True,
        )
        clone_url = f"file://{origin}"
        user_config = tmp_path / "user.gitconfig"
        user_config.write_text(f'[url "file://{tmp_path}/elsewhere/"]\n\tinsteadOf = {clone_url}\n', encoding="utf-8")
        mocker.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(user_config)})

        clone_default_branch(repository=RepositoryClone(clone_url=clone_url, clone_dir=tmp_path / "clone", timeout_seconds=60))

        assert (tmp_path / "clone" / ".git").is_dir()
