from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.configuration.configs import NdjsonTracingConfig, PipelineExecutionConfig, TracingBackend
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tracing.ndjson_event_log import NdjsonEventLog

_SHARED_RUN_ID = "resubmitted-run-reads-its-own-trace"


def _bundle(*, pipe_code: str) -> str:
    return f"""
domain = "own_trace_{pipe_code}"
description = "Minimal bundle for a run submitted again under one id"

[concept.Topic]
description = "A topic"

[concept.Topic.structure]
name = {{ type = "text", description = "Topic name" }}

[pipe.{pipe_code}]
type = "PipeLLM"
description = "Pipe whose node names the execution that ran it"
inputs = {{ subject = "Text" }}
output = "Topic"
prompt = "Echo the $subject as a topic"
"""


def _config() -> PipelineExecutionConfig:
    return get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=True,
        generate_usage=True,
        mock_inputs=True,
    )


def _node_pipe_codes(pipe_output: PipeOutput) -> set[str]:
    assert pipe_output.graph_spec is not None, pipe_output.graph_assembly_error
    return {node.pipe_code for node in pipe_output.graph_spec.nodes if node.pipe_code is not None}


@pytest.mark.asyncio(loop_scope="class")
class TestResubmittedRunReadsItsOwnTrace:
    async def test_each_execution_of_one_run_id_gets_its_own_graph(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Two dry runs submitted one after the other under one run id each assemble a graph of their own nodes alone."""
        traces_dir = tmp_path / "traces"
        tracing_config = get_config().runtime.tracing
        mocker.patch.object(tracing_config, "is_enabled", True)
        mocker.patch.object(tracing_config, "backend", TracingBackend.NDJSON)
        mocker.patch.object(tracing_config, "ndjson", NdjsonTracingConfig(traces_dir=str(traces_dir)))

        outputs: list[PipeOutput] = []
        for pipe_code in ("first_echo", "second_echo"):
            runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY, execution_config=_config())
            response = await runner.execute(
                pipe_code=pipe_code,
                mthds_contents=[_bundle(pipe_code=pipe_code)],
                pipeline_run_id=_SHARED_RUN_ID,
            )
            assert response.pipeline_run_id == _SHARED_RUN_ID
            outputs.append(response.pipe_output)

        first_output, second_output = outputs
        assert "first_echo" in _node_pipe_codes(first_output)
        second_codes = _node_pipe_codes(second_output)
        assert "second_echo" in second_codes
        assert "first_echo" not in second_codes
        # The graph still names the run by the id its caller chose.
        assert second_output.graph_spec is not None
        assert second_output.graph_spec.graph_id == _SHARED_RUN_ID
        # Each execution's usage is its own: one dry inference each.
        assert second_output.tokens_usages is not None
        assert first_output.tokens_usages is not None
        assert len(second_output.tokens_usages) == len(first_output.tokens_usages)

        # The store keeps both executions' events under the run id, as two writers.
        stored_events = NdjsonEventLog(traces_dir=traces_dir).read_events(_SHARED_RUN_ID)
        assert len({event.writer_id for event in stored_events}) == 2
