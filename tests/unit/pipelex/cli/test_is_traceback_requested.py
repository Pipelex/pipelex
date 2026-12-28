"""Tests for is_traceback_requested(): the flag the root group records at parse time."""

from __future__ import annotations

import pytest

from pipelex.cli.error_handlers import is_traceback_requested, set_traceback_requested


class TestIsTracebackRequested:
    def test_returns_false_when_nothing_was_recorded(self) -> None:
        assert is_traceback_requested() is False

    @pytest.mark.parametrize("value", [True, False])
    def test_reads_the_flag_recorded_at_parse_time(self, value: bool) -> None:
        set_traceback_requested(value=value)
        assert is_traceback_requested() is value
