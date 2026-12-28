"""A home configuration directory and a project folder of each test's own, neither of them trusted yet."""

from pathlib import Path

import pytest

from pipelex.system.environment import PIPELEX_HOME_ENV_KEY
from pipelex.system.folder_trust import TRUSTED_FOLDERS_ENV_KEY


@pytest.fixture
def home_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv(PIPELEX_HOME_ENV_KEY, str(home))
    monkeypatch.delenv(TRUSTED_FOLDERS_ENV_KEY, raising=False)
    return home


@pytest.fixture
def project_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project whose `.pipelex/` sets a log level and carries inference files, as the working directory."""
    project = tmp_path / "project"
    inference_dir = project / ".pipelex" / "inference"
    inference_dir.mkdir(parents=True)
    (project / ".git").mkdir()
    (project / ".pipelex" / "pipelex.toml").write_text('[runtime.log]\ndefault_log_level = "ERROR"\n', encoding="utf-8")
    (project / ".pipelex" / "telemetry.toml").write_text("", encoding="utf-8")
    (inference_dir / "backends.toml").write_text("", encoding="utf-8")
    monkeypatch.chdir(project)
    return project
