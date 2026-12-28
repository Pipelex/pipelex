import json
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexConfigError
from pipelex.cogt.llm.llm_report import LLMTokensUsage
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.problem import ProblemView, make_location, make_problem
from pipelex.graph.graphspec import GraphSpec, GraphSpecMode, NodeKind, NodeStatus
from pipelex.pipe_run.tracing_assembly import RunTraceEvents, TracingAssembly, assemble_tracing, assemble_tracing_on_output
from pipelex.system.exceptions import MissingDependencyError, WorkRefusedError
from pipelex.system.execution_chain import ExecutionAttempt
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.log.log_context import PIPELINE_RUN_ID_FIELD, REQUEST_ID_FIELD, get_log_context
from pipelex.tracing.exceptions import EventLogReadError, EventLogSetupError
from pipelex.tracing.graphspec_assembler import AssembledGraph, GraphSpecAssembler
from pipelex.tracing.trace_events import PipeEndErrorEvent, PipeEndSuccessEvent, PipeStartEvent, TraceEvent, UsageReportEvent

_MODULE = "pipelex.pipe_run.tracing_assembly"


def _assembled(graph_spec: GraphSpec) -> AssembledGraph:
    """What the assembler returns for a complete live graph, standing in for ``graph_spec``."""
    return AssembledGraph(graph_spec=graph_spec, mode=GraphSpecMode.LIVE, usages_by_never_started_node={})


def _make_usage_event(pipeline_run_id: str, node_id: str, run_mode: PipeRunMode = PipeRunMode.LIVE) -> UsageReportEvent:
    """A UsageReportEvent carrying a real LLMTokensUsage (so the aggregator returns it)."""
    metadata = JobMetadata(
        run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="tracing-assembly-test", pipeline_run_id=pipeline_run_id)
    )
    tokens_usage = LLMTokensUsage(
        job_metadata=metadata,
        inference_model_name="fake_model",
        inference_model_id="fake_model_id",
        unit_costs={CostCategory.INPUT: 0.0, CostCategory.OUTPUT: 0.0},
        nb_tokens_by_category={TokenCategory.INPUT: 3, TokenCategory.OUTPUT: 5},
    )
    return UsageReportEvent(
        attempt=1,
        lineage=[],
        path=None,
        pipeline_run_id=pipeline_run_id,
        workflow_id="direct",
        timestamp=datetime.now(UTC),
        sequence=0,
        mode=run_mode,
        node_id=node_id,
        tokens_usage=tokens_usage,
    )


_STACK = "Traceback (most recent call last):\nValueError: jane.doe@acme.com"


def _events_of_a_failure_tolerated_by_the_parent_workflow() -> list[TraceEvent]:
    """A step fails in a child workflow, whose events are written before the entry pipe, in the run's own workflow, goes on and ends."""
    run_attempt = ExecutionAttempt(execution="exec-run", attempt=1)
    run: dict[str, Any] = {"workflow_id": "exec-run", "lineage": []}
    child: dict[str, Any] = {"workflow_id": "exec-child", "lineage": [run_attempt]}

    def base(execution: dict[str, Any], *, sequence: int, node: str) -> dict[str, Any]:
        return {
            **execution,
            "pipeline_run_id": "plr",
            "attempt": 1,
            "path": f"flows.{node}",
            "timestamp": datetime.now(UTC),
            "sequence": sequence,
            "mode": PipeRunMode.LIVE,
            "node_id": node,
            "pipe_code": node,
            "pipe_ref": f"flows.{node}",
            "pipe_type": "PipeSequence",
        }

    def failed(*, sequence: int, node: str) -> PipeEndErrorEvent:
        problem = make_problem(code=CoreCode.PIPE_FUNCTION_RAISED, view=ProblemView.CALLER, location=make_location(pipe=node, path=[node]))
        return PipeEndErrorEvent(**base(child, sequence=sequence, node=node), ended_at=datetime.now(UTC), error=problem, error_stack=_STACK)

    return [
        PipeStartEvent(**base(child, sequence=0, node="attempt"), parent_node_id="main", node_kind=NodeKind.CONTROLLER),
        PipeStartEvent(**base(child, sequence=1, node="leaf"), parent_node_id="attempt", node_kind=NodeKind.CONTROLLER),
        failed(sequence=2, node="leaf"),
        failed(sequence=3, node="attempt"),
        PipeStartEvent(**base(run, sequence=0, node="main"), node_kind=NodeKind.CONTROLLER),
        PipeEndSuccessEvent(**base(run, sequence=1, node="main"), ended_at=datetime.now(UTC)),
    ]


