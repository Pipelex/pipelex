import asyncio
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from pipelex.interpreter_hub import get_library_manager, get_pipe_router
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.located_failure import find_root_fault
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipeline.exceptions import PipeRunBudgetError
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode

# Every level runs the level below twice, so a run of the top starts 2^(depth+1) - 1 pipe runs.
_DEPTH = 6
_PIPE_RUNS = 2 ** (_DEPTH + 1) - 1


def _outline_bundle(*, depth: int) -> str:
    levels: list[str] = ['domain = "invented_outline"\ndescription = "An invented outline whose every level writes the level below twice"\n']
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


def _load_top(*, library_id: str) -> PipeAbstract:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_outline_bundle(depth=_DEPTH), mthds_source="outline.mthds")
    pipes = get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    return next(pipe for pipe in pipes if pipe.code == "level_0")


@pytest.mark.asyncio(loop_scope="class")
class TestPipeRunBudget:
    @pytest.mark.parametrize("pipe_run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_a_run_starting_more_pipe_runs_than_its_budget_is_refused(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata, pipe_run_mode: PipeRunMode
    ) -> None:
        """A run whose levels multiply its pipe runs stops at its budget, naming the pipe that did not start and the budget."""
        top_pipe = _load_top(library_id=load_empty_library())

        with pytest.raises(Exception) as exc_info:  # ruff: ignore[pytest-raises-too-broad] - the router wraps the refusal, which the root fault names
            await get_pipe_router().run(
                pipe_job=PipeJobFactory.make_pipe_job(
                    pipe=top_pipe,
                    pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=pipe_run_mode, max_pipe_runs=_PIPE_RUNS - 1),
                    job_metadata=job_metadata,
                ),
            )

        root_fault = find_root_fault(error=exc_info.value)
        assert isinstance(root_fault, PipeRunBudgetError)
        assert root_fault.budget == _PIPE_RUNS - 1
        assert root_fault.problem_params() == {"pipe": f"level_{_DEPTH}", "budget": _PIPE_RUNS - 1}

    async def test_a_run_within_its_budget_runs_every_pipe(self, load_empty_library: Callable[[], str], job_metadata: JobMetadata) -> None:
        """A run whose budget covers each of its pipe runs, and no more, delivers its output."""
        top_pipe = _load_top(library_id=load_empty_library())

        pipe_output = await get_pipe_router().run(
            pipe_job=PipeJobFactory.make_pipe_job(
                pipe=top_pipe,
                pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.LIVE, max_pipe_runs=_PIPE_RUNS),
                job_metadata=job_metadata,
            ),
        )

        assert pipe_output.main_stuff.content.rendered_plain() == "An invented line"

    def test_a_budget_of_zero_is_refused_rather_than_replaced(self) -> None:
        """Only an absent budget takes the deployment's: a zero given by the caller is refused, never read as the default."""
        with pytest.raises(ValidationError, match="max_pipe_runs"):
            PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.DRY, max_pipe_runs=0)

    async def test_other_tasks_run_between_the_pipes_of_a_run(self, load_empty_library: Callable[[], str], job_metadata: JobMetadata) -> None:
        """A run of many pipes that wait on nothing lets another task of the event loop run between them."""
        top_pipe = _load_top(library_id=load_empty_library())
        turns_taken = 0
        is_run_over = False

        async def take_turns() -> None:
            nonlocal turns_taken
            while not is_run_over:
                turns_taken += 1
                await asyncio.sleep(0)

        other_task = asyncio.create_task(take_turns())
        try:
            await get_pipe_router().run(
                pipe_job=PipeJobFactory.make_pipe_job(
                    pipe=top_pipe,
                    pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.LIVE),
                    job_metadata=job_metadata,
                ),
            )
        finally:
            is_run_over = True
            await other_task

        assert turns_taken >= _PIPE_RUNS
