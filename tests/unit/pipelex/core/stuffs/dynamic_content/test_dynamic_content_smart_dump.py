from tests.unit.pipelex.core.stuffs.dynamic_content.cases import SampleDynamicContent


class TestDynamicContentSmartDump:
    """Tests for DynamicContent.smart_dump() method."""

    def test_smart_dump_different_values(self):
        """Verify smart_dump handles different values correctly."""
        content = SampleDynamicContent(name="Different", value=999)
        result = content.smart_dump()
        assert result == {"name": "Different", "value": 999}
        assert isinstance(result, dict)
