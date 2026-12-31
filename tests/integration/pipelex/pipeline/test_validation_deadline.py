import asyncio

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipeline import validate_in_process as validate_in_process_module
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_in_process import validate_bundles_in_process


def _outline_bundle(*, depth: int) -> str:
    """An invented outline whose every level writes the level below twice, so its dry run starts 2^(depth+1) - 1 pipe runs."""
    levels: list[str] = ['domain = "invented_outline"\ndescription = "An invented outline"\nmain_pipe = "level_0"\n']
    for index_level in range(depth):
        levels.append(
            f"""
[pipe.level_{index_level}]
type = "PipeSequence"
description = "Writes the level below twice"
output = "Text"
steps = [
  {{ pipe = "level_{index_level + 1}", result = "first" }},
  {{ pipe = "level_{index_level + 1}", result = "second" }},
]
"""
        )
    levels.append(
        f"""
[pipe.level_{depth}]
type = "PipeCompose"
description = "Writes out a line of the outline"
output = "Text"
template = "An invented line"
"""
    )
    return "".join(levels)


def _deadline_item_params(error: ValidateBundleError) -> list[dict[str, object]]:
    problem = error.to_problem(view=ProblemView.OPERATOR)
    return [
        item.params.as_wire() if item.params is not None else {}
        for item in problem.errors or []
        if item.code == PipelexErrorCode.DEPLOYMENT_VALIDATION_DEADLINE_EXCEEDED
    ]


@pytest.mark.asyncio(loop_scope="class")
class TestValidationDeadline:
    async def test_dry_runs_past_the_deadline_refuse_the_validation_naming_it(self, mocker: MockerFixture) -> None:
        """The sweep of a method whose levels multiply its pipe runs stops at the deadline, which the verdict names."""
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.001)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[_outline_bundle(depth=8)])

        assert _deadline_item_params(exc_info.value) == [{"limit": 0.001}]

    async def test_the_graph_dry_run_runs_under_the_same_deadline(self, mocker: MockerFixture) -> None:
        """A graph dry run of a target the caller named, still going at the deadline, refuses the validation as the sweep's would.

        The main pipe's graph is traced by its dry run in the sweep; a target the caller names is dry-run once more.
        """
        mocker.patch.object(get_config().interpreter.method_limits, "max_validation_dry_run_seconds", 0.5)

        async def slow_graph_spec(*, pipe_ref: str | None, library_id: str | None, log_context: str, read_scope: str | None) -> GraphSpec | None:
            del pipe_ref, library_id, log_context, read_scope
            await asyncio.sleep(5)
            return None

        mocker.patch.object(validate_in_process_module, "best_effort_graph_spec", side_effect=slow_graph_spec)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[_outline_bundle(depth=1)], graph_pipe_code="invented_outline.level_1")

        assert _deadline_item_params(exc_info.value) == [{"limit": 0.5}]

    async def test_a_validation_within_its_deadline_is_valid(self) -> None:
        """The same kind of method, small enough, validates within the default deadline."""
        report = await validate_bundles_in_process(mthds_contents=[_outline_bundle(depth=3)])

        assert report.is_runnable
