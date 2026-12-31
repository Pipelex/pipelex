"""A batch over a pipe giving one value returns one slot per item, a gap standing where an item gave nothing."""

from collections.abc import Generator
from typing import TYPE_CHECKING, Any, cast

import pytest
from mthds.protocol.absence import AbsenceKind, is_absence_document
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.exceptions import StuffContentTypeError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView, make_problem
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.pipe_operators.func.pipe_func import PipeFunc
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, RunState
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.registries.func_registry import pipe_func
from tests.helpers.recovered_problem import RecoveredProblemError

if TYPE_CHECKING:
    from pipelex.core.stuffs.stuff_content import StuffContent

_MODULE = "tests.integration.pipelex.pipes.controller.pipe_batch.test_pipe_batch_slots"

_BUNDLE = f"""
domain = "batch_slots"
description = "Batches whose items may give nothing"
main_pipe = "main"

[pipe.read_word]
type = "PipeFunc"
description = "Fails on the word 'bad', and finds the account out of credit on the word 'broke'"
inputs = {{ word = "Text" }}
output = "Text??"
function_name = "{_MODULE}.batch_slots_read_word"

[pipe.shout]
type = "PipeFunc"
description = "Shouts a word"
inputs = {{ word = "Text" }}
output = "Text"
function_name = "{_MODULE}.batch_slots_shout"

[pipe.keep_word]
type = "PipeCondition"
description = "Keeps every word but 'skip'"
inputs = {{ word = "Text" }}
output = "Text?"
expression = "'skip' if word.text == 'skip' else 'keep'"
default_outcome = "continue"
outcomes = {{ keep = "shout" }}

[pipe.keep_or_read]
type = "PipeCondition"
description = "Skips the word 'skip', and reads every other one, which may fail"
inputs = {{ word = "Text" }}
output = "Text??"
expression = "'skip' if word.text == 'skip' else 'read'"
default_outcome = "continue"
outcomes = {{ read = "read_word" }}

[pipe.spell]
type = "PipeFunc"
description = "Gives the letters of a word"
inputs = {{ word = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.batch_slots_spell"

[pipe.count]
type = "PipeFunc"
description = "Counts the words it is given"
inputs = {{ words = "Text[]" }}
output = "Text"
function_name = "{_MODULE}.batch_slots_count"

[pipe.read_words]
type = "PipeBatch"
description = "Reads every word"
inputs = {{ words = "Text[]" }}
output = "Text?[]"
branch_pipe_code = "read_word"
input_list_name = "words"
input_item_name = "word"
"""

_READ = """
[pipe.main]
type = "PipeSequence"
description = "Reads every word"
inputs = { words = "Text[]" }
output = "Text?[]"
steps = [{ pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" }]
"""


def _word(working_memory: WorkingMemory) -> str:
    return working_memory.get_stuff_as_str(name="word")


@pipe_func()
def batch_slots_read_word(working_memory: WorkingMemory) -> TextContent:
    word = _word(working_memory)
    if word == "bad":
        msg = "unreadable"
        raise ValueError(msg)
    return TextContent(text=f"read {word}")


@pipe_func()
def batch_slots_shout(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text=_word(working_memory).upper())


@pipe_func()
def batch_slots_spell(working_memory: WorkingMemory) -> ListContent[TextContent]:
    word = _word(working_memory)
    if word == "bad":
        msg = "unreadable"
        raise ValueError(msg)
    return ListContent[TextContent](items=[TextContent(text=letter) for letter in word])


@pipe_func()
def batch_slots_count(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text=str(len(working_memory.get_stuff_as_list(name="words", item_type=TextContent))))


async def _execute(main: str, *, words: list[Any]) -> PipelexRunResultExecute:  # kw-only: ignore
    return await PipelexMTHDSProtocol().execute(mthds_contents=[_BUNDLE + main], inputs={"words": words})


def _slots(response: PipelexRunResultExecute) -> list[TextContent | GapContent]:  # kw-only: ignore
    assert response.state == RunState.COMPLETED
    return response.pipe_output.main_stuff_as_list_with_gaps(item_type=TextContent).items


