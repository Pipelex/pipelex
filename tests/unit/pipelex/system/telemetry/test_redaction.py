"""Unit tests for telemetry redaction."""

import pytest
from pytest_mock import MockerFixture

from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract


class TestIsCapturePipeCodesEnabled:
    """Tests for TelemetryManagerAbstract.is_capture_pipe_codes_enabled."""

    def test_returns_false_when_no_telemetry_manager(self) -> None:
        """Test that it returns False when no telemetry manager is configured."""
        TelemetryManagerAbstract.clear_instance()

        result = TelemetryManagerAbstract.is_capture_pipe_codes_enabled()

        assert result is False

    @pytest.mark.parametrize("is_enabled", [True, False])
    def test_returns_the_property_value(self, mocker: MockerFixture, is_enabled: bool) -> None:
        """Test that it returns the instance's capture_pipe_codes_enabled property, whichever its value."""
        mock_instance = mocker.MagicMock()
        mock_instance.capture_pipe_codes_enabled = is_enabled

        mocker.patch.object(
            TelemetryManagerAbstract,
            "get_instance",
            return_value=mock_instance,
        )

        result = TelemetryManagerAbstract.is_capture_pipe_codes_enabled()

        assert result is is_enabled
