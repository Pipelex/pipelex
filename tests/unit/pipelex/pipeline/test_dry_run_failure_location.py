from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode
from polyfactory.exceptions import FactoryException
from pydantic import BaseModel, ValidationError
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.core.exceptions import DryRunFailureErrorData
from pipelex.core.pipes.exceptions import PipeRunError
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.errors.unexpected_failure import make_unexpected_failure
from pipelex.pipe_run.exceptions import DryRunError, PipeRouterError
from pipelex.pipeline.bundle_validator import (
    BundleValidator,
    DryRunOutput,
    DryRunStatus,
    _DryRunSweepRouter,  # pyright: ignore[reportPrivateUsage]
    _failing_pipe_recorder,  # pyright: ignore[reportPrivateUsage]
    _FailingPipeRecorder,  # pyright: ignore[reportPrivateUsage]
)
from pipelex.system.pipe_run_mode import PipeRunMode


class _MethodFaultError(PipelexError):
    error_code = CoreCode.METHOD_WIRING_INVALID


class _StorageFaultError(PipelexError):
    error_code = PipelexErrorCode.STORAGE_UNAVAILABLE


class _MockedOutput(BaseModel):
    mock_count: int


def _mock_validation_error() -> ValidationError:
    """The pydantic refusal a mock value meets when it is built into its structure inside a pipe."""
    try:
        _MockedOutput.model_validate({"mock_count": "not a number"})
    except ValidationError as validation_error:
        return validation_error
    msg = "the mock value was expected to be refused"
    raise AssertionError(msg)


def _routed_foreign_failure(*, foreign: Exception) -> PipeRouterError:
    """A foreign exception raised inside a routed pipe, as the router hands it on: located, over the unexpected error standing in for it."""
    routed = PipeRouterError(message="the step failed", run_mode=PipeRunMode.DRY, pipe_code="analyze_topic", output_name=None, pipe_stack=[])
    routed.__cause__ = make_unexpected_failure(error=foreign)
    return routed