def _describe(slots: list[TextContent | GapContent]) -> list[str]:  # kw-only: ignore
    """Each value's text, and each gap's kind and that of the absence it started with."""
    return [f"{slot.record.kind}<{slot.record.origin().kind}" if isinstance(slot, GapContent) else slot.require_text() for slot in slots]


async def _failure_of(main: str, *, words: list[Any]) -> tuple[str, str | None]:  # kw-only: ignore
    """The code and the failed pipe of the problem the run fails with."""
    with pytest.raises(PipelineExecutionError) as exc_info:
        await _execute(main, words=words)
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.location is not None
    return problem.code, problem.location.pipe


@pytest.fixture
def one_at_a_time() -> Generator[None]:
    """The items run one after the other, so that the one stopping the batch is known to end before the next starts."""
    execution_config = get_config().interpreter.pipeline_execution
    original_setting = execution_config.max_concurrency
    execution_config.max_concurrency = 1
    yield
    execution_config.max_concurrency = original_setting


@pytest.fixture
def words_read(mocker: MockerFixture) -> list[str]:
    """The words `read_word` ran on, the word 'broke' failing with `billing.credit_exhausted`."""
    ran: list[str] = []
    run_function = PipeFunc._live_run_operator_pipe  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

    async def run_or_refuse(self: PipeFunc, **kwargs: Any) -> Any:
        word = _word(kwargs["working_memory"])
        ran.append(word)
        if word == "broke":
            problem = make_problem(code=PipelexErrorCode.BILLING_CREDIT_EXHAUSTED, view=ProblemView.OPERATOR)
            msg = "out of credit"
            raise RecoveredProblemError(msg, problem=problem)
        return await run_function(self, **kwargs)

    mocker.patch.object(PipeFunc, "_live_run_operator_pipe", run_or_refuse)
    return ran


