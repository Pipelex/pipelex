"""Integration tests for the Phase-1 emit-gate wiring in :func:`pipeline_run_setup`.

Pins that the two concerns are decoupled at setup time over the shared event-log transport:

- **costs-only (``--no-graph --costs``):** the tracer is still opened (so node ids are minted), the
  returned trace_context carries ``emit_graph_events=False`` / ``emit_usage_events=True``, and the
  usage event-log context IS registered on the report delegate (``set_event_log``).
- **graph-only (``--graph --no-costs``):** the returned trace_context carries
  ``emit_graph_events=True`` / ``emit_usage_events=False`` and the usage event-log context is NOT
  registered (so usage events are suppressed).

These assert the gating decisions D4/D5/D6 land on the run's TraceContext and the report delegate,
without needing an actual inference run.
"""

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.interpreter_hub import clear_current_library, get_library_manager
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup
from pipelex.runtime_hub import get_report_delegate
from pipelex.system.configuration.configs import NdjsonTracingConfig, PipelineExecutionConfig, TracingBackend
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.storage_scope import LOCAL_STORAGE_SCOPE, LOCAL_USER_ID

_GATE_DOMAIN = "prs_emit_gates"
_GATE_MTHDS = f"""
domain = "{_GATE_DOMAIN}"
description = "Minimal bundle for pipeline_run_setup emit-gate tests"

[concept.Topic]
description = "A topic"

[concept.Topic.structure]
name = {{ type = "text", description = "Topic name" }}

[pipe.echo_topic]
type = "PipeLLM"
description = "Pipe used only to set up a PipeJob"
inputs = {{ subject = "Text" }}
output = "Topic"
prompt = "Echo the $subject as a topic"
"""


def _config(*, generate_graph: bool, generate_usage: bool) -> PipelineExecutionConfig:
    return get_config().interpreter.pipeline_execution.with_execution_overrides(
        generate_graph=generate_graph,
        generate_usage=generate_usage,
        mock_inputs=True,
    )


def _cleanup(pipe_job: PipeJob, library_id: str) -> None:
    """Tear down the per-run state pipeline_run_setup leaves open on the success path.

    The success path intentionally does NOT close the tracer / event-log context; execute
    normally owns this teardown. Since this test calls pipeline_run_setup directly, it cleans up itself.
    Both are held under the trace context's lookup key, the execution key the setup minted.
    """
    trace_context = pipe_job.job_metadata.trace_context
    if trace_context is not None:
        get_report_delegate().clear_event_log(context_key=trace_context.lookup_key)
        tracer_manager = GraphTracerManager.get_instance()
        if tracer_manager is not None:
            tracer_manager.close_tracer(trace_context.lookup_key)
    get_library_manager().teardown(library_id=library_id)
    clear_current_library()


