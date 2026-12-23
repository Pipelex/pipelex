"""The coverage sweep end to end: how many dry runs a validation makes, and that it reaches the old sweep's verdict.

The fixtures beside this file are invented methods, each built to exercise one shape of the sweep: nested controllers,
a pipe run on the same inputs and on different ones beside a pipe nothing runs, a library with no main pipe, and a loop
through a condition. Each test counts the pipe runs of one fixture's validation.
"""

from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.core.stuffs.repeated_values import RepeatedValuesLimits, repeated_values_limits_slot
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipeline.bundle_validator import DryRunStatus
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.pipeline.validation_report import PipelexValidationReport
from pipelex.validation_error_types import ValidationCoverageErrorType
from tests.integration.pipelex.cases import ValidationDetailBundles

_FIXTURES_DIR = Path(__file__).parent
_TESTS_DIR = Path(__file__).parents[4]


def _fixture(name: str) -> str:
    return (_FIXTURES_DIR / name).read_text(encoding="utf-8")


def _count_pipe_runs(mocker: MockerFixture) -> Any:
    """Spy on every pipe run, routed or not: each one goes through ``PipeAbstract.run_pipe``."""
    return mocker.spy(PipeAbstract, "run_pipe")


def _runs_by_pipe_ref(run_pipe_spy: Any) -> Counter[str]:
    return Counter(call.args[0].pipe_ref for call in run_pipe_spy.call_args_list)


def _unused_pipe_codes(report: PipelexValidationReport) -> list[str | None]:
    return [warning.pipe_code for warning in report.warnings if warning.error_type == ValidationCoverageErrorType.UNUSED_PIPE]


def _statuses(report: PipelexValidationReport) -> dict[str, DryRunStatus]:
    return {entry["pipe_ref"]: entry["status"] for entry in report.validated_pipes}