@pytest.mark.asyncio(loop_scope="class")
class TestPipeBatchSlots:
    async def test_a_failed_item_leaves_a_gap_in_its_place(self):
        response = await _execute(_READ, words=["one", "bad", "three"])

        slots = _slots(response)
        assert _describe(slots) == ["read one", "failed<failed", "read three"]
        gap = slots[1]
        assert isinstance(gap, GapContent)
        assert gap.record.variable_name == "readings"
        assert gap.record.producing_pipe == "read_word"
        assert gap.record.problem is not None
        assert gap.record.problem.code == CoreCode.PIPE_FUNCTION_RAISED
        assert gap.record.problem.status is None

    async def test_an_item_a_condition_skipped_leaves_a_gap_in_its_place(self):
        main = """
[pipe.main]
type = "PipeBatch"
description = "Keeps every word but 'skip'"
inputs = { words = "Text[]" }
output = "Text?[]"
branch_pipe_code = "keep_word"
input_list_name = "words"
input_item_name = "word"
"""
        response = await _execute(main, words=["one", "skip", "three"])

        slots = _slots(response)
        assert _describe(slots) == ["ONE", "declared_absent<declared_absent", "THREE"]
        gap = slots[1]
        assert isinstance(gap, GapContent)
        assert not gap
        assert gap.reason == "PipeCondition 'keep_word' resolved to its 'continue' outcome"
        assert gap.record.producing_pipe == "keep_word"
        with pytest.raises(StuffContentTypeError, match="main_stuff_as_list_with_gaps"):
            response.pipe_output.main_stuff_as_items(item_type=TextContent)

    async def test_the_list_is_written_and_read_back_with_its_gaps(self):
        response = await _execute(_READ, words=["one", "bad"])

        content = response.pipe_output.main_stuff.content
        dumped = content.model_dump(serialize_as_any=True)
        # The run stores the texts of its result, whose document holds their address and a preview.
        assert dumped["items"][0]["preview"] == "read one"
        assert is_absence_document(dumped["items"][1])
        assert dumped["items"][1]["kind"] == "failed"
        reloaded = ListContent[TextContent | GapContent].model_validate(dumped)
        assert [type(item) for item in reloaded.items] == [TextContent, GapContent]
        assert reloaded.model_dump(serialize_as_any=True) == dumped

    async def test_an_item_with_nothing_to_give_keeps_the_batch_from_failing(self):
        response = await _execute(_READ.replace('"read_word"', '"keep_or_read"'), words=["bad", "skip"])

        assert _describe(_slots(response)) == ["failed<failed", "declared_absent<declared_absent"]
        # A gap names the pipe the batch ran, not the one that failed inside it.
        gaps = response.pipe_output.main_stuff_as_list_with_gaps(item_type=TextContent).gaps
        assert {gap.record.producing_pipe for gap in gaps} == {"keep_or_read"}

    @pytest.mark.usefixtures("words_read")
    async def test_a_batch_whose_every_item_failed_fails_with_the_first(self):
        assert await _failure_of(_READ, words=["bad", "broke"]) == (CoreCode.PIPE_FUNCTION_RAISED, "read_word")
        assert await _failure_of(_READ, words=["broke", "bad"]) == (PipelexErrorCode.BILLING_CREDIT_EXHAUSTED, "read_word")

    async def test_an_item_missing_before_the_batch_counts_neither_way(self):
        """The first list has a gap where 'skip' was. Reading it again, the only item with a run of its own fails, so the batch does."""
        main = """
[pipe.unshout]
type = "PipeSequence"
description = "Reads a kept word as 'bad', whatever it is"
inputs = { word = "Text" }
output = "Text??"
steps = [{ pipe = "fail_always", result = "read_again" }]

[pipe.fail_always]
type = "PipeFunc"
description = "Always fails"
inputs = { word = "Text" }
output = "Text"
function_name = "MODULE.batch_slots_fail_always"

[pipe.main]
type = "PipeSequence"
description = "Batches twice in a row"
inputs = { words = "Text[]" }
output = "Text?[]"
steps = [
    { pipe = "keep_word", batch_over = "words", batch_as = "word", result = "kept" },
    { pipe = "unshout", batch_over = "kept", batch_as = "word", result = "read_again" },
]
""".replace("MODULE", _MODULE)
        assert await _failure_of(main, words=["skip", "one"]) == (CoreCode.PIPE_FUNCTION_RAISED, "fail_always")
        # With every item missing before the second batch, no item of it failed.
        assert _describe(_slots(await _execute(main, words=["skip", "skip"]))) == ["skipped<declared_absent"] * 2

    async def test_batches_in_a_row_keep_the_same_positions(self):
        main = """
[pipe.main]
type = "PipeSequence"
description = "Batches twice in a row"
inputs = { words = "Text[]" }
output = "Text?[]"
steps = [
    { pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" },
    { pipe = "shout", batch_over = "readings", batch_as = "word", result = "shouts" },
]
"""
        slots = _slots(await _execute(main, words=["one", "bad", "three"]))

        assert _describe(slots) == ["READ ONE", "skipped<failed", "READ THREE"]
        gap = slots[1]
        assert isinstance(gap, GapContent)
        assert gap.record.variable_name == "shouts"
        assert gap.record.producing_pipe == "shout"
        assert gap.record.upstream is not None
        assert gap.record.upstream.variable_name == "readings"

    @pytest.mark.usefixtures("one_at_a_time")
    async def test_no_item_starts_after_one_that_ran_out_of_credit(self, words_read: list[str]):
        slots = _slots(await _execute(_READ, words=["one", "broke", "three", "four"]))

        assert words_read == ["one", "broke"]
        assert _describe(slots) == ["read one", "failed<failed", "not_attempted<not_attempted", "not_attempted<not_attempted"]
        left = slots[3]
        assert isinstance(left, GapContent)
        assert left.record.as_document().keys() == {"_absent", "variable_name", "kind", "reason", "producing_pipe"}
        assert left.reason.startswith("Item 2 failed and stopped the list: ")

    @pytest.mark.usefixtures("one_at_a_time")
    async def test_a_batch_giving_a_plain_list_starts_no_item_after_a_failure_its_pipe_does_not_declare(self, words_read: list[str]):
        main = """
[pipe.read_quietly]
type = "PipeSequence"
description = "Reads a word, whose failure its output does not say"
inputs = { word = "Text" }
output = "Text?"
steps = [{ pipe = "read_word", result = "reading" }]

[pipe.main]
type = "PipeBatch"
description = "Reads every word, all of which its reader needs"
inputs = { words = "Text[]" }
output = "Text[]"
branch_pipe_code = "read_quietly"
input_list_name = "words"
input_item_name = "word"
"""
        assert await _failure_of(main, words=["one", "bad", "three", "four"]) == (CoreCode.PIPE_FUNCTION_RAISED, "read_word")
        assert words_read == ["one", "bad"]

    @pytest.mark.usefixtures("one_at_a_time")
    async def test_credit_spent_on_the_first_item_fails_the_batch(self, words_read: list[str]):
        assert await _failure_of(_READ, words=["broke", "two", "three"]) == (PipelexErrorCode.BILLING_CREDIT_EXHAUSTED, "read_word")
        assert words_read == ["broke"]

    async def test_the_items_already_running_when_the_credit_runs_out_are_left_to_finish(self, words_read: list[str]):
        slots = _slots(await _execute(_READ, words=["broke", "two", "three"]))

        assert sorted(words_read) == ["broke", "three", "two"]
        assert _describe(slots) == ["failed<failed", "read two", "read three"]

    @pytest.mark.usefixtures("one_at_a_time")
    async def test_another_failure_stops_nothing(self, words_read: list[str]):
        slots = _slots(await _execute(_READ, words=["bad", "two"]))

        assert words_read == ["bad", "two"]
        assert _describe(slots) == ["failed<failed", "read two"]