@pytest.mark.asyncio(loop_scope="class")
class TestPipelineRunSetupEmitGates:
    def _enable_ndjson_tracing(self, mocker: MockerFixture, traces_dir: str) -> None:
        cfg = get_config().runtime.tracing
        mocker.patch.object(cfg, "is_enabled", True)
        mocker.patch.object(cfg, "backend", TracingBackend.NDJSON)
        mocker.patch.object(cfg, "ndjson", NdjsonTracingConfig(traces_dir=traces_dir))

    async def test_costs_only_registers_usage_log_and_sets_flags(self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture) -> None:
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_costs_only")))
        set_event_log_spy = mocker.spy(get_report_delegate(), "set_event_log")

        pipe_job, pipeline_run_id, library_id = await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="test-user",
            execution_config=_config(generate_graph=False, generate_usage=True),
            mthds_contents=[_GATE_MTHDS],
            pipe_code="echo_topic",
            pipe_run_mode=PipeRunMode.DRY,
        )
        try:
            trace_context = pipe_job.job_metadata.trace_context
            # The tracer is opened in costs-only mode (D5), so the context exists and mints node ids.
            assert trace_context is not None
            assert trace_context.emit_graph_events is False
            assert trace_context.emit_usage_events is True
            # The usage event-log context IS registered for this run (costs on), under its execution key, not its run id.
            registered_keys = [call.kwargs.get("context_key") for call in set_event_log_spy.call_args_list]
            assert trace_context.lookup_key in registered_keys
            assert trace_context.lookup_key != pipeline_run_id
        finally:
            _cleanup(pipe_job, library_id)

    async def test_graph_only_does_not_register_usage_log(self, tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture) -> None:
        self._enable_ndjson_tracing(mocker, str(tmp_path_factory.mktemp("traces_graph_only")))
        set_event_log_spy = mocker.spy(get_report_delegate(), "set_event_log")

        pipe_job, _pipeline_run_id, library_id = await pipeline_run_setup(
            storage_scope="test/scope",
            read_scope=None,
            user_id="test-user",
            execution_config=_config(generate_graph=True, generate_usage=False),
            mthds_contents=[_GATE_MTHDS],
            pipe_code="echo_topic",
            pipe_run_mode=PipeRunMode.DRY,
        )
        try:
            trace_context = pipe_job.job_metadata.trace_context
            assert trace_context is not None
            assert trace_context.emit_graph_events is True
            assert trace_context.emit_usage_events is False
            # No usage event-log context registered for this run (costs off) -> usage events suppressed.
            registered_keys = [call.kwargs.get("context_key") for call in set_event_log_spy.call_args_list]
            assert trace_context.lookup_key not in registered_keys
        finally:
            _cleanup(pipe_job, library_id)


@pytest.mark.asyncio(loop_scope="class")
class TestTheLocalScopeIsPerRun:
    """A local run's scope IS its run id, so two local runs cannot share a key.

    The run id used to be IN the storage key
    (`{user_id}/{key_prefix}{pipeline_run_id}`). Collapsing the key onto the
    scope removed it, which is right for a host — a hosted scope already
    identifies the run, `<org>/<method>/<run>` — but left the local default
    naming a tenant and no run. Every local run with storage delivery then wrote
    `local/results/<filename>`: the same key each time, so each run silently
    destroyed the previous one's output, with nothing failing to say so.
    """

    @pytest.mark.parametrize("pipe_run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_two_local_runs_get_distinct_scopes(self, pipe_run_mode: PipeRunMode) -> None:
        seen: list[str] = []
        for _ in range(2):
            pipe_job, pipeline_run_id, library_id = await pipeline_run_setup(
                storage_scope=LOCAL_STORAGE_SCOPE,
                read_scope=None,
                user_id=LOCAL_USER_ID,
                execution_config=_config(generate_graph=False, generate_usage=False),
                mthds_contents=[_GATE_MTHDS],
                pipe_code="echo_topic",
                pipe_run_mode=pipe_run_mode,
            )
            try:
                scope = pipe_job.job_metadata.run_metadata.storage_scope
                # The sentinel must NOT survive onto the job — it is "no host
                # supplied a scope", not a prefix, and a scope shared by every
                # run is the shared-key state this repairs.
                assert scope != LOCAL_STORAGE_SCOPE
                assert scope == pipeline_run_id
                seen.append(scope)
            finally:
                _cleanup(pipe_job, library_id)

        assert seen[0] != seen[1], "two local runs shared a storage scope, so their results overwrite each other"

    async def test_a_host_supplied_scope_is_left_alone(self) -> None:
        """Keyed on the sentinel exactly — a real tenancy is never rewritten.

        `local` is our own constant. A host that serves tenants passes its own
        scope and must come out the other side with precisely that, or the
        per-run suffix would be corrupting the tenant boundary it computed.
        """
        pipe_job, _pipeline_run_id, library_id = await pipeline_run_setup(
            storage_scope="org_a/mt_b/run_c",
            read_scope=None,
            user_id="test-user",
            execution_config=_config(generate_graph=False, generate_usage=False),
            mthds_contents=[_GATE_MTHDS],
            pipe_code="echo_topic",
            pipe_run_mode=PipeRunMode.DRY,
        )
        try:
            assert pipe_job.job_metadata.run_metadata.storage_scope == "org_a/mt_b/run_c"
        finally:
            _cleanup(pipe_job, library_id)
