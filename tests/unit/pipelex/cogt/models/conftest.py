from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pipelex.kit.paths import get_kit_configs_dir
from pipelex.system.configuration.config_loader import INFERENCE_DIR_NAME
from pipelex.system.environment import CONFIG_DIR_NAME

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.fixture
def global_inference_dir(tmp_path: Path, mocker: MockerFixture) -> Path:
    """A faked home carrying the kit's inference tree, and a project root with no `.pipelex/` to shadow it.

    `Path.home` and `Path.cwd` are what the global `config_manager` derives its tiers from on
    every call, so patching them is enough to point the real singleton at this tree.
    """
    fake_home = tmp_path / "home"
    inference_dir = fake_home / CONFIG_DIR_NAME / INFERENCE_DIR_NAME
    shutil.copytree(Path(str(get_kit_configs_dir())) / INFERENCE_DIR_NAME, inference_dir)
    project_root = tmp_path / "project"
    (project_root / ".git").mkdir(parents=True)
    mocker.patch.object(Path, "home", return_value=fake_home)
    mocker.patch.object(Path, "cwd", return_value=project_root)
    return inference_dir