_COUNT_READINGS = """
[pipe.main]
type = "PipeSequence"
description = "Counts the words that could be read, and gives the list as it was stored"
inputs = { words = "Text[]" }
output = "Composite"
steps = [
    { pipe = "read_words", result = "readings" },
    { pipe = "count_plain", result = "counted" },
    { pipe = "count_and_keep", result = "both" },
]

[pipe.count_and_keep]
type = "PipeParallel"
description = "A pipe reading the plain list beside one taking it with its gaps"
inputs = { readings = "Text?[]" }
output = "Composite"
branches = [
    { pipe = "count_plain", result = "count" },
    { pipe = "shout", batch_over = "readings", batch_as = "word", result = "shouts" },
]

[pipe.count_plain]
type = "PipeSequence"
description = "Reads the list without its gaps"
inputs = { readings = "Text[]" }
output = "Text"
steps = [
    { from = "readings", result = "words" },
    { pipe = "count", result = "count" },
]
"""

_READ_BOTH_WAYS = """
[pipe.main]
type = "PipeSequence"
description = "Shouts the readings that exist, then every reading in its place"
inputs = { words = "Text[]" }
output = "Text?[]"
steps = [
    { pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" },
    { pipe = "shout_plain", result = "shouted" },
    { pipe = "shout_all", result = "shouts" },
]

[pipe.shout_plain]
type = "PipeBatch"
description = "Shouts the readings that exist"
inputs = { readings = "Text[]" }
output = "Text[]"
branch_pipe_code = "shout"
input_list_name = "readings"
input_item_name = "word"

[pipe.shout_all]
type = "PipeBatch"
description = "Shouts every reading in its place"
inputs = { readings = "Text?[]" }
output = "Text?[]"
branch_pipe_code = "shout"
input_list_name = "readings"
input_item_name = "word"
"""

