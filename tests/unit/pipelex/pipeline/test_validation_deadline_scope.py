import asyncio

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.pipeline.exceptions import ValidationDeadlineError
from pipelex.pipeline.validation_deadline import scoped_validation_deadline, within_validation_deadline


@pytest.mark.asyncio(loop_scope="class")
class TestValidationDeadlineScope:
    async def test_dry_runs_outside_a_validation_have_no_deadline(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.001)

        async with within_validation_deadline():
            await asyncio.sleep(0.01)

    async def test_dry_runs_past_the_deadline_are_refused_with_its_limit(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.01)

        with scoped_validation_deadline(), pytest.raises(ValidationDeadlineError) as exc_info:
            async with within_validation_deadline():
                await asyncio.sleep(5)

        assert exc_info.value.limit_seconds == 0.01
        assert exc_info.value.problem_params() == {"limit": 0.01}

    async def test_a_timeout_of_the_dry_runs_own_is_not_the_deadline(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 60.0)

        with scoped_validation_deadline(), pytest.raises(TimeoutError):
            async with within_validation_deadline():
                await asyncio.wait_for(asyncio.sleep(5), timeout=0.01)

    async def test_a_nested_validation_keeps_the_outer_deadline(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.01)

        with scoped_validation_deadline():
            mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 60.0)
            with scoped_validation_deadline(), pytest.raises(ValidationDeadlineError) as exc_info:
                async with within_validation_deadline():
                    await asyncio.sleep(5)

        assert exc_info.value.limit_seconds == 0.01

    async def test_time_between_the_dry_runs_is_not_counted(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.2)

        with scoped_validation_deadline():
            # A slow load before the dry runs, longer than the whole budget, spends none of it.
            await asyncio.sleep(0.3)
            async with within_validation_deadline():
                await asyncio.sleep(0.01)

    async def test_the_dry_runs_of_one_validation_share_one_budget(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.2)

        with scoped_validation_deadline():
            async with within_validation_deadline():
                await asyncio.sleep(0.15)
            with pytest.raises(ValidationDeadlineError) as exc_info:
                async with within_validation_deadline():
                    await asyncio.sleep(0.15)

        assert exc_info.value.limit_seconds == 0.2
