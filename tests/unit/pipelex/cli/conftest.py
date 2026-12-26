"""Shared fixtures for agent CLI unit tests."""

from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING

import pytest

from pipelex.cli.agent_cli.commands.agent_output import start_agent_cli_error_format
from pipelex.cli.error_handlers import set_traceback_requested
from pipelex.hosted.client_factory import PIPELEX_API_KEY_ENV_KEY, PIPELEX_BASE_URL_ENV_KEY
from pipelex.tools.log.log import log

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def reset_traceback_requested() -> Iterator[None]:
    """Keep the --traceback ContextVar from leaking between cli/ tests.

    ``PipelexCLI.make_context`` (and tests that call ``set_traceback_requested``) set
    this flag; without a reset a leaked ``True`` would make a sibling test's "no flag"
    assertion order-dependent.
    """
    set_traceback_requested(value=False)
    yield
    set_traceback_requested(value=False)


@pytest.fixture(autouse=True)
def reset_agent_cli_error_format() -> Iterator[None]:
    """Keep the error-format ContextVars, the program's and the active one, from leaking between cli/ tests.

    Tests such as ``test_agent_output.py`` set the ContextVar to MARKDOWN; without this
    reset, a leaked MARKDOWN format would make a sibling test's JSON-format assertion
    order-dependent, anywhere under ``cli/``.
    """
    start_agent_cli_error_format()
    yield
    start_agent_cli_error_format()


@pytest.fixture(autouse=True)
def restore_logging_cutoff() -> Iterator[None]:
    """Keep the agent CLI's process-global ``logging.disable`` cutoff from leaking out of cli/ tests.

    A test that runs ``pipelex-agent`` in-process, through its app callback, ``make_pipelex_for_agent_cli`` or the
    doctor, arms ``silence_logging_for_agent_cli``, which raises ``logging.root.manager.disable`` to ``sys.maxsize``
    for the whole process. A real agent CLI process exits right after, but a test session goes on, so without this
    restore every log-capture test that runs later, in any directory, would see no record at all.
    """
    original_disable = logging.root.manager.disable
    yield
    logging.disable(original_disable)


@pytest.fixture
def tty_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make stdin look like a TTY so parse_cli_inputs skips the stdin fallback."""
    mock_stdin = io.StringIO("")
    mock_stdin.isatty = lambda: True  # type: ignore[assignment]
    monkeypatch.setattr("sys.stdin", mock_stdin)


@pytest.fixture
def hosted_env(monkeypatch: pytest.MonkeyPatch, tty_stdin: None) -> None:  # ruff: ignore[unused-function-argument] - the stdin it puts in place
    """Set a Pipelex API key and leave the default base URL, with a TTY stdin, for a run on the hosted runner."""
    monkeypatch.setenv(PIPELEX_API_KEY_ENV_KEY, "plx_sk_test_not_a_secret")
    monkeypatch.delenv(PIPELEX_BASE_URL_ENV_KEY, raising=False)


@pytest.fixture
def released_log() -> Iterator[None]:
    """The process-wide facade, released before and after, since the doctor command works on it and not on a fresh instance."""
    log.reset()
    try:
        yield
    finally:
        log.reset()
