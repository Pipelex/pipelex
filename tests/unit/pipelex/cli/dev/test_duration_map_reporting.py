"""Unit tests for the refresh's change accounting — what the command reports it did to the file."""

from __future__ import annotations

import pytest

from pipelex.cli.dev_cli.commands.duration_map import count_changes


class TestDurationMapReporting:
    @pytest.mark.parametrize(
        ("previous", "stabilized", "added", "rewritten"),
        [
            # The two figures are disjoint: an entry with no previous value was not *re*-written.
            # Counting a new id as rewritten too made a first-ever refresh report the whole map twice.
            pytest.param({}, {"a.py::t": 1.0, "b.py::t": 2.0}, 2, 0, id="new-entry"),
            pytest.param({"a.py::t": 1.0}, {"a.py::t": 9.0}, 0, 1, id="moved-entry"),
            # A value kept by `stabilize` produces no diff line, so it must show up in neither figure.
            pytest.param({"a.py::t": 1.0}, {"a.py::t": 1.0}, 0, 0, id="unchanged-entry"),
            pytest.param(
                {"kept.py::t": 1.0, "moved.py::t": 1.0, "gone.py::t": 1.0},
                {"kept.py::t": 1.0, "moved.py::t": 9.0, "fresh.py::t": 2.0},
                1,
                1,
                id="mixed-refresh",
            ),
        ],
    )
    def test_counts_a_refresh_the_way_the_diff_reads(
        self, previous: dict[str, float], stabilized: dict[str, float], added: int, rewritten: int
    ) -> None:
        assert count_changes(previous=previous, stabilized=stabilized) == (added, rewritten)
