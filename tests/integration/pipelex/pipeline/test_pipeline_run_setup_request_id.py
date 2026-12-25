"""Integration tests for :func:`pipeline_run_setup` threading ``request_id``
onto :class:`JobMetadata`.

The ``X-Request-ID`` reaches the worker by riding the workflow input
(``arg.pipe_job.job_metadata.run_metadata.request_id``); there is no ContextVar layer. This
test pins the dispatcher-side contract: passing ``request_id`` to
``pipeline_run_setup`` produces a :class:`PipeJob` whose ``job_metadata``
carries it.
"""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipeline import pipeline_run_setup as pipeline_run_setup_module
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup
from pipelex.tools.network.name_resolver import RunKey, current_run_key

_MINIMAL_MTHDS = """
domain = "request_id_test"
description = "Minimal bundle for request_id propagation test"

[concept.Topic]
description = "A topic"

[concept.Topic.structure]
name = { type = "text", description = "Topic name" }

[pipe.echo_topic]
type = "PipeLLM"
description = "Pipe used only to set up a PipeJob"
inputs = { subject = "Text" }
output = "Topic"
prompt = "Echo the $subject as a topic"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestPipelineRunSetupRequestId:
    async def test_request_id_threads_onto_job_metadata(self) -> None:
        """``pipeline_run_setup(..., request_id=...)`` puts the value on ``job_metadata.run_metadata.request_id``."""
        execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
            generate_graph=False,
        )
        pipe_job, _, _ = await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="test-user",
            execution_config=execution_config,
            mthds_contents=[_MINIMAL_MTHDS],
            pipe_code="echo_topic",
            request_id="r-pipeline-setup-abc-123",
        )
        assert pipe_job.job_metadata.run_metadata.request_id == "r-pipeline-setup-abc-123"

    async def test_the_job_is_prepared_under_the_ids_of_its_run(self, mocker: MockerFixture) -> None:
        """What preparing the job reads from the network is counted as the run's own, which has its id by then."""
        prepare_pipe_job = pipeline_run_setup_module.prepare_pipe_job
        run_keys: list[RunKey | None] = []

        async def _prepare_recording_the_run(**kwargs: Any) -> PipeJob:  # kw-only: ignore
            run_keys.append(current_run_key())
            return await prepare_pipe_job(**kwargs)

        mocker.patch.object(pipeline_run_setup_module, "prepare_pipe_job", side_effect=_prepare_recording_the_run)

        _, pipeline_run_id, _ = await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="test-user",
            execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=False),
            mthds_contents=[_MINIMAL_MTHDS],
            pipe_code="echo_topic",
            request_id="r-pipeline-setup-abc-123",
        )

        assert run_keys == [RunKey(request_id="r-pipeline-setup-abc-123", pipeline_run_id=pipeline_run_id)]
        assert current_run_key() is None

    async def test_request_id_absent_defaults_to_none(self) -> None:
        """Omitting ``request_id`` leaves ``job_metadata.run_metadata.request_id`` as ``None``."""
        execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(
            generate_graph=False,
        )
        pipe_job, _, _ = await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="test-user",
            execution_config=execution_config,
            mthds_contents=[_MINIMAL_MTHDS],
            pipe_code="echo_topic",
        )
        assert pipe_job.job_metadata.run_metadata.request_id is None
