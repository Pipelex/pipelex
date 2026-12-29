"""A run writes each value its graph records once: the first event to record it carries it, the others name its digest.

Each run is read through both graph builders: the graph the run returns is assembled from its events, and the in-process
tracer's is captured from its teardown. Both hold the value of every stuff their nodes name.
"""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import GraphSpec, IOSpec
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tracing.in_memory_event_log import InMemoryEventLog
from pipelex.tracing.trace_events import ControllerOutputEvent, PipeEndSkippedEvent, PipeEndSuccessEvent, PipeStartEvent

_DOCUMENT_TEXT = "The tide tables of the harbour, one page per month."

_ANSWER_PIPE = """
[pipe.answer]
type        = "PipeCompose"
description = "Answers from the document"
inputs      = { document = "Text" }
output      = "Text"
template    = "read {{ document.text|length }} characters"
"""

_SEQUENCE_BUNDLE = f"""
domain      = "values_once"
description = "Reads one document in several steps"
main_pipe   = "read_again"

[pipe.read_again]
type        = "PipeSequence"
description = "Reads the document several times"
inputs      = {{ document = "Text" }}
output      = "Text"
steps = [
  {{ pipe = "answer", result = "answer_1" }},
  {{ pipe = "answer", result = "answer_2" }},
  {{ pipe = "answer", result = "answer_3" }},
]
{_ANSWER_PIPE}"""

_PARALLEL_BUNDLE = f"""
domain      = "values_once"
description = "Reads one document in several branches"
main_pipe   = "read_in_branches"

[pipe.read_in_branches]
type            = "PipeParallel"
description     = "Reads the document in several branches"
inputs          = {{ document = "Text" }}
output          = "Composite"
add_each_output = true
branches = [
  {{ pipe = "answer", result = "answer_1" }},
  {{ pipe = "answer", result = "answer_2" }},
  {{ pipe = "answer", result = "answer_3" }},
]
{_ANSWER_PIPE}"""

_BATCH_BUNDLE = """
domain      = "values_once"
description = "Reads one document for each item"
main_pipe   = "answer_each"

[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item"
inputs           = { items = "Text[]", document = "Text" }
output           = "Text[]"
branch_pipe_code = "answer_one"
input_list_name  = "items"
input_item_name  = "item"

[pipe.answer_one]
type        = "PipeCompose"
description = "Answers the item from the document"
inputs      = { item = "Text", document = "Text" }
output      = "Text"
template    = "$item: {{ document.text|length }}"
"""

_CONDITION_BUNDLE = """
domain      = "values_once"
description = "Answers each item through a condition"
main_pipe   = "answer_each"

[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item"
inputs           = { items = "Text[]" }
output           = "Text[]"
branch_pipe_code = "route"
input_list_name  = "items"
input_item_name  = "item"

[pipe.route]
type                = "PipeCondition"
description         = "Chooses how to answer the item"
inputs              = { item = "Text" }
output              = "Text"
expression_template = "{{ item.text }}"
default_outcome     = "answer_long"

[pipe.route.outcomes]
short = "answer_short"

[pipe.answer_short]
type        = "PipeLLM"
description = "A short answer"
inputs      = { item = "Text" }
output      = "Text"
prompt      = "Answer $item in one word"

[pipe.answer_long]
type        = "PipeLLM"
description = "A long answer"
inputs      = { item = "Text" }
output      = "Text"
prompt      = "Answer $item at length"
"""

_DOCUMENT_INPUT: dict[str, Any] = {"document": {"concept": "native.Text", "content": {"text": _DOCUMENT_TEXT}}}
_ITEMS_INPUT: dict[str, Any] = {"items": {"concept": "native.Text", "content": [{"text": "one"}, {"text": "two"}]}}


def _recorded_items(event_log: InMemoryEventLog, *, pipeline_run_id: str) -> list[IOSpec]:
    """The io items the run's events record, in order."""
    io_specs: list[IOSpec] = []
    for event in event_log.read_events(pipeline_run_id):
        if isinstance(event, PipeStartEvent):
            io_specs.extend(event.input_specs)
        elif isinstance(event, PipeEndSuccessEvent | PipeEndSkippedEvent | ControllerOutputEvent) and event.output_spec is not None:
            io_specs.append(event.output_spec)
    return io_specs


