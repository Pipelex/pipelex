"""The coverage sweep against the sweep it replaced, over every ``.mthds`` of the test tree.

Each method is validated with the sweep as it was before the coverage sweep (each pipe its own root, no reuse, the graph
from a second dry run) and with the coverage sweep, and the test compares what a caller reads of the two.
"""

from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from pytest_mock import MockerFixture

from pipelex.graph.graphspec import GraphSpec
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipeline import bundle_validator
from pipelex.pipeline.bundle_validator import BundleValidator, DryRunStatus, DryRunSweep
from pipelex.pipeline.dry_run_coverage import DryRunCoverage, PipeRunSignature
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.pipeline.validation_report import PipelexValidationReport
from pipelex.validation_error_types import ValidationCoverageErrorType

_TESTS_DIR = Path(__file__).parents[4]


def _runs_by_pipe_ref(run_pipe_spy: Any) -> Counter[str]:
    return Counter(call.args[0].pipe_ref for call in run_pipe_spy.call_args_list)


def _statuses(report: PipelexValidationReport) -> dict[str, DryRunStatus]:
    return {entry["pipe_ref"]: entry["status"] for entry in report.validated_pipes}


class _Verdict(NamedTuple):
    """What a caller reads of one validation, ids, timestamps and mocked data left out."""

    is_valid: bool
    statuses: dict[str, DryRunStatus]
    failures: list[tuple[str | None, str | None, str | None]]
    warnings: list[tuple[str, str | None, str | None, str]]
    graph: tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]] | None


def _normalized_graph(graph_spec: GraphSpec | None) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]] | None:
    if graph_spec is None:
        return None
    node_keys = {
        node.node_id: (
            node.kind,
            node.pipe_code,
            node.pipe_type,
            node.domain_code,
            node.status,
            tuple((spec.name, spec.concept) for spec in node.node_io.inputs),
            tuple((spec.name, spec.concept) for spec in node.node_io.outputs),
        )
        for node in graph_spec.nodes
    }
    edges = sorted((node_keys[edge.source], node_keys[edge.target], edge.kind) for edge in graph_spec.edges)
    return sorted(node_keys.values()), edges


async def _verdict_of(mthds_content: str) -> _Verdict:
    try:
        report = await validate_bundles_in_process(mthds_contents=[mthds_content])
    except ValidateBundleError as validate_error:
        return _Verdict(
            is_valid=False,
            statuses={},
            failures=[(failure.code, failure.pipe_code, failure.domain_code) for failure in validate_error.dry_run_failures],
            warnings=[],
            graph=None,
        )
    return _Verdict(
        is_valid=True,
        statuses=_statuses(report),
        failures=[],
        warnings=[(warning.category, warning.error_type, warning.pipe_code, warning.message) for warning in report.warnings],
        graph=_normalized_graph(report.graph_spec),
    )


@contextmanager
def _legacy_sweep(mocker: MockerFixture) -> Generator[None, None, None]:
    """The sweep as it was: every pipe its own root, in the order the library gives, no reuse, no graph traced.

    Without a traced graph, the validation draws the main pipe's graph from a dry run of its own, as it did.
    """
    coverage_sweep = BundleValidator.sweep_pipes

    async def legacy_sweep_pipes(self: BundleValidator, pipes: list[PipeAbstract], **kwargs: Any) -> DryRunSweep:
        kwargs.update(main_pipe_ref=None, traces_main_pipe_graph=False)
        return await coverage_sweep(self, pipes, **kwargs)

    patches = [
        mocker.patch.object(BundleValidator, "sweep_pipes", new=legacy_sweep_pipes),
        mocker.patch.object(bundle_validator, "ordered_callers_first", new=list),
        mocker.patch.object(BundleValidator, "_takes_recorded_verdict", return_value=False),
    ]
    try:
        yield
    finally:
        for patch in patches:
            mocker.stop(patch)


class _RootRun(NamedTuple):
    signature: PipeRunSignature
    had_succeeded: bool


@contextmanager
def _recording_root_runs(mocker: MockerFixture) -> Generator[list[_RootRun], None, None]:
    """Record each root run of the sweep, and whether a run of its signature had already succeeded when it started."""
    root_runs: list[_RootRun] = []
    watch = DryRunCoverage.watch

    def recording_watch(self: DryRunCoverage, **kwargs: Any) -> Any:
        if len(kwargs["pipe_run_params"].pipe_stack) == 1:
            signature = self.signature_of(**kwargs)
            root_runs.append(_RootRun(signature=signature, had_succeeded=self.succeeded_warnings(signature=signature) is not None))
        return watch(self, **kwargs)

    patch = mocker.patch.object(DryRunCoverage, "watch", new=recording_watch)
    try:
        yield root_runs
    finally:
        mocker.stop(patch)


_ALL_TEST_METHODS = sorted(_TESTS_DIR.rglob("*.mthds"))


@pytest.mark.asyncio(loop_scope="class")
class TestValidationCoverageEquivalence:
    @pytest.mark.parametrize("mthds_path", _ALL_TEST_METHODS, ids=[str(path.relative_to(_TESTS_DIR)) for path in _ALL_TEST_METHODS])
    async def test_the_coverage_sweep_reaches_the_old_sweep_s_verdict(self, mocker: MockerFixture, mthds_path: Path) -> None:
        """Every pipe the main pipe reaches reads as it did; every other one is skipped with the unused-pipe warning."""
        mthds_content = mthds_path.read_text(encoding="utf-8")
        with _legacy_sweep(mocker):
            legacy = await _verdict_of(mthds_content)
        run_pipe_spy = mocker.spy(PipeAbstract, "run_pipe")
        with _recording_root_runs(mocker) as root_runs:
            coverage = await _verdict_of(mthds_content)

        assert coverage.is_valid == legacy.is_valid
        assert coverage.failures == legacy.failures
        assert coverage.graph == legacy.graph
        unused_warnings = [warning for warning in coverage.warnings if warning[1] == ValidationCoverageErrorType.UNUSED_PIPE]
        unused_codes = {warning[2] for warning in unused_warnings}
        unused_refs = {pipe_ref for pipe_ref in coverage.statuses if pipe_ref.rsplit(".", maxsplit=1)[-1] in unused_codes}
        ran_refs = set(_runs_by_pipe_ref(run_pipe_spy))
        for unused_ref in unused_refs:
            assert coverage.statuses[unused_ref] == DryRunStatus.SKIPPED
            assert unused_ref not in ran_refs, f"the unused pipe {unused_ref} was dry-run"
        reached_statuses = {pipe_ref: status for pipe_ref, status in coverage.statuses.items() if pipe_ref not in unused_refs}
        assert reached_statuses == {pipe_ref: legacy.statuses[pipe_ref] for pipe_ref in reached_statuses}
        assert [warning for warning in coverage.warnings if warning not in unused_warnings] == legacy.warnings
        assert [root_run.signature for root_run in root_runs if root_run.had_succeeded] == []