_ONE_LIST_UNDER_TWO_NAMES = """
[pipe.main]
type = "PipeSequence"
description = "Reads the words, then shouts each reading"
inputs = { words = "Text[]", main_stuff = "Text?[]" }
output = "Text?[]"
steps = [
    { pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" },
    { pipe = "shout_beside", result = "shouts" },
]

[pipe.shout_beside]
type = "PipeBatch"
description = "Shouts each reading beside the readings that exist"
inputs = { main_stuff = "Text?[]", readings = "Text[]" }
output = "Text?[]"
branch_pipe_code = "shout_one"
input_list_name = "main_stuff"
input_item_name = "word"

[pipe.shout_one]
type = "PipeSequence"
description = "Counts the readings, then shouts one"
inputs = { word = "Text", readings = "Text[]" }
output = "Text"
steps = [
    { from = "readings", result = "words" },
    { pipe = "count", result = "count" },
    { pipe = "shout", result = "shouted" },
]
"""

# Each condition names the readings `fast`, so the second one to run finds the alias there.
_TWO_CONDITIONS_SHARING_AN_ALIAS = """
[pipe.main]
type = "PipeSequence"
description = "Counts the readings twice"
inputs = { words = "Text[]" }
output = "Text"
steps = [
    { pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" },
    { pipe = "count_twice", result = "first" },
    { pipe = "count_twice", result = "second" },
]

[pipe.count_twice]
type = "PipeSequence"
description = "Counts the readings, twice"
inputs = { readings = "Text?[]" }
output = "Text"
steps = [
    { pipe = "count_fast", result = "one_count" },
    { pipe = "count_fast", result = "other_count" },
]

[pipe.count_fast]
type = "PipeCondition"
description = "Counts the readings that exist"
inputs = { readings = "Text[]" }
output = "Text"
expression = "'fast'"
add_alias_from_expression_to = "readings"
default_outcome = "fail"
outcomes = { fast = "count_plain" }

[pipe.count_plain]
type = "PipeSequence"
description = "Reads the list without its gaps"
inputs = { readings = "Text[]" }
output = "Text"
steps = [
    { from = "readings", result = "words" },
    { pipe = "count", result = "count" },
]
"""

