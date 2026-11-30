"""Tests for verbose output suppression in the agent CLI factory."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

from pipelex.cli.agent_cli.commands.agent_cli_factory import make_pipelex_for_agent_cli
from pipelex.tools.misc.pretty import PrettyPrinter, PrettyPrintMode


class TestAgentCliFactorySuppression:
    """After successful init, the factory should silence pretty-print."""

    @pytest.fixture(autouse=True)
    def _restore_globals(self):
        """Save and restore PrettyPrinter.mode and the process-global logging disable threshold."""
        original_mode = PrettyPrinter.mode
        original_disable = logging.root.manager.disable
        yield
        PrettyPrinter.mode = original_mode
        logging.disable(original_disable)

    def test_sets_silent_pretty_print_mode(self, mocker: MockerFixture) -> None:
        """PrettyPrinter.mode should be SILENT after make_pipelex_for_agent_cli succeeds."""
        mock_pipelex = mocker.MagicMock()
        mocker.patch("pipelex.cli.agent_cli.commands.agent_cli_factory.Pipelex.make", return_value=mock_pipelex)

        make_pipelex_for_agent_cli()

        assert PrettyPrinter.mode is PrettyPrintMode.SILENT