class TestTracingAssembly:
    def _enable_tracing(self, mocker: MockerFixture) -> None:
        mock_config = mocker.patch(f"{_MODULE}.get_config")
        mock_config.return_value.runtime.tracing.is_enabled = True

    def _disable_tracing(self, mocker: MockerFixture) -> None:
        mock_config = mocker.patch(f"{_MODULE}.get_config")
        mock_config.return_value.runtime.tracing.is_enabled = False

    def test_returns_empty_when_tracing_disabled(self, mocker: MockerFixture) -> None:
        self._disable_tracing(mocker)
        make_event_log = mocker.patch(f"{_MODULE}.make_event_log")

        result = assemble_tracing(pipeline_run_id="plr", assemble_graph=True, assemble_usage=True)

        make_event_log.assert_not_called()
        assert result == TracingAssembly()

    def test_returns_empty_when_neither_concern_requested(self, mocker: MockerFixture) -> None:
        self._enable_tracing(mocker)
        make_event_log = mocker.patch(f"{_MODULE}.make_event_log")

        result = assemble_tracing(pipeline_run_id="plr", assemble_graph=False, assemble_usage=False)

        make_event_log.assert_not_called()
        assert result == TracingAssembly()

    def test_empty_events_returns_empty(self, mocker: MockerFixture) -> None:
        self._enable_tracing(mocker)
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        assemble = mocker.patch(f"{_MODULE}.GraphSpecAssembler.assemble_with_never_started_usage")

        result = assemble_tracing(pipeline_run_id="plr", assemble_graph=True, assemble_usage=True)

        assert result.graph_spec is None
        assert result.tokens_usages is None
        assemble.assert_not_called()
        event_log.close.assert_called_once()

    def test_usage_only_aggregates_and_skips_graph(self, mocker: MockerFixture) -> None:
        """Costs-only: usage is aggregated, graph_spec stays None even with events present, assembler untouched."""
        self._enable_tracing(mocker)
        usage_event = _make_usage_event("plr-usage", "plr-usage:node_0")
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[usage_event])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        assemble = mocker.patch(f"{_MODULE}.GraphSpecAssembler.assemble_with_never_started_usage")

        result = assemble_tracing(pipeline_run_id="plr-usage", assemble_graph=False, assemble_usage=True)

        assert result.graph_spec is None
        assert result.tokens_usages == [usage_event.tokens_usage]
        assemble.assert_not_called()

    def test_graph_only_assembles_and_skips_usage(self, mocker: MockerFixture) -> None:
        self._enable_tracing(mocker)
        usage_event = _make_usage_event("plr-graph", "plr-graph:node_0")
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[usage_event])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        sentinel_graph = GraphSpec(graph_id="sentinel", created_at=datetime.now(UTC))
        assemble = mocker.patch(f"{_MODULE}.GraphSpecAssembler.assemble_with_never_started_usage", return_value=_assembled(sentinel_graph))

        result = assemble_tracing(
            pipeline_run_id="plr-graph",
            assemble_graph=True,
            assemble_usage=False,
            domain_code="dom",
            main_pipe_code="main",
        )

        assert result.graph_spec == sentinel_graph
        assert result.tokens_usages is None
        assemble.assert_called_once()

    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY], ids=["live", "dry"])
    def test_the_graph_states_the_mode_its_events_state(self, mocker: MockerFixture, run_mode: PipeRunMode) -> None:
        """No caller passes the graph's mode: the assembled graph takes the one its events state."""
        self._enable_tracing(mocker)
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[_make_usage_event("plr-mode", "plr-mode:node_0", run_mode=run_mode)])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)

        result = assemble_tracing(pipeline_run_id="plr-mode", assemble_graph=True, assemble_usage=False)

        assert result.graph_assembly_error is None
        assert result.graph_spec is not None
        assert result.graph_spec.meta["mode"] == run_mode.graphspec_mode

    def test_events_that_mix_modes_get_no_graph_and_keep_their_usage(self, mocker: MockerFixture) -> None:
        """Events of a dry run and a live run under one pipeline run id describe no one run: no graph, and the reason why."""
        self._enable_tracing(mocker)
        live_event = _make_usage_event("plr-mixed-modes", "plr-mixed-modes:node_0", run_mode=PipeRunMode.LIVE)
        dry_event = _make_usage_event("plr-mixed-modes", "plr-mixed-modes:node_1", run_mode=PipeRunMode.DRY)
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[live_event, dry_event])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)

        result = assemble_tracing(pipeline_run_id="plr-mixed-modes", assemble_graph=True, assemble_usage=True)

        assert result.graph_spec is None
        assert result.graph_assembly_error is not None
        assert "mix run modes (dry, live)" in result.graph_assembly_error
        assert result.tokens_usages == [live_event.tokens_usage, dry_event.tokens_usage]

    @pytest.mark.builds_problems_without_required_params(reason="builds the problems of two failed nodes by hand, for their codes alone")
    def test_a_completed_run_shows_no_stack_trace_a_child_workflow_recorded(self) -> None:
        """A host assembles the graph from events its child workflows wrote before their parent tolerated the failure."""
        events = _events_of_a_failure_tolerated_by_the_parent_workflow()
        recorded = GraphSpecAssembler.assemble(events=events, graph_id="plr")
        assert {node.pipe_code: node.error_stack for node in recorded.nodes} == {"attempt": _STACK, "leaf": _STACK, "main": None}

        result = assemble_tracing(
            pipeline_run_id="plr", assemble_graph=True, assemble_usage=False, trace_events=RunTraceEvents(events=events, read_error=None)
        )

        assert result.graph_spec is not None
        assert {node.pipe_code: (node.status, node.error is not None, node.error_stack) for node in result.graph_spec.nodes} == {
            "attempt": (NodeStatus.FAILED, True, None),
            "leaf": (NodeStatus.FAILED, True, None),
            "main": (NodeStatus.SUCCEEDED, False, None),
        }

    # The DynamoDB backend converts its botocore ClientError / BotoCoreError into EventLogReadError at the store
    # boundary (covered in tests/unit/pipelex/tracing/test_dynamodb_event_log.py), and a client that cannot even be
    # built surfaces as EventLogSetupError from make_event_log, so the assembly layer stays boto-agnostic.
    @pytest.mark.parametrize(
        ("raise_at", "event_log_error", "assemble_graph", "assemble_usage"),
        [
            pytest.param("read_events", OSError("file vanished"), True, True, id="read_os_error"),
            pytest.param("read_events", EventLogReadError("DynamoDB read failed"), True, True, id="read_error"),
            pytest.param(
                "read_events",
                WorkRefusedError("The trace is too large.", place="trace_events_read", reason="The trace is too large.", advice="Run fewer steps."),
                True,
                True,
                id="work_refused",
            ),
            pytest.param("read_events", json.JSONDecodeError("corrupt", doc="{", pos=0), False, True, id="corrupt_json"),
            pytest.param("make_event_log", EventLogSetupError("DynamoDB client construction failed"), True, True, id="setup_error"),
            pytest.param("make_event_log", PipelexConfigError("ndjson section missing"), True, False, id="config_error"),
            pytest.param("make_event_log", MissingDependencyError(dependency_name="boto3", extra_name="aws"), True, True, id="missing_dependency"),
        ],
    )
    def test_an_event_log_failure_sets_an_error_on_each_requested_concern(
        self, mocker: MockerFixture, raise_at: str, event_log_error: Exception, assemble_graph: bool, assemble_usage: bool
    ) -> None:
        """An event log that cannot be made or read degrades to an assembly error, never failing the run."""
        self._enable_tracing(mocker)
        event_log = mocker.MagicMock()
        make_event_log = mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        failing_call = event_log.read_events if raise_at == "read_events" else make_event_log
        failing_call.side_effect = event_log_error

        result = assemble_tracing(pipeline_run_id="plr", assemble_graph=assemble_graph, assemble_usage=assemble_usage)

        assert result.graph_spec is None
        assert result.tokens_usages is None
        assert (result.graph_assembly_error is not None) is assemble_graph
        assert (result.usage_assembly_error is not None) is assemble_usage
        if raise_at == "read_events":
            event_log.close.assert_called_once()

    def test_a_line_it_logs_names_the_run_when_nothing_bound_it(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture) -> None:
        """The durable-execution activity `act_assemble_tracing` runs this under no binding of the run.

        The assembly's lines dropped `pipeline_run_id` from their fields on the assumption that the run's context binds
        it, which holds under `PipeRun` and not in the activity, so an activity's failed read named no run at all.
        """
        self._enable_tracing(mocker)
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(side_effect=OSError("file vanished"))
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        run_metadata = RunMetadata(
            storage_scope="test/scope", read_scope=None, user_id="tracing-assembly-test", pipeline_run_id="plr-activity", request_id="req-activity"
        )
        assert get_log_context() is None

        with caplog.at_level(logging.WARNING, logger=_MODULE):
            assemble_tracing(pipeline_run_id="plr-activity", assemble_graph=True, assemble_usage=True, run_metadata=run_metadata)

        (record,) = [
            record for record in caplog.records if record.getMessage() == "The trace events of a run could not be read for its tracing assembly"
        ]
        assert getattr(record, PIPELINE_RUN_ID_FIELD) == "plr-activity"
        assert getattr(record, REQUEST_ID_FIELD) == "req-activity"
        assert get_log_context() is None, "the binding is released when the assembly returns"

    def test_graph_validation_error_still_aggregates_usage(self, mocker: MockerFixture) -> None:
        """A GraphSpec build failure records graph_assembly_error but leaves the usage aggregation intact."""
        self._enable_tracing(mocker)
        usage_event = _make_usage_event("plr-mixed", "plr-mixed:node_0")
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[usage_event])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        validation_error = ValidationError.from_exception_data(title="GraphSpec", line_errors=[])
        mocker.patch(f"{_MODULE}.GraphSpecAssembler.assemble_with_never_started_usage", side_effect=validation_error)

        result = assemble_tracing(pipeline_run_id="plr-mixed", assemble_graph=True, assemble_usage=True)

        assert result.graph_spec is None
        assert result.graph_assembly_error is not None
        assert result.tokens_usages == [usage_event.tokens_usage]

    @pytest.mark.parametrize("failing_step", ["read", "assembly"])
    def test_an_assembly_error_never_quotes_a_traced_value(self, mocker: MockerFixture, failing_step: str) -> None:
        """The assembly's errors travel on the run's output: a refusal is written by its reasons, never the value it quotes."""
        self._enable_tracing(mocker)
        traced_value = "jane.doe@acme.example"
        with pytest.raises(ValidationError) as caught:
            UsageReportEvent.model_validate({"sequence": traced_value})
        event_log = mocker.MagicMock()
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        match failing_step:
            case "read":
                event_log.read_events = mocker.MagicMock(side_effect=caught.value)
            case _:
                event_log.read_events = mocker.MagicMock(return_value=[_make_usage_event("plr-quote", "plr-quote:node_0")])
                mocker.patch(f"{_MODULE}.GraphSpecAssembler.assemble_with_never_started_usage", side_effect=caught.value)

        result = assemble_tracing(pipeline_run_id="plr-quote", assemble_graph=True, assemble_usage=False)

        assert result.graph_assembly_error is not None
        assert "Input should be a valid integer" in result.graph_assembly_error
        assert traced_value not in result.graph_assembly_error

    def test_unexpected_keyerror_propagates(self, mocker: MockerFixture) -> None:
        """Programming bugs (KeyError) propagate — proves tightening from a blanket except Exception."""
        self._enable_tracing(mocker)
        mocker.patch(f"{_MODULE}.make_event_log", side_effect=KeyError("unexpected_key"))

        with pytest.raises(KeyError):
            assemble_tracing(pipeline_run_id="plr", assemble_graph=True, assemble_usage=True)

    def test_tracing_assembly_round_trips_through_json(self) -> None:
        """TracingAssembly is the Temporal activity return type; its tokens_usages discriminated union
        must survive a model_dump_json → model_validate_json round-trip (proxy for the pydantic data
        converter that carries it across the activity boundary).
        """
        usage_event = _make_usage_event("plr-roundtrip", "plr-roundtrip:node_0")
        original = TracingAssembly(tokens_usages=[usage_event.tokens_usage])

        restored = TracingAssembly.model_validate_json(original.model_dump_json())

        assert restored.graph_spec is None
        assert restored.tokens_usages == [usage_event.tokens_usage]

    def test_on_output_applies_assembled_fields(self, mocker: MockerFixture) -> None:
        self._enable_tracing(mocker)
        usage_event = _make_usage_event("plr-out", "plr-out:node_0")
        event_log = mocker.MagicMock()
        event_log.read_events = mocker.MagicMock(return_value=[usage_event])
        mocker.patch(f"{_MODULE}.make_event_log", return_value=event_log)
        sentinel_graph = GraphSpec(graph_id="sentinel", created_at=datetime.now(UTC))
        mocker.patch(f"{_MODULE}.GraphSpecAssembler.assemble_with_never_started_usage", return_value=_assembled(sentinel_graph))

        pipe_output = PipeOutput(pipeline_run_id="plr-out")
        assemble_tracing_on_output(
            pipe_output=pipe_output,
            pipeline_run_id="plr-out",
            assemble_graph=True,
            assemble_usage=True,
        )

        assert pipe_output.graph_spec == sentinel_graph
        assert pipe_output.tokens_usages == [usage_event.tokens_usage]

    def test_on_output_a_failed_read_sets_its_errors_and_keeps_the_fields_already_set(self, mocker: MockerFixture) -> None:
        self._enable_tracing(mocker)
        mocker.patch(f"{_MODULE}.make_event_log", side_effect=EventLogSetupError("DynamoDB client construction failed"))
        earlier_graph = GraphSpec(graph_id="earlier", created_at=datetime.now(UTC))
        earlier_usage = _make_usage_event("plr-kept", "plr-kept:node_0").tokens_usage
        pipe_output = PipeOutput(pipeline_run_id="plr-kept", graph_spec=earlier_graph, tokens_usages=[earlier_usage])

        assemble_tracing_on_output(pipe_output=pipe_output, pipeline_run_id="plr-kept", assemble_graph=True, assemble_usage=True)

        assert pipe_output.graph_spec == earlier_graph
        assert pipe_output.tokens_usages == [earlier_usage]
        assert pipe_output.graph_assembly_error is not None
        assert pipe_output.usage_assembly_error is not None
