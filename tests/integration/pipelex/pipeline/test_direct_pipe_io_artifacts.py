"""A DIRECT run builds its I/O artifacts inside its own library window and carries them on the output.

The three artifacts (`pipe_io_contracts`, `input_form`, `output_form`) describe the data a run's
`graph_spec` carries, and the builders need the run library, which `PipelineRunner.execute` tears
down before returning. So they are built at the end of `PipeRun.run`, right where the graph is
assembled, and gated by the graph: a run with graph tracing off has neither. A builder failure is
reported on `pipe_io_artifacts_error` (the `graph_assembly_error` pattern) and never fails the run.

Runs fully dry (`PipeRunMode.DRY` + `mock_inputs`), so no inference happens.
"""

import pytest
from pydantic import TypeAdapter, ValidationError
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.pipeline.exceptions import PipeIOContractError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.configuration.configs import NdjsonTracingConfig, PipelineExecutionConfig, TracingBackend
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkPlace
from tests.helpers.recording_work_policy import recording_work_policy

_DOMAIN = "direct_pipe_io_artifacts"
_MTHDS = f"""
domain = "{_DOMAIN}"
description = "Minimal bundle for the run-carried I/O artifacts"

[concept.Topic]
description = "A topic"

[concept.Topic.structure]
name = {{ type = "text", description = "Topic name" }}

[pipe.echo_topic]
type = "PipeLLM"
description = "Pipe whose run carries its I/O artifacts"
inputs = {{ subject = "Text" }}
output = "Topic"
prompt = "Echo the $subject as a topic"

[pipe.other_entry]
type = "PipeLLM"
description = "A second entry pipe the graph never references"
inputs = {{ subject = "Text" }}
output = "Text"
prompt = "Say $subject"
"""


def _config(
    *, generate_graph: bool, generate_usage: bool = False, graphspec_json: bool = True, reactflow_html: bool = True
) -> PipelineExecutionConfig:
    config = get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=generate_graph,
        generate_usage=generate_usage,
        mock_inputs=True,
    )
    inclusion = config.graph.graphs_inclusion.model_copy(update={"graphspec_json": graphspec_json, "reactflow_html": reactflow_html})
    return config.model_copy(update={"graph": config.graph.model_copy(update={"graphs_inclusion": inclusion})})


