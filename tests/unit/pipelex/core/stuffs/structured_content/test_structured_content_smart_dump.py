from typing import Any

import pytest

from tests.unit.pipelex.core.stuffs.structured_content.cases import SampleStructuredContent, StructuredContentCases


class TestStructuredContentSmartDump:
    """Tests for StructuredContent.smart_dump() method."""

    @pytest.mark.parametrize(
        ("optional_fields", "expected"),
        [
            # The optional field is left unset, not set to None, and must still be dumped
            pytest.param({}, StructuredContentCases.EXPECTED_SMART_DUMP_MINIMAL, id="minimal"),
            pytest.param({"description": StructuredContentCases.SAMPLE_DESCRIPTION}, StructuredContentCases.EXPECTED_SMART_DUMP_FULL, id="full"),
        ],
    )
    def test_smart_dump_returns_dict(self, optional_fields: dict[str, Any], expected: dict[str, Any]):
        """Verify smart_dump returns a dict with all fields, None included for the optional ones left out."""
        content = SampleStructuredContent(name=StructuredContentCases.SAMPLE_NAME, value=StructuredContentCases.SAMPLE_VALUE, **optional_fields)
        result = content.smart_dump()
        assert result == expected
        assert isinstance(result, dict)
