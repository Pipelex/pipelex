import pytest
from pytest_mock import MockerFixture

from pipelex.system.job_metadata import RunMetadata
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract


def _run_metadata(*, capture_pipe_codes: bool | None) -> RunMetadata:
    return RunMetadata(
        user_id="user-42",
        pipeline_run_id="run-1",
        storage_scope="tenant/run-1",
        read_scope=None,
        capture_pipe_codes=capture_pipe_codes,
    )


class TestCapturePipeCodesForRun:
    @pytest.mark.parametrize(
        ("deployment_captures", "capture_pipe_codes", "expected"),
        [
            (False, None, False),
            (True, None, True),
            (False, True, True),
            (True, False, False),
        ],
    )
    def test_the_runs_setting_wins_and_the_deployments_stands_without_one(
        self, mocker: MockerFixture, deployment_captures: bool, capture_pipe_codes: bool | None, expected: bool
    ) -> None:
        mocker.patch.object(TelemetryManagerAbstract, "is_capture_pipe_codes_enabled", return_value=deployment_captures)
        mocker.patch.object(TelemetryManagerAbstract, "is_capture_output_class_name_enabled", return_value=deployment_captures)
        run_metadata = _run_metadata(capture_pipe_codes=capture_pipe_codes)

        assert TelemetryManagerAbstract.is_capture_pipe_codes_enabled_for_run(run_metadata=run_metadata) is expected
        assert TelemetryManagerAbstract.is_capture_output_class_name_enabled_for_run(run_metadata=run_metadata) is expected
