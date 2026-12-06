import asyncio
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.core.pipes.exceptions import PipeRunError
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.pipe_controllers.sub_pipe import SubPipe
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

_PARALLEL_MTHDS = """
domain = "parallel_failed_branch"
description = "A parallel whose first branch fails while its second is still at work"

[concept.Note]
description = "A note"
refines = "Text"

[pipe.two_branches]
type = "PipeParallel"
description = "Runs a quick branch that fails beside a slower one"
inputs = { subject = "Text" }
output = "Composite"
add_each_output = true
branches = [
  { pipe = "quick_branch", result = "quick_note" },
  { pipe = "slow_branch", result = "slow_note" },
]

[pipe.quick_branch]
type = "PipeLLM"
description = "The branch that fails"
inputs = { subject = "Text" }
output = "Note"
prompt = "Write a note about $subject"

[pipe.slow_branch]
type = "PipeLLM"
description = "The branch still at work when its sibling fails"
inputs = { subject = "Text" }
output = "Note"
prompt = "Write another note about $subject"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestPipeParallelFailedBranchWaitsForSiblings:
    async def test_the_run_fails_only_once_every_branch_has_ended(self, mocker: MockerFixture) -> None:
        """When one branch fails, the parallel waits for its siblings to end before the run reports the failure."""
        original_run_pipe = SubPipe.run_pipe
        ended_branches: list[str] = []

        async def run_pipe_with_a_failing_branch(self: SubPipe, **kwargs: Any) -> PipeOutput:
            if self.pipe_code.endswith("quick_branch"):
                msg = "The quick branch failed."
                raise PipeRunError(message=msg, run_mode=PipeRunMode.DRY, pipe_code=self.pipe_code)
            if self.pipe_code.endswith("slow_branch"):
                await asyncio.sleep(0.05)
                pipe_output = await original_run_pipe(self, **kwargs)
                ended_branches.append(self.pipe_code)
                return pipe_output
            return await original_run_pipe(self, **kwargs)

        mocker.patch.object(SubPipe, "run_pipe", run_pipe_with_a_failing_branch)

        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY)
        with pytest.raises(PipelineExecutionError):
            await runner.execute(pipe_code="two_branches", mthds_contents=[_PARALLEL_MTHDS], inputs={"subject": "the sea"})

        # The slow branch ended before the run's failure was reported, so nothing of the run is still at work.
        assert ended_branches == ["parallel_failed_branch.slow_branch"]
