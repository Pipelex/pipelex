"""The runtime runs branches on deep copies of a run's values: what a method builds from a copy repeats the value copied."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.repeated_values import RepeatedValuesLimits, repeated_values_limits_slot
from pipelex.core.stuffs.text_content import TextContent
from pipelex.graph.stuff_io_spec import GRAPH_VALUES_SLOT
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func

_NUMBER_COUNT = 100
_ITEM_COUNT = 8
# Each branch writes the numbers once more: a few times over are allowed, one for each item are not.
_LIMITS = RepeatedValuesLimits(max_values=4 * _NUMBER_COUNT, max_characters=1_000_000)
_FUNCTIONS = "tests.integration.pipelex.pipeline.graph_values.test_graph_values_copies"

_ECHO = """
[concept.Table]
description = "Numbers"

[concept.Table.structure]
numbers = { type = "list", item_type = "integer", description = "The numbers", required = true }

[concept.Echo]
description = "A copy of a table"

[concept.Echo.structure]
quote = { type = "concept", concept_ref = "graph_copies.Table", description = "The table copied", required = true }

[pipe.echo]
type        = "PipeCompose"
description = "Copies the table into an Echo"
inputs      = { table = "Table" }
output      = "Echo"

[pipe.echo.construct]
quote = { from = "table" }

[pipe.answer]
type        = "PipeCompose"
description = "Answers small"
inputs      = { item = "Text" }
output      = "Text"
template    = "ok $item"
"""

_BATCH = f"""
domain      = "graph_copies"
description = "Works on the table for each item"
main_pipe   = "answer_each"
{_ECHO}
[pipe.answer_each]
type             = "PipeBatch"
description      = "Answers each item"
inputs           = {{ items = "Text[]", table = "Table" }}
output           = "Text[]"
branch_pipe_code = "answer_one"
input_list_name  = "items"
input_item_name  = "item"
"""


def _batch_of(*, steps: str, pipes: str = "") -> str:
    return f"""{_BATCH}
[pipe.answer_one]
type        = "PipeSequence"
description = "Copies the table, then answers the item"
inputs      = {{ item = "Text", table = "Table" }}
output      = "Text"
steps = [
{steps}
  {{ pipe = "answer", result = "answer" }},
]
{pipes}"""


_COPY_IN_BRANCH = _batch_of(steps='  { pipe = "echo", result = "echoed" },')

_RENAME_IN_BRANCH = _batch_of(steps='  { from = "table", result = "renamed" },')

_PARALLEL_IN_BRANCH = _batch_of(
    steps='  { pipe = "echo_beside", result = "both" },',
    pipes="""
[pipe.echo_beside]
type        = "PipeParallel"
description = "Copies the table beside an answer"
inputs      = { item = "Text", table = "Table" }
output      = "Composite"
branches = [
  { pipe = "echo", result = "echoed" },
  { pipe = "answer", result = "small" },
]
""",
)

_TOLERATED_FAILURE_IN_BRANCH = _batch_of(
    steps='  { pipe = "fail", result = "nothing" },\n  { pipe = "echo", result = "echoed" },',
    pipes=f"""
[pipe.fail]
type          = "PipeFunc"
description   = "Always fails"
inputs        = {{ item = "Text" }}
output        = "Text??"
function_name = "{_FUNCTIONS}.graph_copies_fail"
""",
)

_COPY_ITEM = f"""
domain      = "graph_copies"
description = "Copies each table"
main_pipe   = "echo_each"
{_ECHO}
[pipe.echo_each]
type             = "PipeBatch"
description      = "Copies each table"
inputs           = {{ tables = "Table[]" }}
output           = "Echo[]"
branch_pipe_code = "echo"
input_list_name  = "tables"
input_item_name  = "table"
"""

_FLAT = f"""
domain      = "graph_copies"
description = "Copies the table several times in a row"
main_pipe   = "copy_again"
{_ECHO}
[pipe.copy_again]
type        = "PipeSequence"
description = "Copies the table several times"
inputs      = {{ table = "Table" }}
output      = "Echo"
steps = [
{"".join(f'  {{ pipe = "echo", result = "echoed_{index}" }},{chr(10)}' for index in range(_ITEM_COUNT))}]
"""

_CONDITION = f"""
domain      = "graph_copies"
description = "Copies the table in one of many ways"
main_pipe   = "choose"
{_ECHO}
[pipe.choose]
type            = "PipeCondition"
description     = "Copies the table in the way the item names"
inputs          = {{ item = "Text", table = "Table" }}
output          = "Echo"
expression      = "item.text"
default_outcome = "way_0"

