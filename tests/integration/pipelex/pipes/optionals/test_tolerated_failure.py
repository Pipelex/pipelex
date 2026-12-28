"""An output declared `??`: the pipe's own failure becomes an absence that carries the failure's problem, and the run goes on."""

import contextlib
import json
from typing import cast

import pytest
from mthds.protocol.absence import AbsenceDocument
from mthds.protocol.problem.registry import CORE_CODE_SPECS, CoreCode
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.config import get_config
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import PipelexProblem, ProblemView
from pipelex.graph.graphspec import NodeStatus
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_operators.func.exceptions import PipeFuncRaisedError
from pipelex.pipe_run.failure_tolerance import FAILURE_TOLERATED_MESSAGE
from pipelex.pipe_run.pipe_router import PipeRouter
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, RunState
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_hub import scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func
from pipelex.system.telemetry.otel_constants import LangfuseSpanAttr, SpanOutcome
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tracing.graphspec_assembler import GraphSpecAssembler
from pipelex.tracing.in_memory_event_log import InMemoryEventLog

_MODULE = "tests.integration.pipelex.pipes.optionals.test_tolerated_failure"

# What the function raises, or holds, that must never reach a caller: the text of its own error may quote anything.
_SECRET = "jane.doe@acme.com"

_BUNDLE = f"""
domain = "tolerated"
description = "Flows whose first step may fail"
main_pipe = "main"

[pipe.fragile]
type = "PipeFunc"
description = "Fails on the word 'bad' and on the word 'forbidden'"
inputs = {{ source = "Text" }}
output = "Text??"
function_name = "{_MODULE}.tolerated_fragile"

[pipe.fragile_plain]
type = "PipeFunc"
description = "The same, tolerating nothing"
inputs = {{ source = "Text" }}
output = "Text"
function_name = "{_MODULE}.tolerated_fragile"

[pipe.list_words]
type = "PipeFunc"
description = "Splits the source into its words"
inputs = {{ source = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.tolerated_list_words"

[pipe.guard]
type = "PipeFunc"
description = "Handles the absence of the first step's result"
inputs = {{ first = "Text?" }}
output = "Text"
function_name = "{_MODULE}.tolerated_guard"

[pipe.follow]
type = "PipeFunc"
description = "Reads the first step's result as a plain input"
inputs = {{ first = "Text" }}
output = "Text"
function_name = "{_MODULE}.tolerated_follow"

[pipe.insist]
type = "PipeFunc"
description = "Reads the first step's result as a forced input"
inputs = {{ first = "Text!" }}
output = "Text"
function_name = "{_MODULE}.tolerated_follow"
"""

_GUARDED = """
[pipe.main]
type = "PipeSequence"
description = "The failure is tolerated by the step and handled by the next one"
inputs = { source = "Text" }
output = "Text"
steps = [
    { pipe = "fragile", result = "first" },
    { pipe = "guard", result = "report" },
]
"""

_SKIPPED = """
[pipe.main]
type = "PipeSequence"
description = "The failure is tolerated by the step and skips the next one"
inputs = { source = "Text" }
output = "Text?"
steps = [
    { pipe = "fragile", result = "first" },
    { pipe = "follow", result = "report" },
]
"""

_TWO_ABSENT_INPUTS = f"""
[pipe.follow_both]
type = "PipeFunc"
description = "Reads what the caller may leave out, then the first result"
inputs = {{ hint = "Text", first = "Text" }}
output = "Text"
function_name = "{_MODULE}.tolerated_follow"

[pipe.main]
type = "PipeSequence"
description = "The last step is skipped for an input left out and for a failure"
inputs = {{ source = "Text", hint = "Text?" }}
output = "Text?"
steps = [
    {{ pipe = "fragile", result = "first" }},
    {{ pipe = "follow_both", result = "report" }},
]
"""

_SAME_FAILURE_AGAIN = f"""
[pipe.follow_either]
type = "PipeFunc"
description = "Reads both results"
inputs = {{ other = "Text", first = "Text" }}
output = "Text"
function_name = "{_MODULE}.tolerated_follow"

[pipe.main]
type = "PipeSequence"
description = "A step fails, another does, then the first fails again in the same way"
inputs = {{ source = "Text" }}
output = "Text?"
steps = [
    {{ pipe = "fragile", result = "first" }},
    {{ pipe = "fragile", result = "other" }},
    {{ pipe = "fragile", result = "first" }},
    {{ pipe = "follow_either", result = "report" }},
]
"""

