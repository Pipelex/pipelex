"""Shared fixtures for the CLI integration tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from rich.console import Console

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.fixture
def console(mocker: MockerFixture) -> Console:
    """A recording console patched into the error handlers, so the panel can be read back."""
    recorded_console = Console(width=200, record=True, color_system=None)
    mocker.patch("pipelex.cli.error_handlers.get_error_console", return_value=recorded_console)
    return recorded_console