[pipe.choose.outcomes]
{"".join(f'w{index} = "way_{index}"{chr(10)}' for index in range(_ITEM_COUNT))}
""" + "".join(
    f"""
[pipe.way_{index}]
type        = "PipeSequence"
description = "One way"
inputs      = {{ table = "Table" }}
output      = "Echo"
steps       = [{{ pipe = "echo", result = "way_{index}_echo" }}]
"""
    for index in range(_ITEM_COUNT)
)

_READ_ONLY = _batch_of(
    steps='  { pipe = "count", result = "counted" },',
    pipes="""
[pipe.count]
type        = "PipeCompose"
description = "Counts the numbers"
inputs      = { table = "Table" }
output      = "Text"
template    = "{{ table.numbers|length }}"
""",
)


def _conversions(*, field: str, source: str = "table", steps_of: str = "table") -> str:
    """A sequence whose steps each build the value they read as another type than its own."""
    concept = "Entry[]" if steps_of == "entries" else "Table"
    return f"""
domain      = "graph_copies"
description = "Builds the value it reads again as another type, several times in a row"
main_pipe   = "convert_again"
{_ECHO}
[concept.Entry]
description = "A named number"

[concept.Entry.structure]
name   = {{ type = "text", description = "The name", required = true }}
number = {{ type = "integer", description = "The number", required = true }}

[concept.Reading]
description = "A named decimal number"

[concept.Reading.structure]
name   = {{ type = "text", description = "The name", required = true }}
number = {{ type = "number", description = "The number", required = true }}

[concept.Readings]
description = "Decimal numbers"

[concept.Readings.structure]
numbers = {{ type = "list", item_type = "number", description = "The numbers", required = true }}

[concept.Converted]
description = "What was read, as another type"

[concept.Converted.structure]
held = {{ {field}, description = "The value built again", required = true }}

[pipe.convert]
type        = "PipeCompose"
description = "Builds the value again"
inputs      = {{ {steps_of} = "{concept}" }}
output      = "Converted"

[pipe.convert.construct]
held = {{ from = "{source}" }}

[pipe.convert_again]
type        = "PipeSequence"
description = "Builds the value again several times"
inputs      = {{ {steps_of} = "{concept}" }}
output      = "Converted"
steps = [
{"".join(f'  {{ pipe = "convert", result = "converted_{index}" }},{chr(10)}' for index in range(_ITEM_COUNT))}]
"""


def _conversions_of_numbers(*, read_as: str) -> str:
    """A sequence whose steps each build a list of numbers again as plain numbers."""
    return f"""
domain      = "graph_copies"
description = "Builds a list of numbers again as plain numbers, several times in a row"
main_pipe   = "convert_again"

[concept.Converted]
description = "Plain numbers"

[concept.Converted.structure]
held = {{ type = "list", item_type = "number", description = "The numbers", required = true }}

[pipe.convert]
type        = "PipeCompose"
description = "Builds the numbers again"
inputs      = {{ numbers = "{read_as}" }}
output      = "Converted"

[pipe.convert.construct]
held = {{ from = "numbers" }}