# `fast` is an alias of `word` before the batch gives that name to each of its items.
_AN_ALIAS_OF_THE_ITEM = """
[pipe.main]
type = "PipeSequence"
description = "Says what `fast` reads in the run of each reading"
inputs = { words = "Text[]", word = "Text", fast = "Text?" }
output = "Text[]"
steps = [
    { pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" },
    { pipe = "name_word", result = "named" },
    { pipe = "read_fast_twice", batch_over = "readings", batch_as = "word", result = "said" },
]

[pipe.name_word]
type = "PipeCondition"
description = "Names the word `fast`"
inputs = { word = "Text" }
output = "Text"
expression = "'fast' if word else 'fail'"
add_alias_from_expression_to = "word"
default_outcome = "fail"
outcomes = { fast = "shout" }

[pipe.read_fast_twice]
type = "PipeSequence"
description = "Reads `fast` before and after a step writes under the name of the item"
inputs = { word = "Text?", fast = "Text?" }
output = "Text"
steps = [
    { pipe = "say_fast", result = "before" },
    { pipe = "write_word", result = "word" },
    { pipe = "say_fast", result = "after" },
    { pipe = "say_both", result = "both" },
]

[pipe.say_fast]
type = "PipeCompose"
description = "Says what `fast` reads"
inputs = { fast = "Text?" }
output = "Text"
template = "{% if fast %}{{ fast.text }}{% else %}nothing{% endif %}"

[pipe.write_word]
type = "PipeCompose"
description = "Writes over the word"
inputs = { word = "Text?" }
output = "Text"
template = "written over {% if word %}{{ word.text }}{% else %}nothing{% endif %}"

[pipe.say_both]
type = "PipeCompose"
description = "Says both readings"
inputs = { before = "Text", after = "Text" }
output = "Text"
template = "{{ before.text }}, then {{ after.text }}"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestListsWithGapsBetweenPipes:
    @pytest.mark.parametrize("written_name", ["word", "fast"])
    async def test_an_alias_of_the_item_follows_a_missing_one_as_one_that_exists(self, written_name: str):
        """A step of the run writes under the name of the item, or under its alias."""
        inputs: dict[str, Any] = {"words": ["one", "bad"], "word": "from before the batch"}
        written = '{ pipe = "write_word", result = "word" }'
        bundle = _BUNDLE + _AN_ALIAS_OF_THE_ITEM.replace(written, written.replace('result = "word"', f'result = "{written_name}"'))
        response = await PipelexMTHDSProtocol().execute(mthds_contents=[bundle], inputs=inputs)

        assert _describe(_slots(response)) == ["read one, then written over read one", "nothing, then written over nothing"]

    @pytest.mark.parametrize("sequence_input", ["Text?[]", "Text[]"])
    async def test_conditions_reading_a_plain_list_share_an_alias_over_it(self, sequence_input: str):
        main = _TWO_CONDITIONS_SHARING_AN_ALIAS.replace("Text?[]", sequence_input)
        response = await _execute(main, words=["one", "bad", "three"])

        assert response.pipe_output.main_stuff_as_str == "2"
        memory = response.pipe_output.working_memory
        assert memory.aliases["fast"] == "readings"
        assert _describe(memory.get_stuff_as_list_with_gaps("fast", item_type=TextContent).items) == ["read one", "failed<failed", "read three"]

    async def test_a_condition_never_takes_the_name_of_another_value(self):
        main = _TWO_CONDITIONS_SHARING_AN_ALIAS.replace("'fast'", "'words'").replace("{ fast =", "{ words =")
        with pytest.raises(PipelineExecutionError, match="Cannot add alias 'words'"):
            await _execute(main, words=["one", "bad", "three"])

    async def test_a_pipe_reading_a_plain_list_gets_the_items_that_exist_and_the_stored_list_keeps_its_gaps(self):
        response = await _execute(_COUNT_READINGS, words=["one", "bad", "three"])

        memory = response.pipe_output.working_memory
        assert _describe(memory.get_stuff_as_list_with_gaps("readings", item_type=TextContent).items) == ["read one", "failed<failed", "read three"]
        # The graph records the list with its gaps, although the pipe reading it as `Text[]` was handed a list without them.
        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        recorded = graph_spec.stuff_data[memory.get_stuff("readings").stuff_code]
        assert isinstance(recorded, dict)
        assert [is_absence_document(item) for item in recorded["items"]] == [False, True, False]
        both = response.pipe_output.main_stuff.content.model_dump(serialize_as_any=True)
        assert both["count"]["preview"] == "2"
        # A list given in a `Composite` keeps its gaps.
        assert [is_absence_document(item) for item in both["shouts"]["items"]] == [False, True, False]

    async def test_the_graph_tells_apart_the_items_of_a_list_read_with_its_gaps_and_without_them(self):
        response = await _execute(_READ_BOTH_WAYS, words=["bad", "two", "three"])

        graph_spec = response.pipe_output.graph_spec
        assert graph_spec is not None
        read_and_shouted: list[list[Any]] = []
        for node in graph_spec.nodes:
            if node.pipe_code == "shout" and node.node_io.outputs:
                digests = [node.node_io.inputs[0].digest, node.node_io.outputs[0].digest]
                values = [cast("dict[str, Any]", graph_spec.stuff_data[digest]) for digest in digests if digest]
                read_and_shouted.append([value.get("text") or value["preview"] for value in values])
        assert read_and_shouted == [["read two", "READ TWO"], ["read three", "READ THREE"]] * 2

    async def test_each_name_of_a_list_is_read_as_its_own_input_declares(self):
        words = ["one", "bad", "three"]
        inputs: dict[str, Any] = {"words": words, "main_stuff": words}
        response = await PipelexMTHDSProtocol().execute(mthds_contents=[_BUNDLE + _ONE_LIST_UNDER_TWO_NAMES], inputs=inputs)

        assert _describe(_slots(response)) == ["READ ONE", "skipped<failed", "READ THREE"]

    async def test_a_batch_joining_lists_applies_none_of_the_rules_on_slots(self):
        main = """