_FORCED = """
[pipe.main]
type = "PipeSequence"
description = "The failure is tolerated by the step and refused by the next one"
inputs = { source = "Text" }
output = "Text"
steps = [
    { pipe = "fragile", result = "first" },
    { pipe = "insist", result = "report" },
]
"""

_TOLERANT_SEQUENCE = """
[pipe.main]
type = "PipeSequence"
description = "The sequence tolerates the failure of any of its steps"
inputs = { source = "Text" }
output = "Text??"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "fragile_plain", result = "first" },
    { pipe = "follow", result = "report" },
]
"""

_NESTED_TOLERANT_SEQUENCE = """
[pipe.attempt]
type = "PipeSequence"
description = "Stores a list and a value besides its result, then fails"
inputs = { source = "Text" }
output = "Text??"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "fragile_plain", result = "first" },
]

[pipe.main]
type = "PipeSequence"
description = "Goes on after the attempt"
inputs = { source = "Text" }
output = "Text"
steps = [
    { pipe = "attempt", result = "attempted" },
    { pipe = "guard", result = "report" },
]
"""

_TOLERANT_OVER_BRANCHES = """
[pipe.last_step]
type = "PipeSequence"
description = "Fails in its only step"
inputs = { source = "Text" }
output = "Text"
steps = [{ pipe = "fragile_plain", result = "text" }]

[pipe.both]
type = "PipeParallel"
description = "Fails in both of its branches, one of them nested"
inputs = { source = "Text" }
output = "Composite"
branches = [
    { pipe = "last_step", result = "nested" },
    { pipe = "fragile_plain", result = "direct" },
]

[pipe.main]
type = "PipeSequence"
description = "Tolerates what fails in the branches of its step"
inputs = { source = "Text" }
output = "Composite??"
steps = [{ pipe = "both", result = "composite" }]
"""

_INTOLERANT = """
[pipe.main]
type = "PipeSequence"
description = "Nothing tolerates the failure"
inputs = { source = "Text" }
output = "Text?"
steps = [
    { pipe = "fragile_plain", result = "first" },
    { pipe = "follow", result = "report" },
]
"""

_PARALLEL = """
[pipe.main]
type = "PipeParallel"
description = "One branch fails, the other one gives its result"
inputs = { source = "Text" }
output = "Composite"
branches = [
    { pipe = "fragile", result = "first" },
    { pipe = "list_words", result = "words" },
]
add_each_output = true
"""

_CONDITION = """
[pipe.main]
type = "PipeCondition"
description = "The chosen outcome fails"
inputs = { source = "Text" }
output = "Text??"
expression = "'go'"
default_outcome = "fail"

[pipe.main.outcomes]
go = "fragile_plain"
"""

_TWO_BRANCHES_FAIL = """
[pipe.refused]
type = "PipeFunc"
description = "Is refused for security"
inputs = { source = "Text" }
output = "Text"
function_name = "MODULE.tolerated_refused"

[pipe.main]
type = "PipeParallel"
description = "The first branch fails, and the second one is refused for security"
inputs = { source = "Text" }
output = "Composite??"
branches = [
    { pipe = "fragile_plain", result = "first" },
    { pipe = "refused", result = "second" },
]
""".replace("MODULE", _MODULE)

_NESTED_BRANCHES_FAIL = """
[pipe.refused]
type = "PipeFunc"
description = "Is refused for security"
inputs = { source = "Text" }
output = "Text"
function_name = "MODULE.tolerated_refused"

[pipe.inner]
type = "PipeParallel"
description = "The first branch fails, and the second one is refused for security"
inputs = { source = "Text" }
output = "Composite"
branches = [
    { pipe = "fragile_plain", result = "first" },
    { pipe = "refused", result = "second" },
]

[pipe.main]
type = "PipeParallel"
description = "Both branches fail, the first one with the failure that stands in place of the refusal"
inputs = { source = "Text" }
output = "Composite??"
branches = [
    { pipe = "inner", result = "both" },
    { pipe = "fragile_plain", result = "other" },
]
""".replace("MODULE", _MODULE)

