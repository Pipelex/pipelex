"""A run's setup works for the run's caller: the load and the input shaping read it as the ambient one."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.pipeline import pipeline_run_setup as pipeline_run_setup_module
from pipelex.pipeline.file_input_consumers import check_file_inputs_against_consumers
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup
from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkPlace
from tests.helpers.recording_work_policy import recording_work_policy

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

    async def test_a_run_given_no_file_waits_for_no_check_of_its_files(self, mocker: MockerFixture) -> None:
        derivation = mocker.patch("pipelex.pipeline.execution_seams.run_method_derivation", wraps=run_method_derivation)
        await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="user-42",
            execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=False),
            mthds_contents=[_MINIMAL_MTHDS],
            pipe_code="echo_subject",
            inputs={"subject": "a subject"},
        )
        assert check_file_inputs_against_consumers not in [call.args[0] for call in derivation.call_args_list]

    async def test_the_work_policy_is_asked_about_the_io_artifacts_before_the_run(self) -> None:
        """The artifacts are built once the run ended, too late to refuse them, so a run that writes them asks at its setup."""

        async def set_up(*, generate_graph: bool) -> None:
            await pipeline_run_setup(
                storage_scope="test/scope",
                read_scope=None,
                user_id="user-42",
                execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=generate_graph),
                mthds_contents=[_MINIMAL_MTHDS],
                pipe_code="echo_subject",
                inputs={"subject": "a subject"},
            )

        artifact_places = {WorkPlace.PIPE_FORMS, WorkPlace.PIPE_IO_CONTRACTS}
        with recording_work_policy() as policy:
            await set_up(generate_graph=False)
        assert not artifact_places & {request.place for request in policy.requests}

        with recording_work_policy(limits={WorkPlace.PIPE_FORMS: 1}) as policy, pytest.raises(WorkRefusedError):
            await set_up(generate_graph=True)
        artifact_requests = [request for request in policy.requests if request.place in artifact_places]
        assert {request.place for request in artifact_requests} == artifact_places
        assert all(request.caller_identity == CallerIdentity(user_id="user-42") for request in artifact_requests)
