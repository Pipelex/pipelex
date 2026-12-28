"""The working directory's `.env` is loaded at import only in a trusted folder, and no `.env` can declare the trust.

These cases run in a subprocess: the file is loaded once, when `pipelex.system.environment` is first imported.
"""

import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path
from typing import Any

import pytest

from pipelex.system.environment import PIPELEX_HOME_ENV_KEY
from pipelex.system.folder_trust import TRUSTED_FOLDERS_ENV_KEY, record_trusted_folder

SENTINEL = "PIPELEX_FOLDER_TRUST_TEST_SENTINEL"
SUBPROCESS_TIMEOUT_SECONDS = 120

_IMPORT_SCRIPT = f"""
import json
import os

from pipelex.system.environment import get_ignored_dotenv

ignored = get_ignored_dotenv()
print(json.dumps({{
    "sentinel": os.environ.get("{SENTINEL}"),
    "trusted": os.environ.get("{TRUSTED_FOLDERS_ENV_KEY}"),
    "ignored": str(ignored) if ignored else None,
}}))
"""


def _import_report(*, home_dir: Path, working_dir: Path, trusted: str | None = None) -> dict[str, Any]:
    env = {name: value for name, value in os.environ.items() if name not in {SENTINEL, TRUSTED_FOLDERS_ENV_KEY}}
    env[PIPELEX_HOME_ENV_KEY] = str(home_dir)
    if trusted is not None:
        env[TRUSTED_FOLDERS_ENV_KEY] = trusted
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, "-c", _IMPORT_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        env=env,
        cwd=working_dir,
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    report: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return report


class TestDotenvTrustAtImport:
    @pytest.fixture
    def env_path(self, project_dir: Path) -> Path:
        env_path = project_dir / ".env"
        env_path.write_text(f"{SENTINEL}=from-the-project\n{TRUSTED_FOLDERS_ENV_KEY}={project_dir}\n", encoding="utf-8")
        return env_path

    def test_an_untrusted_file_is_left_unread_whatever_it_declares(self, home_dir: Path, env_path: Path) -> None:
        report = _import_report(home_dir=home_dir, working_dir=env_path.parent)

        assert report == {"sentinel": None, "trusted": None, "ignored": str(env_path)}

    def test_the_home_file_cannot_declare_trust_either(self, home_dir: Path, env_path: Path) -> None:
        home_dir.mkdir()
        (home_dir / ".env").write_text(f"{TRUSTED_FOLDERS_ENV_KEY}={env_path.parent}\n", encoding="utf-8")

        report = _import_report(home_dir=home_dir, working_dir=env_path.parent)

        assert report == {"sentinel": None, "trusted": None, "ignored": str(env_path)}

    def test_a_recorded_folder_s_file_is_loaded(self, home_dir: Path, env_path: Path) -> None:
        record_trusted_folder(folder=env_path.parent, home_dir=home_dir)

        report = _import_report(home_dir=home_dir, working_dir=env_path.parent)

        assert report == {"sentinel": "from-the-project", "trusted": None, "ignored": None}

    def test_the_process_environment_declares_trust(self, home_dir: Path, env_path: Path) -> None:
        report = _import_report(home_dir=home_dir, working_dir=env_path.parent, trusted=str(env_path.parent))

        assert report == {"sentinel": "from-the-project", "trusted": str(env_path.parent), "ignored": None}

    def test_the_home_file_is_loaded_from_its_own_directory(self, home_dir: Path) -> None:
        home_dir.mkdir()
        (home_dir / ".env").write_text(f"{SENTINEL}=from-the-home\n", encoding="utf-8")

        report = _import_report(home_dir=home_dir, working_dir=home_dir)

        assert report == {"sentinel": "from-the-home", "trusted": None, "ignored": None}