_EMPTY_EXPRESSION = """
[pipe.main]
type = "PipeCondition"
description = "The expression renders nothing"
inputs = { source = "Text" }
output = "Text??"
expression = "''"
default_outcome = "fail"

[pipe.main.outcomes]
go = "fragile_plain"
"""

_CHANGED_IN_PLACE = """
[pipe.scribble]
type = "PipeFunc"
description = "Changes its input in place, then fails"
inputs = { source = "Text" }
output = "Text??"
function_name = "MODULE.tolerated_scribble"

[pipe.main]
type = "PipeSequence"
description = "Goes on after the function that changed its input"
inputs = { source = "Text" }
output = "Text"
steps = [
    { pipe = "scribble", result = "first" },
    { pipe = "guard", result = "report" },
]
""".replace("MODULE", _MODULE)

_LONG_SOURCE = """
[pipe.main]
type = "PipeFunc"
description = "Reads a text of a minimum length"
inputs = { source = { concept = "Text", min_length = 20 } }
output = "Text??"
function_name = "MODULE.tolerated_fragile"
""".replace("MODULE", _MODULE)

_ASKED_FOR_SEVERAL = """
[pipe.write]
type = "PipeLLM"
description = "Writes a line, or several when asked"
inputs = { source = "Text" }
output = "Text??"
prompt = "Write a line about $source"

[pipe.main]
type = "PipeSequence"
description = "Asks a tolerant pipe for several items"
inputs = { source = "Text" }
output = "Text[]"
steps = [{ pipe = "write", nb_output = 2, result = "lines" }]
"""


class _CarrierError(PipelexError):
    """Carries a problem recovered across a process boundary, as a host's carrier does."""

    error_code = CoreCode.RUNTIME_UNEXPECTED

    def __init__(self, *, problem: PipelexProblem):
        super().__init__("recovered")
        self.problem = problem

    @override
    def recovered_problem(self) -> PipelexProblem | None:
        return self.problem


@pipe_func()
def tolerated_fragile(working_memory: WorkingMemory) -> TextContent:
    source = working_memory.get_stuff_as_str(name="source")
    if source == "bad":
        raise ValueError(_SECRET)
    if source == "forbidden":
        msg = "This address is not one a run may read"
        raise SsrfBlockedError(msg)
    if source == "remote":
        far_failure = PipeFuncRaisedError("raised on the far side")
        far_failure.__cause__ = ValueError(_SECRET)
        raise _CarrierError(problem=far_failure.to_problem(view=ProblemView.OPERATOR)) from ConnectionError("the transport's own")
    return TextContent(text=f"read {source}")


@pipe_func()
def tolerated_refused(working_memory: WorkingMemory) -> TextContent:
    msg = f"This address is not one a run may read, whatever the source of {len(working_memory.root)} inputs"
    raise SsrfBlockedError(msg)


@pipe_func()
def tolerated_scribble(working_memory: WorkingMemory) -> TextContent:
    working_memory.get_stuff_as_text(name="source").text = "scribbled"
    msg = "failed after the change"
    raise ValueError(msg)


@pipe_func()
def tolerated_list_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=word) for word in working_memory.get_stuff_as_str(name="source").split()])


@pipe_func()
def tolerated_guard(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text="nothing to report" if working_memory.get_optional_stuff(name="first") is None else "all good")


@pipe_func()
def tolerated_follow(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text=f"follows {working_memory.get_stuff_as_str(name='first')}")


async def _execute(main: str, *, source: str = "bad") -> PipelexRunResultExecute:  # kw-only: ignore
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, force_include_full_data=True)
    runner = PipelexMTHDSProtocol(execution_config=execution_config)
    return await runner.execute(mthds_contents=[_BUNDLE + main], inputs={"source": source})


def _check_failed_document(*, record: AbsenceRecord, producing_pipe: str, failed_pipe: str, path: list[str]) -> None:
    """The record is the standard's absence document of a failure, in the caller's view, whole and with nothing more."""
    document = record.as_document()
    parsed = AbsenceDocument.model_validate(document)
    assert parsed.kind == AbsenceKind.FAILED
    assert record.producing_pipe == producing_pipe
    assert record.problem is not None
    assert record.reason == record.problem.detail
    problem = document["problem"]
    assert problem["code"] == CoreCode.PIPE_FUNCTION_RAISED
    assert problem["location"] == {"pipe": failed_pipe, "path": path}
    assert not {"status", "diagnostics", "pipeline_run_id", "request_id"} & problem.keys()
    written = json.dumps(document)
    assert "null" not in written
    assert _SECRET not in written


