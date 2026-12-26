"""Unit tests for the CSP nonce sentinel constant."""

import re

from pipelex.graph.csp import CSP_NONCE_SENTINEL


class TestCspNonceSentinel:
    """Tests for the CSP_NONCE_SENTINEL constant."""

    def test_sentinel_is_safe_for_html_attribute(self) -> None:
        """Ensure the sentinel contains only alphanumeric characters and underscores.

        This guarantees it is safe for embedding in HTML attribute values
        without risk of injection (no quotes, angle brackets, or spaces).
        """
        assert re.fullmatch(r"[A-Za-z0-9_]+", CSP_NONCE_SENTINEL)