async def _run(mocker: MockerFixture, *, bundle: str, inputs: dict[str, Any], run_mode: PipeRunMode) -> tuple[list[IOSpec], GraphSpec, GraphSpec]:
    """The io items the run's events record, the graph assembled from them, and the in-process tracer's graph."""
    teardown_spy = mocker.spy(GraphTracer, "teardown")
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, force_include_full_data=True)
    event_log = InMemoryEventLog()
    with scoped_event_log(event_log):
        response = await PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=run_mode).execute(
            mthds_contents=[bundle], inputs=inputs
        )
    assembled_graph = response.pipe_output.graph_spec
    assert assembled_graph is not None
    [in_process_graph] = [graph for graph in teardown_spy.spy_return_list if isinstance(graph, GraphSpec)]
    return _recorded_items(event_log, pipeline_run_id=response.pipe_output.pipeline_run_id), assembled_graph, in_process_graph


@pytest.mark.asyncio(loop_scope="class")
class TestGraphValuesWrittenOnce:
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    @pytest.mark.parametrize(
        ("bundle", "inputs"),
        [
            pytest.param(_SEQUENCE_BUNDLE, _DOCUMENT_INPUT, id="sequence"),
            pytest.param(_PARALLEL_BUNDLE, _DOCUMENT_INPUT, id="parallel"),
            pytest.param(_BATCH_BUNDLE, {**_DOCUMENT_INPUT, **_ITEMS_INPUT}, id="batch"),
        ],
    )
    async def test_each_value_is_written_by_the_first_event_recording_it(
        self, mocker: MockerFixture, bundle: str, inputs: dict[str, Any], run_mode: PipeRunMode
    ) -> None:
        io_specs, assembled_graph, in_process_graph = await _run(mocker, bundle=bundle, inputs=inputs, run_mode=run_mode)

        document_specs = [io_spec for io_spec in io_specs if io_spec.name == "document"]
        assert len(document_specs) > 2
        assert len({io_spec.digest for io_spec in document_specs}) == 1

        written_digests: set[str] = set()
        for io_spec in io_specs:
            assert io_spec.digest is not None
            assert (io_spec.data is None) == (io_spec.digest in written_digests), f"{io_spec.name}: a value is written once, the first time"
            written_digests.add(io_spec.digest)

        assert document_specs[0].digest is not None
        for graph in (assembled_graph, in_process_graph):
            assert graph.stuff_data[document_specs[0].digest] == document_specs[0].data
            assert set(graph.stuff_data) == written_digests
        assert assembled_graph.stuff_data == in_process_graph.stuff_data

    async def test_a_dry_run_condition_keeps_the_value_of_its_last_outcome(self, mocker: MockerFixture) -> None:
        """Every outcome writes the branch's one result in turn: the graph keeps the last, which the batch gathers."""
        io_specs, assembled_graph, in_process_graph = await _run(mocker, bundle=_CONDITION_BUNDLE, inputs=_ITEMS_INPUT, run_mode=PipeRunMode.DRY)

        data_by_digest: dict[str, list[Any]] = {}
        for io_spec in io_specs:
            if io_spec.digest is not None and io_spec.data is not None:
                data_by_digest.setdefault(io_spec.digest, []).append(io_spec.data)
        # Each branch's result is written once by each of the two outcomes, and not again by the condition returning it.
        twice_written = {digest: values for digest, values in data_by_digest.items() if len(values) > 1}
        assert len(twice_written) == 2
        assert all(len(values) == 2 for values in twice_written.values())

        [batch_node] = [node for node in assembled_graph.nodes if node.pipe_code == "answer_each"]
        [gathered_spec] = batch_node.node_io.outputs
        assert gathered_spec.digest is not None
        for graph in (assembled_graph, in_process_graph):
            assert {digest: graph.stuff_data[digest] for digest in data_by_digest} == {
                digest: values[-1] for digest, values in data_by_digest.items()
            }
        gathered = assembled_graph.stuff_data[gathered_spec.digest]
        assert isinstance(gathered, dict)
        assert gathered["items"] == [values[-1] for values in twice_written.values()]
