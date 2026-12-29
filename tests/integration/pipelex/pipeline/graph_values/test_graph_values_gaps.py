"""A run's graph keeps the gaps of a list and their reasons, whichever pipe records the list first and however it reads it.

A pipe reading a list as `Text[]` is handed the items that exist, under the digest of the list with its gaps.
"""

from typing import Any, cast

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.graph.graph_tracer import GraphTracer
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

_REASON = "The second letter never came."

_BUNDLE = """
domain = "graph_of_gaps"
description = "Read letters, one of which is missing, with their gaps and without them"
main_pipe = "read_letters"

[pipe.stamp]
type = "PipeCompose"
description = "Stamps a letter"
inputs = {{ letter = "Text" }}
output = "Text"
template = "stamped {{{{ letter }}}}"

[pipe.stamp_existing]
type = "PipeBatch"
description = "Stamps the letters that exist"
inputs = {{ letters = "Text[]" }}
output = "Text[]"
branch_pipe_code = "stamp"
input_list_name = "letters"
input_item_name = "letter"

[pipe.stamp_every]
type = "PipeBatch"
description = "Stamps every letter in its place"
inputs = {{ letters = "Text?[]" }}
output = "Text?[]"
branch_pipe_code = "stamp"
input_list_name = "letters"
input_item_name = "letter"

[pipe.stamp_beside]
type = "PipeBatch"
description = "Stamps every letter beside the letters that exist"
inputs = {{ {two_names} }}
output = "Text?[]"
branch_pipe_code = "stamp_one_beside"
input_list_name = "letters"
input_item_name = "letter"

[pipe.stamp_one_beside]
type = "PipeCompose"
description = "Stamps a letter beside the letters that exist"
inputs = {{ letter = "Text", existing = "Text[]" }}
output = "Text"
template = "stamped {{{{ letter }}}} of {{{{ existing.items | length }}}}"

[pipe.read_letters]
type = "PipeSequence"
description = "Reads the letters both ways"
inputs = {{ letters = "Text?[]" }}
output = "Text?[]"
steps = [
  {{ pipe = "{first_reader}", result = "first_stamps" }},
  {{ pipe = "{last_reader}", result = "last_stamps" }},
  {{ pipe = "stamp_every", result = "stamps" }},
]
"""
_EXISTING_FIRST = 'existing = "Text[]", letters = "Text?[]"'
_EXISTING_LAST = 'letters = "Text?[]", existing = "Text[]"'


def _letters() -> ListContent[StuffContent]:
    gap = GapContent(record=AbsenceRecord(variable_name="letters", kind=AbsenceKind.NOT_PROVIDED, reason=_REASON))
    return ListContent[StuffContent](items=[TextContent(text="one"), gap, TextContent(text="three")])


def _reasons_of_gaps(*, graph: GraphSpec, digest: str) -> list[str | None]:
    recorded = cast("dict[str, Any]", graph.stuff_data[digest])
    return [item.get("reason") for item in recorded["items"]]


@pytest.mark.asyncio(loop_scope="class")
class TestGraphValuesGaps:
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    @pytest.mark.parametrize(
        ("pipe_code", "first_reader", "last_reader", "two_names"),
        [
            pytest.param("read_letters", "stamp_existing", "stamp_every", _EXISTING_LAST, id="the reader without gaps first"),
            pytest.param("read_letters", "stamp_every", "stamp_existing", _EXISTING_LAST, id="the reader with gaps first"),
            pytest.param("stamp_beside", "stamp_every", "stamp_existing", _EXISTING_FIRST, id="two names, without gaps first"),
            pytest.param("stamp_beside", "stamp_every", "stamp_existing", _EXISTING_LAST, id="two names, with gaps first"),
        ],
    )
    async def test_the_graph_keeps_each_gap_with_its_reason(
        self, mocker: MockerFixture, run_mode: PipeRunMode, pipe_code: str, first_reader: str, last_reader: str, two_names: str
    ) -> None:
        teardown_spy = mocker.spy(GraphTracer, "teardown")
        letters = StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT), content=_letters(), name="letters"
        )
        memory = WorkingMemoryFactory.make_from_single_stuff(stuff=letters)
        if pipe_code == "stamp_beside":
            memory.set_alias(alias="existing", target="letters")
        execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, force_include_full_data=True)

        response = await PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=run_mode).execute(
            pipe_code=pipe_code,
            mthds_contents=[_BUNDLE.format(first_reader=first_reader, last_reader=last_reader, two_names=two_names)],
            inputs=memory,
        )

        assembled_graph = response.pipe_output.graph_spec
        assert assembled_graph is not None
        [in_process_graph] = [graph for graph in teardown_spy.spy_return_list if isinstance(graph, GraphSpec)]
        [entry_node] = [node for node in assembled_graph.nodes if node.pipe_code == pipe_code]
        digests = {io_spec.digest for io_spec in entry_node.node_io.inputs}
        assert len(digests) == 1
        for graph in (assembled_graph, in_process_graph):
            for digest in digests:
                assert digest is not None
                assert _reasons_of_gaps(graph=graph, digest=digest) == [None, _REASON, None]
