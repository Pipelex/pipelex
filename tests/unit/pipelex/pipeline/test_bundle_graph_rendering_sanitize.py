"""Unit tests for the bundle graph output-filename sanitizer."""

from __future__ import annotations

import pytest

from pipelex.pipeline.bundle_graph_rendering import (
    _sanitize_graph_name,  # pyright: ignore[reportPrivateUsage]
)


class TestSanitizeGraphName:
    """Tests for the _sanitize_graph_name helper that prevents path traversal."""

    @pytest.mark.parametrize(
        ("graph_name", "expected"),
        [
            pytest.param("dry_run.html", "dry_run.html", id="plain"),
            pytest.param("../../etc/passwd", "passwd", id="traversal"),
            pytest.param("/var/data/evil.html", "evil.html", id="absolute"),
            pytest.param("subdir/graph.html", "graph.html", id="subdirectory"),
            pytest.param("", "graph.html", id="empty_returns_default"),
        ],
    )
    def test_a_name_is_reduced_to_its_filename(self, graph_name: str, expected: str) -> None:
        assert _sanitize_graph_name(graph_name) == expected
