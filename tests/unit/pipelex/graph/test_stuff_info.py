"""Unit tests for the StuffInfo model."""

import pytest

from pipelex.graph.graph_analysis import StuffInfo
from pipelex.graph.graphspec import IOData


class TestStuffInfo:
    """Tests for the StuffInfo model."""

    @pytest.mark.parametrize(
        ("concept", "data"),
        [
            pytest.param("Text", "string content", id="string"),
            pytest.param("Object", {"key": "value", "nested": {"inner": 123}}, id="dict"),
            pytest.param("List", ["item1", "item2", "item3"], id="list"),
            pytest.param("Text", None, id="none"),
        ],
    )
    def test_stuff_info_with_data(self, concept: str, data: IOData | None) -> None:
        """Test StuffInfo with each shape of data."""
        info = StuffInfo(name="output", concept=concept, data=data)
        assert info.name == "output"
        assert info.concept == concept
        assert info.data == data

    def test_stuff_info_optional_fields(self) -> None:
        """Test StuffInfo with only required fields."""
        info = StuffInfo(name="output")
        assert info.name == "output"
        assert info.concept is None
        assert info.data is None