@pytest.mark.asyncio(loop_scope="class")
class TestDirectPipeIOArtifacts:
    def _enable_ndjson_tracing(self, mocker: MockerFixture, traces_dir: str) -> None:
        cfg = get_config().runtime.tracing
        mocker.patch.object(cfg, "is_enabled", True)
        mocker.patch.object(cfg, "backend", TracingBackend.NDJSON)
        mocker.patch.object(cfg, "ndjson", NdjsonTracingConfig(traces_dir=traces_dir))

    async def _run(self, execution_config: PipelineExecutionConfig) -> PipeOutput:
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY, execution_config=execution_config)
        response = await runner.execute(pipe_code="echo_topic", mthds_contents=[_MTHDS])
        return response.pipe_output

    @pytest.mark.parametrize("generate_usage", [False, True])
    async def test_graph_off_carries_no_artifacts(
        self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture, generate_usage: bool
    ) -> None:
        """The artifacts exist to describe a graph's data: no graph, no artifacts, and no error either, even in a run traced for its usage."""
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_artifacts_off")))

        pipe_output = await self._run(_config(generate_graph=False, generate_usage=generate_usage))

        assert pipe_output.graph_spec is None
        assert pipe_output.pipe_io_artifacts is None
        assert pipe_output.pipe_io_artifacts_error is None

    @pytest.mark.parametrize(
        ("builder_error", "reported"),
        [
            pytest.param(PipeIOContractError(message="simulated render failure"), "simulated render failure", id="own_failure"),
            # A bug in the builders is reported like their own failures: the build runs in the `finally` ahead of the
            # delivery and must never escape
            pytest.param(TypeError("a bug in the builder"), "a bug in the builder", id="unexpected_bug"),
        ],
    )
    async def test_a_builder_error_is_reported_on_the_output_and_the_run_succeeds(
        self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture, builder_error: Exception, reported: str
    ) -> None:
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_artifacts_fail")))
        # Patched on the module `PipeRun.run` imports it into, so the failure is the builder's, not the run's.
        mocker.patch("pipelex.pipe_run.pipe_run.build_pipe_io_artifacts", side_effect=builder_error)

        pipe_output = await self._run(_config(generate_graph=True))

        assert pipe_output.graph_spec is not None
        assert pipe_output.pipe_io_artifacts is None
        assert pipe_output.pipe_io_artifacts_error is not None
        assert reported in pipe_output.pipe_io_artifacts_error

    async def test_the_work_policy_is_told_the_runs_caller_when_the_artifacts_are_built(
        self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture
    ) -> None:
        """Both times: at the run's setup, and once it ended, when the scope of its last pipe has closed."""
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_artifacts_caller")))
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY, execution_config=_config(generate_graph=True), user_id="user-42")

        with recording_work_policy() as policy:
            response = await runner.execute(pipe_code="echo_topic", mthds_contents=[_MTHDS])

        assert response.pipe_output.pipe_io_artifacts is not None
        contract_requests = [request for request in policy.requests if request.place == WorkPlace.PIPE_IO_CONTRACTS]
        slot_and_output_count = 4
        assert len(contract_requests) == 2 * slot_and_output_count
        assert all(request.caller_identity == CallerIdentity(user_id="user-42") for request in contract_requests)

    async def test_the_page_alone_carries_artifacts(self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture) -> None:
        """The ReactFlow page shows its values from the artifacts, so a run writing the page and no graphspec builds them."""
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_artifacts_page_alone")))

        pipe_output = await self._run(_config(generate_graph=True, graphspec_json=False))

        assert pipe_output.pipe_io_artifacts is not None

    async def test_neither_graphspec_nor_page_carries_no_artifacts(self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture) -> None:
        """The artifacts describe the graphspec and the page: a run that writes neither builds none, whatever else it renders."""
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_artifacts_no_graphspec")))
        builder = mocker.patch("pipelex.pipe_run.pipe_run.build_pipe_io_artifacts")

        pipe_output = await self._run(_config(generate_graph=True, graphspec_json=False, reactflow_html=False))

        assert pipe_output.graph_spec is not None
        assert pipe_output.pipe_io_artifacts is None
        assert pipe_output.pipe_io_artifacts_error is None
        builder.assert_not_called()

    async def test_a_builder_error_never_quotes_the_value_it_refused(self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture) -> None:
        """A pydantic refusal is noted by its reasons alone, as the graph's assembly error is."""
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_artifacts_validation")))
        refused_value = "a value the note leaves out"
        with pytest.raises(ValidationError) as exc_info:
            TypeAdapter(int).validate_python(refused_value)
        mocker.patch("pipelex.pipe_run.pipe_run.build_pipe_io_artifacts", side_effect=exc_info.value)

        pipe_output = await self._run(_config(generate_graph=True))

        assert pipe_output.pipe_io_artifacts_error is not None
        assert "Input should be a valid integer" in pipe_output.pipe_io_artifacts_error
        assert refused_value not in pipe_output.pipe_io_artifacts_error

    async def test_validate_does_not_build_the_artifacts_a_second_time(self, mocker: MockerFixture) -> None:
        """Validate builds the artifacts once, for its report; its graph dry run must not build a set it throws away."""
        run_hook_builder = mocker.patch("pipelex.pipe_run.pipe_run.build_pipe_io_artifacts")

        report = await validate_bundles_in_process(mthds_contents=[_MTHDS], graph_pipe_code=f"{_DOMAIN}.echo_topic")

        assert report.graph_spec is not None
        assert f"{_DOMAIN}.echo_topic" in report.pipe_io_contracts
        run_hook_builder.assert_not_called()
