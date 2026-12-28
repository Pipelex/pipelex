"""A run's setup works for the run's caller: the load and the input shaping read it as the ambient one."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.pipeline import pipeline_run_setup as pipeline_run_setup_module
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup
from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity

_MINIMAL_MTHDS = """
domain = "prs_caller_identity"
description = "Minimal bundle for the pipeline_run_setup caller test"

[pipe.echo_subject]
type = "PipeLLM"
description = "Pipe used only to set up a PipeJob"
inputs = { subject = "Text" }
output = "Text"
prompt = "Echo the $subject"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestPipelineRunSetupCallerIdentity:
    async def test_the_load_and_the_input_shaping_run_with_the_runs_caller(self, mocker: MockerFixture) -> None:
        callers: dict[str, CallerIdentity | None] = {}

        def record_caller_of(function_name: str) -> None:
            original = getattr(pipeline_run_setup_module, function_name)

            async def recording(**kwargs: Any) -> Any:
                callers[function_name] = get_current_caller_identity()
                return await original(**kwargs)

            mocker.patch.object(pipeline_run_setup_module, function_name, recording)

        record_caller_of("acquire_library_async")
        record_caller_of("prepare_pipe_job")

        await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="user-42",
            execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=False),
            mthds_contents=[_MINIMAL_MTHDS],
            pipe_code="echo_subject",
            inputs={"subject": "a subject"},
            extras={"organization": "org_acme"},
        )

        run_caller = CallerIdentity(user_id="user-42", extras={"organization": "org_acme"})
        assert callers == {"acquire_library_async": run_caller, "prepare_pipe_job": run_caller}
        assert get_current_caller_identity() is None