class TestDryRunFailureLocation:
    def _make_pipe(self, mocker: MockerFixture, *, pipe_ref: str):
        domain_code, code = pipe_ref.rsplit(".", maxsplit=1)
        pipe = mocker.MagicMock()
        pipe.code = code
        pipe.domain_code = domain_code
        pipe.pipe_ref = pipe_ref
        return pipe

    def _patch_prepare_pipe_job(self, mocker: MockerFixture) -> None:
        """Have ``prepare_pipe_job`` give a plain job carrying the swept pipe, as the real one does.

        Patched bare, the async function would become an ``AsyncMock`` whose job, and the job's pipe, are ``AsyncMock`` too:
        the sweep reads the pipe's ``needed_inputs()`` synchronously to sign its run, and would get a coroutine.
        """

        def _prepare_pipe_job(*, pipe: object, **_kwargs: object) -> object:
            pipe_job = mocker.MagicMock()
            pipe_job.pipe = pipe
            return pipe_job

        mocker.patch("pipelex.pipeline.bundle_validator.prepare_pipe_job", new=mocker.AsyncMock(side_effect=_prepare_pipe_job))

    def test_the_innermost_failing_pipe_is_found_through_the_cause_chain(self, mocker: MockerFixture) -> None:
        """A controller failing because a pipe it ran failed is attributed to that pipe, however it was wrapped."""
        inner_pipe = self._make_pipe(mocker, pipe_ref="board.analyze_topic")
        outer_pipe = self._make_pipe(mocker, pipe_ref="board.run_workshop")
        inner_error = _MethodFaultError("the combine failed")
        outer_error = PipeRouterError(message="the step failed", run_mode=PipeRunMode.DRY, pipe_code="run_workshop", output_name=None, pipe_stack=[])
        outer_error.__cause__ = inner_error

        recorder = _FailingPipeRecorder(tolerated_pipe_refs=frozenset())
        recorder.record(error=inner_error, pipe=inner_pipe)
        recorder.record(error=outer_error, pipe=outer_pipe)

        assert recorder.find_failing_pipe(error=outer_error) is inner_pipe
        assert recorder.find_failing_pipe(error=_MethodFaultError("unrelated")) is None

    def test_a_failure_at_a_pipe_allowed_to_fail_is_noted_at_the_next_pipe_outward(self, mocker: MockerFixture) -> None:
        """However deep the controllers, a tolerated pipe's failure is noted once, at the innermost pipe that may not fail."""
        tolerated_pipe = self._make_pipe(mocker, pipe_ref="board.analyze_topic")
        middle_pipe = self._make_pipe(mocker, pipe_ref="board.run_workshop")
        outer_pipe = self._make_pipe(mocker, pipe_ref="board.host_workshop")
        inner_error = _MethodFaultError("the combine failed")
        middle_error = PipeRouterError(message="the step failed", run_mode=PipeRunMode.DRY, pipe_code="run_workshop", output_name=None, pipe_stack=[])
        middle_error.__cause__ = inner_error

        recorder = _FailingPipeRecorder(tolerated_pipe_refs=frozenset(["board.analyze_topic"]))
        recorder.record(error=inner_error, pipe=tolerated_pipe)
        recorder.record(error=middle_error, pipe=middle_pipe)
        recorder.record(error=middle_error, pipe=outer_pipe)

        assert recorder.find_failing_pipe(error=middle_error) is middle_pipe
        assert recorder.find_failing_pipe(error=inner_error) is None

    @pytest.mark.asyncio
    async def test_the_sweep_router_notes_the_pipe_a_failure_left(self, mocker: MockerFixture) -> None:
        pipe = self._make_pipe(mocker, pipe_ref="board.analyze_topic")
        failure = _MethodFaultError("the combine failed")
        mocker.patch.object(_DryRunSweepRouter, "_run_pipe_job", side_effect=failure)
        pipe_job = mocker.MagicMock()
        pipe_job.pipe = pipe
        recorder = _FailingPipeRecorder(tolerated_pipe_refs=frozenset())
        token = _failing_pipe_recorder.set(recorder)
        try:
            # The router locates every failure of its pipe as a PipeRouterError chained to it.
            with pytest.raises(PipeRouterError) as raised:
                await _DryRunSweepRouter().run(pipe_job)
        finally:
            _failing_pipe_recorder.reset(token)

        assert raised.value.__cause__ is failure
        assert recorder.find_failing_pipe(error=raised.value) is pipe

    @pytest.mark.builds_problems_without_required_params(
        reason="raises failures built with a message alone, to check that the sweep reads their code's sentence"
    )
    @pytest.mark.parametrize(
        ("error", "expected_code", "expected_text", "own_text"),
        [
            (
                _MethodFaultError("branch 'ideas' is plural").with_params(variable_path="ideas", finding="a list fed to a single field"),
                CoreCode.METHOD_WIRING_INVALID,
                "Pipe 'analyze_topic' reads 'ideas' in a shape its wiring does not give it (a list fed to a single field).",
                "branch 'ideas' is plural",
            ),
            (
                _StorageFaultError("bucket s3://internal-bucket refused the write"),
                PipelexErrorCode.STORAGE_UNAVAILABLE,
                error_code_spec(PipelexErrorCode.STORAGE_UNAVAILABLE).title,
                "s3://internal-bucket",
            ),
            (
                PipeRunError(message="expression rendered nothing", run_mode=PipeRunMode.DRY, pipe_code="route"),
                CoreCode.RUNTIME_UNEXPECTED,
                error_code_spec(CoreCode.RUNTIME_UNEXPECTED).detail,
                "expression rendered nothing",
            ),
            (
                FactoryException("polyfactory internals"),
                CoreCode.METHOD_MOCK_UNSATISFIABLE,
                "The dry run could not generate mock data for this pipe",
                "polyfactory internals",
            ),
            (
                _routed_foreign_failure(foreign=FactoryException("polyfactory internals")),
                CoreCode.METHOD_MOCK_UNSATISFIABLE,
                "The dry run could not generate mock data for this pipe",
                "the step failed",
            ),
            (
                _routed_foreign_failure(foreign=_mock_validation_error()),
                CoreCode.METHOD_MOCK_UNSATISFIABLE,
                "The dry run could not generate mock data for this pipe",
                "the step failed",
            ),
        ],
        ids=["method_fault", "config_fault", "uncoded", "foreign", "foreign_factory_in_routed_pipe", "foreign_validation_in_routed_pipe"],
    )
    @pytest.mark.asyncio
    async def test_a_failure_reads_its_code_s_sentence_never_its_own_text(
        self, mocker: MockerFixture, error: Exception, expected_code: str, expected_text: str, own_text: str
    ) -> None:
        """The failure's message is the sentence its code renders for a caller; its own text is the operator's error message."""
        mocker.patch("pipelex.pipeline.bundle_validator.get_telemetry_manager")
        mocker.patch("pipelex.pipeline.bundle_validator.get_config").return_value.inference.dry_run.allowed_to_fail_pipes = ["board.analyze_topic"]
        self._patch_prepare_pipe_job(mocker)
        pipe_run = mocker.MagicMock()
        pipe_run.run = mocker.AsyncMock(side_effect=error)
        mocker.patch("pipelex.pipeline.bundle_validator.PipeRun", return_value=pipe_run)
        pipe = self._make_pipe(mocker, pipe_ref="board.analyze_topic")
        pipe.is_signature = False

        results = await BundleValidator().validate_pipes([pipe], library_id="lib-1")

        failure = results["board.analyze_topic"].failure
        assert failure is not None
        assert (failure.pipe_code, failure.domain_code) == ("analyze_topic", "board")
        assert failure.code == expected_code, failure
        assert failure.message == f"Pipe 'analyze_topic' failed its dry run: {expected_text}"
        assert own_text not in failure.message
        error_message = results["board.analyze_topic"].error_message
        assert error_message is not None
        assert own_text in error_message

    def test_a_failure_reached_through_a_controller_is_kept_once_its_own_preferred(self) -> None:
        inner_failure_via_outer = DryRunFailureErrorData(
            pipe_code="analyze_topic", domain_code="board", message="via the sequence", code=CoreCode.METHOD_WIRING_INVALID
        )
        inner_failure_own = DryRunFailureErrorData(
            pipe_code="analyze_topic", domain_code="board", message="its own", code=CoreCode.METHOD_WIRING_INVALID
        )
        other_failure = DryRunFailureErrorData(pipe_code="publish", domain_code="board", message="publish failed", code=CoreCode.RUNTIME_UNEXPECTED)
        unexpected_failures = {
            "board.run_workshop": DryRunOutput(
                pipe_code="run_workshop", pipe_ref="board.run_workshop", status=DryRunStatus.FAILURE, failure=inner_failure_via_outer
            ),
            "board.publish": DryRunOutput(pipe_code="publish", pipe_ref="board.publish", status=DryRunStatus.FAILURE, failure=other_failure),
            "board.analyze_topic": DryRunOutput(
                pipe_code="analyze_topic", pipe_ref="board.analyze_topic", status=DryRunStatus.FAILURE, failure=inner_failure_own
            ),
        }

        failures = BundleValidator._located_failures(  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            unexpected_failures=unexpected_failures
        )

        assert failures == [inner_failure_own, other_failure]

    @pytest.mark.builds_problems_without_required_params(
        reason="raises failures of a test class with a message alone, to check where the sweep locates them"
    )
    @pytest.mark.asyncio
    async def test_a_failure_met_at_a_pipe_allowed_to_fail_stays_on_the_swept_pipe(self, mocker: MockerFixture) -> None:
        """The tolerated pipe is not the failure: the swept pipe that failed because of it is."""
        mocker.patch("pipelex.pipeline.bundle_validator.get_telemetry_manager")
        mocker.patch("pipelex.pipeline.bundle_validator.get_config").return_value.inference.dry_run.allowed_to_fail_pipes = ["board.analyze_topic"]
        self._patch_prepare_pipe_job(mocker)
        inner_pipe = self._make_pipe(mocker, pipe_ref="board.analyze_topic")
        failure = _MethodFaultError("the combine failed")

        def _fail_inside_the_inner_pipe(_pipe_job: object) -> None:
            recorder = _failing_pipe_recorder.get()
            assert recorder is not None
            recorder.record(error=failure, pipe=inner_pipe)
            raise failure

        pipe_run = mocker.MagicMock()
        pipe_run.run = mocker.AsyncMock(side_effect=_fail_inside_the_inner_pipe)
        mocker.patch("pipelex.pipeline.bundle_validator.PipeRun", return_value=pipe_run)
        outer_pipe = self._make_pipe(mocker, pipe_ref="board.run_workshop")
        outer_pipe.is_signature = False

        with pytest.raises(DryRunError) as exc_info:
            await BundleValidator().validate_pipes([outer_pipe], library_id="lib-1")

        (located_failure,) = exc_info.value.failures
        assert (located_failure.pipe_code, located_failure.domain_code) == ("run_workshop", "board")

    @pytest.mark.builds_problems_without_required_params(
        reason="raises a failure of a test class with a message alone, to check the source it is given"
    )
    @pytest.mark.asyncio
    async def test_a_source_the_library_manager_gives_as_a_path_is_kept_as_text(self, mocker: MockerFixture) -> None:
        """Injected managers written against the previous protocol may still return ``Path``."""
        mocker.patch("pipelex.pipeline.bundle_validator.get_telemetry_manager")
        mocker.patch("pipelex.pipeline.bundle_validator.get_config").return_value.inference.dry_run.allowed_to_fail_pipes = ["board.analyze_topic"]
        self._patch_prepare_pipe_job(mocker)
        mocker.patch("pipelex.pipeline.bundle_validator.get_library_manager").return_value.get_pipe_source.return_value = Path("board.mthds")
        pipe_run = mocker.MagicMock()
        pipe_run.run = mocker.AsyncMock(side_effect=_MethodFaultError("the combine failed"))
        mocker.patch("pipelex.pipeline.bundle_validator.PipeRun", return_value=pipe_run)
        pipe = self._make_pipe(mocker, pipe_ref="board.analyze_topic")
        pipe.is_signature = False

        results = await BundleValidator().validate_pipes([pipe], library_id="lib-1")

        failure = results["board.analyze_topic"].failure
        assert failure is not None
        assert failure.source == "board.mthds"