[pipe.main]
type = "PipeSequence"
description = "Joins the letters of every word"
inputs = { words = "Text[]" }
output = "Text?[]"
steps = [
    { pipe = "keep_word", batch_over = "words", batch_as = "word", result = "kept" },
    { pipe = "spell", batch_over = "kept", batch_as = "word", result = "letters" },
]
"""
        assert _describe(_slots(await _execute(main, words=["ab", "skip", "c"]))) == ["A", "B", "C"]
        # A run of a pipe that gives a list tolerates nothing, so its failure is the batch's.
        fails = main.replace('batch_over = "kept"', 'batch_over = "words"')
        assert await _failure_of(fails, words=["ab", "bad"]) == (CoreCode.PIPE_FUNCTION_RAISED, "spell")

    async def test_a_batch_joining_lists_with_gaps_keeps_each_gap(self):
        main = """
[pipe.read_twice]
type = "PipeSequence"
description = "Reads the word, then the word 'bad'"
inputs = { word = "Text" }
output = "Text?[]"
steps = [
    { pipe = "word_and_bad", result = "words" },
    { pipe = "read_words", result = "readings" },
]

[pipe.word_and_bad]
type = "PipeFunc"
description = "Gives the word and the word 'bad'"
inputs = { word = "Text" }
output = "Text[]"
function_name = "MODULE.batch_slots_word_and_bad"

[pipe.main]
type = "PipeSequence"
description = "Joins the readings of every word"
inputs = { words = "Text[]" }
output = "Text?[]"
steps = [{ pipe = "read_twice", batch_over = "words", batch_as = "word", result = "all_readings" }]
""".replace("MODULE", _MODULE)
        slots = _slots(await _execute(main, words=["one", "two"]))

        assert _describe(slots) == ["read one", "failed<failed", "read two", "failed<failed"]
        # The gap names the list of the batch that left it, whatever list it is joined into.
        assert [slot.record.variable_name for slot in slots if isinstance(slot, GapContent)] == ["readings", "readings"]

    async def test_a_keep_or_skip_batch_leaves_its_sequence_without_a_trace_of_what_it_skipped(self):
        main = _READ.replace('"read_word"', '"keep_word"').replace("Text?[]", "Text[]")
        response = await _execute(main, words=["one", "skip", "three"])

        content = cast("ListContent[StuffContent]", response.pipe_output.main_stuff.content)
        assert not content.has_gaps
        dumped = content.model_dump(serialize_as_any=True)
        assert dumped.keys() == {"items"}
        assert [item["preview"] for item in dumped["items"]] == ["ONE", "THREE"]

    async def test_a_condition_gives_the_list_of_the_outcome_it_runs(self):
        main = """
[pipe.main]
type = "PipeCondition"
description = "Reads the words"
inputs = { words = "Text[]" }
output = "Text?[]"
expression = "'read'"
default_outcome = "fail"
outcomes = { read = "read_words" }
"""
        assert _describe(_slots(await _execute(main, words=["one", "bad"]))) == ["read one", "failed<failed"]

    async def test_a_gap_that_a_caller_sends_is_an_item_the_caller_left_out(self):
        """Whatever the document it passes on says, nothing but its reason enters the run."""
        earlier = await _execute(_READ, words=["one", "bad"])
        items = earlier.pipe_output.main_stuff.content.model_dump(serialize_as_any=True)["items"]
        main = """
[pipe.main]
type = "PipeSequence"
description = "Shouts every word it is sent"
inputs = { words = "Text?[]" }
output = "Text?[]"
steps = [{ pipe = "shout", batch_over = "words", batch_as = "word", result = "shouts" }]
"""
        slots = _slots(await _execute(main, words=["read one", items[1]]))

        assert _describe(slots) == ["READ ONE", "skipped<not_provided"]
        gap = slots[1]
        assert isinstance(gap, GapContent)
        assert gap.record.upstream == AbsenceRecord(variable_name="words", kind=AbsenceKind.NOT_PROVIDED, reason=items[1]["reason"])


@pipe_func()
def batch_slots_fail_always(working_memory: WorkingMemory) -> TextContent:
    msg = f"cannot read {_word(working_memory)}"
    raise ValueError(msg)


@pipe_func()
def batch_slots_word_and_bad(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=_word(working_memory)), TextContent(text="bad")])
