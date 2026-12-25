"""Integration tests for building merged agent documentation."""

import pytest

from pipelex.kit.index_loader import load_index
from pipelex.kit.single_file_agent_rules import build_merged_rules


class TestMergedRules:
    """Test building merged agent documentation."""

    @pytest.mark.parametrize("agent_set", [pytest.param(None, id="default_set"), "all"])
    def test_build_merged_rules(self, agent_set: str | None):
        """Test building merged rules with the default set and with a specific one."""
        idx = load_index()

        merged = build_merged_rules(kit_index=idx, agent_set=agent_set)
        assert merged is not None
        assert len(merged) > 0
        assert merged.endswith("\n")
        assert "##" in merged, "Expected demoted headings in merged content"

    def test_build_merged_rules_invalid_set(self):
        """Test building merged rules with invalid set name."""
        idx = load_index()

        with pytest.raises(ValueError, match="Agent set 'nonexistent' not found"):
            build_merged_rules(kit_index=idx, agent_set="nonexistent")