@pytest.mark.asyncio(loop_scope="class")
class TestToleratedFailure:
    async def test_the_next_step_handles_the_absence(self, caplog: pytest.LogCaptureFixture):
        response = await _execute(_GUARDED)

        assert response.state == RunState.COMPLETED
        assert response.pipe_output.main_stuff.as_text.require_text() == "nothing to report"
        first = response.pipe_output.working_memory.get_optional_absence("first")
        assert first is not None
        _check_failed_document(record=first, producing_pipe="fragile", failed_pipe="fragile", path=["main", "fragile"])

        # The run's trace keeps the pipe that failed, under a run and a sequence that did not.
        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        nodes = {node.pipe_code: node for node in graph_spec.nodes}
        assert nodes["fragile"].status == NodeStatus.FAILED
        assert nodes["fragile"].error is not None
        assert nodes["fragile"].error.code == CoreCode.PIPE_FUNCTION_RAISED
        assert nodes["guard"].status == NodeStatus.SUCCEEDED
        assert nodes["main"].status == NodeStatus.SUCCEEDED
        assert _SECRET not in nodes["fragile"].error.model_dump_json()

        (tolerated,) = [record for record in caplog.records if FAILURE_TOLERATED_MESSAGE in record.getMessage()]
        # The absence holds no diagnostics: the line names the class of what the function raised, and never its text.
        assert "ValueError" in str(tolerated.__dict__)
        assert _SECRET not in str(tolerated.__dict__)

    async def test_the_line_names_the_class_raised_across_a_process_boundary(self, caplog: pytest.LogCaptureFixture):
        await _execute(_GUARDED, source="remote")

        (tolerated,) = [record for record in caplog.records if FAILURE_TOLERATED_MESSAGE in record.getMessage()]
        assert "ValueError" in str(tolerated.__dict__)
        assert "ConnectionError" not in str(tolerated.__dict__)
        assert _SECRET not in str(tolerated.__dict__)

    async def test_a_memory_that_cannot_be_kept_fails_the_step_it_was_kept_for(self, mocker: MockerFixture):
        mocker.patch.object(WorkingMemory, "take_snapshot", side_effect=TypeError("cannot copy a lock"))
        failing = mocker.spy(PipeRouter, "_after_failing_run")

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(_GUARDED, source="good")

        location = exc_info.value.to_problem(view=ProblemView.CALLER).location
        assert location is not None
        assert location.pipe == "fragile"
        assert [call.args[1].pipe.code for call in failing.call_args_list] == ["fragile", "main"]

    async def test_a_tolerated_failure_is_observed_as_a_failure(self, mocker: MockerFixture):
        """The host's observer and the pipe's span are told that the pipe failed. Only the trace's outcome is the completed run's."""
        failing = mocker.spy(PipeRouter, "_after_failing_run")
        successful = mocker.spy(PipeRouter, "_after_successful_run")
        span_error = mocker.spy(PipeAbstract, "_end_pipe_span_error")

        await _execute(_GUARDED)

        assert [call.args[1].pipe.code for call in failing.call_args_list] == ["fragile"]
        assert [call.args[1].pipe.code for call in successful.call_args_list] == ["guard", "main"]
        assert [call.kwargs["is_tolerated"] for call in span_error.call_args_list] == [True]

    @pytest.mark.parametrize(("source", "trace_outcome"), [("bad", SpanOutcome.SUCCESS), ("forbidden", SpanOutcome.FAILURE)])
    async def test_the_trace_ends_as_the_run_does(self, mocker: MockerFixture, source: str, trace_outcome: SpanOutcome):
        """The main pipe itself fails: its span is in error either way, and the trace succeeds when the failure is tolerated."""
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        mocker.patch.object(TelemetryManagerAbstract, "get_instance_tracer", return_value=provider.get_tracer("test"))
        mocker.patch("pipelex.pipeline.pipeline_run_setup.get_otel_tracer", return_value=provider.get_tracer("test"))
        mocker.patch.object(TelemetryManagerAbstract, "get_langfuse_enabled", return_value=True)

        with contextlib.suppress(PipelineExecutionError):
            await _execute(_TOLERANT_SEQUENCE, source=source)

        (root_attributes,) = [span.attributes for span in exporter.get_finished_spans() if LangfuseSpanAttr.TRACE_OUTCOME in (span.attributes or {})]
        assert root_attributes is not None
        assert root_attributes[LangfuseSpanAttr.OBSERVATION_OUTCOME] == SpanOutcome.FAILURE
        assert root_attributes[LangfuseSpanAttr.TRACE_OUTCOME] == trace_outcome

    async def test_a_value_leaves_nothing_absent(self):
        response = await _execute(_GUARDED, source="good")

        assert response.pipe_output.main_stuff.as_text.require_text() == "all good"
        assert response.pipe_output.working_memory.absences == {}

    async def test_a_plain_reader_is_skipped_and_points_back_to_the_failure(self):
        response = await _execute(_SKIPPED)

        assert response.state == RunState.COMPLETED
        report = response.pipe_output.working_memory.resolve_main_stuff()
        assert isinstance(report, AbsenceRecord)
        assert report.kind == AbsenceKind.SKIPPED
        _check_failed_document(record=report.origin(), producing_pipe="fragile", failed_pipe="fragile", path=["main", "fragile"])
        AbsenceDocument.model_validate(report.as_document())

        # The run's result carries the absence in the same form wherever it is written.
        dumped = json.loads(json.dumps(response.pipe_output.working_memory.smart_dump()))
        assert dumped["absences"]["report"] == report.as_document()

    @pytest.mark.parametrize(
        ("bundle", "skipped_pipe"),
        [
            pytest.param(_TWO_ABSENT_INPUTS, "follow_both", id="the other one was left out"),
            pytest.param(_SAME_FAILURE_AGAIN, "follow_either", id="the other one failed in between"),
        ],
    )
    async def test_a_skipped_pipe_names_the_latest_failure_among_its_absent_inputs(self, bundle: str, skipped_pipe: str):
        response = await _execute(bundle)

        report = response.pipe_output.working_memory.resolve_main_stuff()
        assert isinstance(report, AbsenceRecord)
        assert report.upstream is not None
        assert report.upstream.variable_name == "first"
        assert "'first'" in report.reason
        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        assert [node.skip_reason for node in graph_spec.nodes if node.pipe_code == skipped_pipe] == [report.reason]

    async def test_a_forced_reader_fails_the_run(self):
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(_FORCED)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PIPE_FORCED_INPUT_ABSENT

    async def test_a_controller_tolerates_the_failure_of_a_step_and_stops_there(self):
        response = await _execute(_TOLERANT_SEQUENCE)

        assert response.state == RunState.COMPLETED
        memory = response.pipe_output.working_memory
        result = memory.resolve_main_stuff()
        assert isinstance(result, AbsenceRecord)
        _check_failed_document(record=result, producing_pipe="main", failed_pipe="fragile_plain", path=["main", "fragile_plain"])
        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        assert "follow" not in {node.pipe_code for node in graph_spec.nodes}

    async def test_what_a_failed_controller_would_have_stored_is_resolved(self):
        """The caller's analyses count those names as stored, so a later step may read them: nothing the steps stored is kept."""
        response = await _execute(_NESTED_TOLERANT_SEQUENCE)

        assert response.pipe_output.main_stuff.as_text.require_text() == "nothing to report"
        memory = response.pipe_output.working_memory
        words = memory.get_stuff("words").content
        assert isinstance(words, ListContent)
        assert cast("ListContent[TextContent]", words).items == []
        first = memory.get_optional_absence("first")
        assert first is not None
        assert first.kind == AbsenceKind.FAILED
        assert memory.get_stuff_as_str(name="source") == "bad"

    @pytest.mark.parametrize(
        ("bundle", "failed_pipes"),
        [
            (_GUARDED, {"fragile"}),
            (_TOLERANT_SEQUENCE, {"main", "fragile_plain"}),
            (_NESTED_TOLERANT_SEQUENCE, {"attempt", "fragile_plain"}),
            (_TOLERANT_OVER_BRANCHES, {"main", "both", "last_step", "fragile_plain"}),
        ],
        ids=["a step", "a leaf of a sequence", "a leaf of a nested sequence", "nested controllers and branches"],
    )
    async def test_the_graph_of_a_completed_run_holds_no_stack_trace(self, bundle: str, failed_pipes: set[str]):
        """A leaf fails before the pipe above it tolerates its failure, so every failed node below that one is concerned."""
        response = await _execute(bundle)

        assert response.state == RunState.COMPLETED
        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        failed_nodes = [node for node in graph_spec.nodes if node.status == NodeStatus.FAILED]
        assert {node.pipe_code for node in failed_nodes} == failed_pipes
        assert all(node.error is not None and node.error_stack is None for node in failed_nodes)
        assert _SECRET not in graph_spec.to_json()

    async def test_a_run_that_fails_after_tolerating_a_failure_keeps_its_stack_traces(self, mocker: MockerFixture):
        event_log = InMemoryEventLog()
        emit = mocker.spy(event_log, "emit")
        with scoped_event_log(event_log), pytest.raises(PipelineExecutionError):
            await _execute(_FORCED)

        run_id = emit.call_args.args[0].pipeline_run_id
        graph_spec = GraphSpecAssembler.assemble(events=event_log.read_events(run_id), graph_id=run_id)
        stacks = {node.pipe_code: node.error_stack for node in graph_spec.nodes if node.status == NodeStatus.FAILED}
        assert stacks.keys() == {"main", "insist", "fragile"}
        assert all(stacks.values())
        assert _SECRET in str(stacks["fragile"])

    async def test_no_marker_means_the_run_fails(self):
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(_INTOLERANT)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PIPE_FUNCTION_RAISED

    async def test_a_branch_of_a_parallel_is_tolerated(self):
        response = await _execute(_PARALLEL)

        assert response.state == RunState.COMPLETED
        first = response.pipe_output.working_memory.get_optional_absence("first")
        assert first is not None
        assert first.kind == AbsenceKind.FAILED

    async def test_a_condition_tolerates_its_outcome(self):
        response = await _execute(_CONDITION)

        result = response.pipe_output.working_memory.resolve_main_stuff()
        assert isinstance(result, AbsenceRecord)
        _check_failed_document(record=result, producing_pipe="main", failed_pipe="fragile_plain", path=["main", "fragile_plain"])

    async def test_a_security_refusal_is_never_tolerated_whatever_wraps_it(self):
        """A function's own error reports `pipe.function_raised`, which is tolerable, and here it wraps a refusal."""
        with pytest.raises(PipelineExecutionError):
            await _execute(_GUARDED, source="forbidden")

    async def test_a_failure_never_hides_the_security_refusal_of_a_sibling_branch(self):
        """A parallel fails with the first of its branches' failures, which here is tolerable and stands in place of a refusal."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(_TWO_BRANCHES_FAIL)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PIPE_FUNCTION_RAISED

    async def test_nor_the_security_refusal_of_a_branch_nested_in_a_sibling(self):
        with pytest.raises(PipelineExecutionError):
            await _execute(_NESTED_BRANCHES_FAIL)

    async def test_a_main_condition_tolerates_its_own_empty_expression(self):
        """Evaluating the expression is the condition's run, not a check of the request, at the entry as when nested."""
        response = await _execute(_EMPTY_EXPRESSION)

        result = response.pipe_output.working_memory.resolve_main_stuff()
        assert isinstance(result, AbsenceRecord)
        assert result.problem is not None
        assert result.problem.code == CoreCode.PIPE_CONDITION_UNMATCHED

    async def test_what_a_function_changed_in_place_before_failing_is_put_back(self):
        response = await _execute(_CHANGED_IN_PLACE, source="as sent")

        assert response.pipe_output.working_memory.get_stuff_as_str(name="source") == "as sent"

    async def test_a_refusal_of_what_the_caller_sent_is_never_tolerated(self):
        """The main pipe's own checks refuse the request before any pipe starts, so its `??` does not turn that into a result."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(_LONG_SOURCE)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_INVALID
        assert CORE_CODE_SPECS[CoreCode.INPUT_INVALID].tolerable

    async def test_the_method_validates(self):
        for main in (_GUARDED, _SKIPPED, _FORCED, _TOLERANT_SEQUENCE, _NESTED_TOLERANT_SEQUENCE, _PARALLEL, _CONDITION, _ASKED_FOR_SEVERAL):
            await validate_bundle(mthds_contents=[_BUNDLE + main])

    async def test_a_dry_run_never_calls_the_function(self):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY)

        response = await runner.execute(mthds_contents=[_BUNDLE + _GUARDED], inputs={"source": "bad"})

        assert response.pipe_output.working_memory.absences == {}
