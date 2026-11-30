"""Tests for is_traceback_requested().

Verifies that the function honors the parse-time flag (set via set_traceback_requested)
and, as a fallback, the --traceback flag carried on an explicitly-pushed Click context.
"""

from __future__ import annotations

import click
import pytest

from pipelex.cli.error_handlers import is_traceback_requested, set_traceback_requested


class TestIsTracebackRequested:
    """Unit tests for is_traceback_requested()."""

    def test_returns_true_from_parse_time_flag_without_click_context(self) -> None:
        """Regression: the flag recorded at parse time is honored with NO active Click
        context. typer >= 0.26 / click >= 8.4 do not push a global context during
        subcommand dispatch, which silently disabled --traceback when the flag was read
        through click.get_current_context().
        """
        set_traceback_requested(value=True)
        assert is_traceback_requested() is True

    def test_returns_false_when_no_click_context(self) -> None:
        """Outside a Click context and with no parse-time flag, should return False."""
        assert is_traceback_requested() is False

    @pytest.mark.parametrize(
        ("obj", "expected"),
        [
            pytest.param({}, False, id="flag_not_set"),
            pytest.param({"traceback": True}, True, id="flag_set"),
            pytest.param({"traceback": False}, False, id="flag_explicitly_false"),
        ],
    )
    def test_reads_the_flag_from_the_click_context(self, obj: dict[str, bool], expected: bool) -> None:
        """The answer is ctx.obj['traceback'], and False when ctx.obj has no 'traceback' key."""
        ctx = click.Context(click.Command("test"), obj=obj)
        with ctx:
            assert is_traceback_requested() is expected
