"""What the tests of fetching a method on a miss share."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture


@pytest.fixture(name="isolated_methods_dirs")
def isolated_methods_dirs_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    """Point the global and project methods directories at empty tmp locations, and return the global one."""
    global_dir = tmp_path / "global-methods"
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", global_dir)
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    return global_dir