@pytest.mark.asyncio(loop_scope="class")
class TestValidationCoverageCounts:
    async def test_nested_controllers_run_once_in_the_main_pipe_s_pass(self, mocker: MockerFixture) -> None:
        """Every pipe of the method is reached by the main pipe, so its one traced pass is the whole sweep.

        The batch runs its branch on each of the two mocked tickets, and the condition runs every outcome on each: those
        pipes run twice, once per node of the graph. No pipe runs again as its own root.
        """
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_controllers.mthds")])

        assert report.graph_spec is not None
        assert _unused_pipe_codes(report) == []
        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        per_branch_pipes = {
            "route_ticket",
            "answer_billing_ticket",
            "answer_bug_ticket",
            "reproduce_bug",
            "answer_with_reproduction",
            "answer_other_ticket",
        }
        expected_runs = Counter({pipe_ref: 2 if pipe_ref.split(".")[1] in per_branch_pipes else 1 for pipe_ref in _statuses(report)})
        assert _runs_by_pipe_ref(run_pipe_spy) == expected_runs
        assert run_pipe_spy.call_count == 23

    async def test_a_pipe_reused_on_the_same_inputs_is_not_run_again_and_an_unused_pipe_not_at_all(self, mocker: MockerFixture) -> None:
        """The main pipe runs ``polish_text`` twice on a text and once on a summary; its own root takes the text's verdict."""
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_reuse.mthds")])

        assert _runs_by_pipe_ref(run_pipe_spy) == Counter(
            {
                "coverage_reuse.write_newsletter": 1,
                "coverage_reuse.polish_text": 3,
                "coverage_reuse.polish_summary": 1,
                "coverage_reuse.summarize_news": 1,
            }
        )
        assert _unused_pipe_codes(report) == ["archive_newsletter"]
        assert _statuses(report) == {
            "coverage_reuse.write_newsletter": DryRunStatus.SUCCESS,
            "coverage_reuse.polish_text": DryRunStatus.SUCCESS,
            "coverage_reuse.summarize_news": DryRunStatus.SUCCESS,
            "coverage_reuse.polish_summary": DryRunStatus.SUCCESS,
            "coverage_reuse.archive_newsletter": DryRunStatus.SKIPPED,
        }

    async def test_a_graph_target_naming_the_main_pipe_takes_the_sweep_s_graph(self, mocker: MockerFixture) -> None:
        """A host naming the entry pipe it settled, by its bare code here, gets the graph without a second dry run."""
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_reuse.mthds")], graph_pipe_code="write_newsletter")

        assert report.graph_spec is not None
        assert run_pipe_spy.call_count == 6

    async def test_a_library_with_no_main_pipe_keeps_every_pipe_a_root_with_reuse(self, mocker: MockerFixture) -> None:
        """Without a main pipe every pipe is validated, callers first, and a pipe a caller ran is not run again."""
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_library.mthds")])

        assert report.graph_spec is None
        assert _unused_pipe_codes(report) == []
        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        assert _runs_by_pipe_ref(run_pipe_spy) == Counter(
            {
                "coverage_library.translate_then_shorten": 1,
                "coverage_library.translate_then_title": 1,
                "coverage_library.translate_text": 2,
                "coverage_library.shorten_translation": 1,
                "coverage_library.title_translation": 1,
            }
        )

    async def test_a_step_the_main_pipe_proved_is_not_dry_run_again_on_a_shorter_mocked_list(self, mocker: MockerFixture) -> None:
        """The main pipe feeds the step three findings and the step reads the third: the main pass proves it valid.

        Its own dry run would mock two findings and fail on the third index, a list the method never gives it, so it is
        not dry-run again as its own root.
        """
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_list_index.mthds")])

        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        assert set(_runs_by_pipe_ref(run_pipe_spy).values()) == {1}

    async def test_a_step_reading_a_nested_list_the_main_pipe_proved_is_not_dry_run_again(self, mocker: MockerFixture) -> None:
        """The main pipe builds a report of three findings and the step reads the third: the main pass proves it valid."""
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_nested_index.mthds")])

        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        assert set(_runs_by_pipe_ref(run_pipe_spy).values()) == {1}

    async def test_a_parallel_over_a_list_the_main_pipe_ran_is_not_dry_run_again_as_a_root(self, mocker: MockerFixture) -> None:
        """The main pipe runs the parallel on three findings, its own dry run would mock two: no controller is run again.

        The shape of the Atlas drafts, whose parallel was once dry-run again as a root with its whole subtree because its
        mocked list differed in length from the one the main pass gave it.
        """
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_parallel_list.mthds")])

        assert report.graph_spec is not None
        assert _unused_pipe_codes(report) == []
        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        assert _runs_by_pipe_ref(run_pipe_spy) == Counter(dict.fromkeys(_statuses(report), 1))

    async def test_a_failing_main_pipe_is_dry_run_once(self, mocker: MockerFixture) -> None:
        """A main pipe whose traced dry run fails for an ordinary reason keeps that verdict: it is not run again untraced."""
        run_pipe_spy = _count_pipe_runs(mocker)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[ValidationDetailBundles.NESTED_PARALLEL_MISMATCH])

        assert [failure.pipe_code for failure in exc_info.value.dry_run_failures] == ["analyze_topic"]
        assert _runs_by_pipe_ref(run_pipe_spy)["idea_board.run_workshop"] == 1

    async def test_several_main_pipes_are_validated_as_a_library(self) -> None:
        """A second bundle's main pipe is a method of its own: its broken step fails the validation, in either order."""
        broken_method = ValidationDetailBundles.NESTED_PARALLEL_MISMATCH
        for mthds_contents in ([_fixture("coverage_reuse.mthds"), broken_method], [broken_method, _fixture("coverage_reuse.mthds")]):
            with pytest.raises(ValidateBundleError) as exc_info:
                await validate_bundles_in_process(mthds_contents=mthds_contents)
            assert [failure.pipe_code for failure in exc_info.value.dry_run_failures] == ["analyze_topic"]

    async def test_a_failure_only_the_graph_meets_leaves_the_method_valid_without_a_graph(self, mocker: MockerFixture) -> None:
        """Values the graph records past the run's limits fail the traced run, not the method: it is run again untraced."""
        run_pipe_spy = _count_pipe_runs(mocker)
        # The graph of the batch's two branches records more repeated values than this, the run's own values fewer.
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=RepeatedValuesLimits(max_values=50, max_characters=100_000_000))

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_graph_values.mthds")])

        assert report.graph_spec is None
        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        assert _runs_by_pipe_ref(run_pipe_spy)["coverage_graph_values.quad_each_note"] == 2

    async def test_a_loop_through_a_condition_with_an_exit_is_dry_run_once(self, mocker: MockerFixture) -> None:
        """The condition's default outcome runs the sequence it is a step of: the dry run follows that loop once.

        The sequence is entered twice, as the main pipe and as the condition's loop back to it, which stops there without
        dry-running the sequence's steps again. Every other pipe of the loop runs once.
        """
        run_pipe_spy = _count_pipe_runs(mocker)

        report = await validate_bundles_in_process(mthds_contents=[_fixture("coverage_loop.mthds")])

        assert _unused_pipe_codes(report) == []
        assert set(_statuses(report).values()) == {DryRunStatus.SUCCESS}
        assert _runs_by_pipe_ref(run_pipe_spy) == Counter(
            {
                "coverage_loop.proofread": 2,
                "coverage_loop.correct_draft": 1,
                "coverage_loop.decide_next_pass": 1,
                "coverage_loop.keep_draft": 1,
            }
        )
