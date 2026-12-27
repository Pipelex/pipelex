"""Unit tests for the escape_mermaid_label function."""

import pytest

from pipelex.tools.mermaid.mermaid_utils import escape_mermaid_label


class TestEscapeMermaidLabel:
    """Tests for the escape_mermaid_label function."""

    @pytest.mark.parametrize(
        ("label", "expected"),
        [
            pytest.param('Label with "quotes"', "Label with 'quotes'", id="double_quotes_become_single"),
            pytest.param("Label [with] brackets", "Label #91;with#93; brackets", id="brackets_become_entity_codes"),
            pytest.param("Record[]", "Record#91;#93;", id="multiplicity_marker_survives"),
            pytest.param("Record[3]", "Record#91;3#93;", id="counted_multiplicity_marker_survives"),
            pytest.param("simple_label", "simple_label", id="no_escape_needed"),
        ],
    )
    def test_escape_mermaid_label(self, label: str, expected: str) -> None:
        """Square brackets become Mermaid entity codes, which render as the brackets themselves, so `Record[]` never turns into `Record()`."""
        assert escape_mermaid_label(label) == expected