[pipe.convert_again]
type        = "PipeSequence"
description = "Builds the numbers again several times"
inputs      = {{ numbers = "Number?[]" }}
output      = "Converted"
steps = [
{"".join(f'  {{ pipe = "convert", result = "converted_{index}" }},{chr(10)}' for index in range(_ITEM_COUNT))}]
"""


@pipe_func()
def graph_copies_fail(working_memory: WorkingMemory) -> TextContent:
    """Fails after emptying the structure that holds the numbers, which the run puts back."""
    table = working_memory.get_optional_stuff("table")
    assert table is not None
    vars(table.content).clear()
    msg = f"Nothing to say about {working_memory.get_stuff_as_str(name='item')}"
    raise ValueError(msg)


def _inputs(*, with_items: bool = True) -> dict[str, Any]:
    inputs: dict[str, Any] = {"table": {"concept": "graph_copies.Table", "content": {"numbers": list(range(_NUMBER_COUNT))}}}
    if with_items:
        inputs["items"] = {"concept": "native.Text", "content": [{"text": f"item {index}"} for index in range(_ITEM_COUNT)]}
    return inputs


def _runner(*, run_mode: PipeRunMode = PipeRunMode.LIVE) -> PipelexMTHDSProtocol:
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, force_include_full_data=True)
    return PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=run_mode)


def _graph_refusal(*, error: BaseException) -> RepeatedValuesOverLimitError:
    cause: BaseException | None = error
    while cause is not None and not isinstance(cause, RepeatedValuesOverLimitError):
        cause = cause.__cause__
    assert isinstance(cause, RepeatedValuesOverLimitError), error
    return cause


@pytest.mark.asyncio(loop_scope="class")
class TestGraphValuesCopies:
    @pytest.mark.parametrize(
        ("bundle", "with_items"),
        [
            pytest.param(_FLAT, False, id="no-copy"),
            pytest.param(_COPY_IN_BRANCH, True, id="batch"),
            pytest.param(_RENAME_IN_BRANCH, True, id="binding-in-batch"),
            pytest.param(_PARALLEL_IN_BRANCH, True, id="parallel-in-batch"),
            pytest.param(_TOLERATED_FAILURE_IN_BRANCH, True, id="tolerated-failure-in-batch"),
        ],
    )
    async def test_a_value_copied_in_every_branch_counts_as_it_does_with_no_branch(
        self, mocker: MockerFixture, bundle: str, with_items: bool
    ) -> None:
        """The numbers are written once for each branch, as they are once for each step of a plain sequence."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _runner().execute(mthds_contents=[bundle], inputs=_inputs(with_items=with_items))

        refusal = _graph_refusal(error=exc_info.value)
        assert refusal.slot == GRAPH_VALUES_SLOT
        assert refusal.unit == "values"

    async def test_an_item_copied_in_its_branch_counts_as_an_item_of_the_list(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)
        tables = [{"numbers": list(range(_NUMBER_COUNT))} for _ in range(_ITEM_COUNT)]

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _runner().execute(mthds_contents=[_COPY_ITEM], inputs={"tables": {"concept": "graph_copies.Table", "content": tables}})

        assert _graph_refusal(error=exc_info.value).slot == GRAPH_VALUES_SLOT

    @pytest.mark.parametrize(
        ("bundle", "reads_entries"),
        [
            pytest.param(_conversions(field='type = "concept", concept_ref = "graph_copies.Readings"'), False, id="structure-as-another"),
            pytest.param(_conversions(field='type = "list", item_type = "number"', source="table.numbers"), False, id="list-of-another-type"),
            pytest.param(
                _conversions(
                    field='type = "list", item_type = "concept", item_concept_ref = "graph_copies.Reading"', source="entries", steps_of="entries"
                ),
                True,
                id="items-as-another-structure",
            ),
        ],
    )
    async def test_a_value_built_again_as_another_type_counts_as_a_copy(self, mocker: MockerFixture, bundle: str, reads_entries: bool) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)
        inputs: dict[str, Any] = _inputs(with_items=False)
        if reads_entries:
            entries = [{"name": f"entry {index}", "number": index} for index in range(_NUMBER_COUNT)]
            inputs = {"entries": {"concept": "graph_copies.Entry", "content": entries}}

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _runner().execute(mthds_contents=[bundle], inputs=inputs)

        refusal = _graph_refusal(error=exc_info.value)
        assert refusal.slot == GRAPH_VALUES_SLOT
        assert refusal.unit == "values"

    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_conversions_of_numbers(read_as="Number[]"), id="read-without-gaps"),
            pytest.param(_conversions_of_numbers(read_as="Anything"), id="read-with-gaps"),
        ],
    )
    async def test_a_list_missing_an_item_counts_as_a_copy_each_time_it_is_built_again(self, mocker: MockerFixture, bundle: str) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)
        numbers: list[dict[str, Any]] = [{"number": number} for number in range(_NUMBER_COUNT)]
        numbers[5] = {"_absent": True, "variable_name": "numbers", "kind": "not_provided", "reason": "Nobody gave it"}

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _runner().execute(mthds_contents=[bundle], inputs={"numbers": {"concept": "native.Number", "content": numbers}})

        refusal = _graph_refusal(error=exc_info.value)
        assert refusal.slot == GRAPH_VALUES_SLOT
        assert refusal.unit == "values"

    async def test_a_dry_run_counts_the_copies_of_every_outcome(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)
        inputs = {**_inputs(with_items=False), "item": {"concept": "native.Text", "content": {"text": "w1"}}}

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _runner(run_mode=PipeRunMode.DRY).execute(mthds_contents=[_CONDITION], inputs=inputs)

        assert _graph_refusal(error=exc_info.value).slot == GRAPH_VALUES_SLOT

    async def test_a_batch_whose_branches_only_read_the_value_completes(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=_LIMITS)

        response = await _runner().execute(mthds_contents=[_READ_ONLY], inputs=_inputs())

        answers = response.pipe_output.main_stuff.as_list_of_fixed_content_type(item_type=TextContent).items
        assert [answer.text for answer in answers] == [f"ok item {index}" for index in range(_ITEM_COUNT)]
