"""A failure in a batch never vanishes: a list that may hold failed items must be declared `X?[]`, and fails where it leaves as `X[]`."""

from typing import TYPE_CHECKING, cast

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import PipelineExecutionError, ValidateBundleError
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, RunState
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.system.registries.func_registry import pipe_func
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.core.stuffs.stuff_content import StuffContent

_MODULE = "tests.integration.pipelex.pipes.controller.pipe_batch.test_pipe_batch_tolerated_item_failure"

_BUNDLE = f"""
domain = "batched_failures"
description = "Batches whose items may fail"
main_pipe = "main"

[pipe.list_words]
type = "PipeFunc"
description = "Splits the source into its words"
inputs = {{ source = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.batched_failures_list_words"

[pipe.read_word]
type = "PipeFunc"
description = "Fails on the word 'bad'"
inputs = {{ word = "Text" }}
output = "Text??"
function_name = "{_MODULE}.batched_failures_read_word"

[pipe.finish]
type = "PipeFunc"
description = "Reads the first result, and is skipped without it"
inputs = {{ reading = "Text" }}
output = "Text"
function_name = "{_MODULE}.batched_failures_finish"

[pipe.finish_as_list]
type = "PipeFunc"
description = "Reads the first result and gives a list, empty when it is skipped"
inputs = {{ reading = "Text" }}
output = "Text[]"
function_name = "{_MODULE}.batched_failures_finish_as_list"

[pipe.read_whole]
type = "PipeFunc"
description = "Fails on a source holding the word 'bad'"
inputs = {{ source = "Text" }}
output = "Text??"
function_name = "{_MODULE}.batched_failures_read_whole"

[pipe.join_word]
type = "PipeFunc"
description = "Reads what every item shares, and is skipped without it"
inputs = {{ word = "Text", whole = "Text" }}
output = "Text"
function_name = "{_MODULE}.batched_failures_join_word"

[pipe.handle_word]
type = "PipeSequence"
description = "Gives nothing when its first step failed"
inputs = {{ word = "Text" }}
output = "Text?"
steps = [
    {{ pipe = "read_word", result = "reading" }},
    {{ pipe = "finish", result = "finished" }},
]

[pipe.handle_word_as_list]
type = "PipeSequence"
description = "Gives an empty list when its first step failed"
inputs = {{ word = "Text" }}
output = "Text[]"
steps = [
    {{ pipe = "read_word", result = "reading" }},
    {{ pipe = "finish_as_list", result = "finished" }},
]
"""

_BATCH_OF_ITEMS_THAT_FAIL = """
[pipe.main]
type = "PipeSequence"
description = "Batches a pipe that tolerates the failure of a step"
inputs = {{ source = "Text" }}
output = "{output}"
steps = [
    {{ pipe = "list_words", result = "words" }},
    {{ pipe = "{batched}", batch_over = "words", batch_as = "word", result = "results" }},
]
"""

_ABSENCE_FROM_BEFORE_THE_BATCH = """
[pipe.main]
type = "PipeSequence"
description = "Every item reads a value that a failure tolerated before the batch left absent"
inputs = { source = "Text" }
output = "OUTPUT"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "read_whole", result = "whole" },
    { pipe = "join_word", batch_over = "words", batch_as = "word", result = "results" },
]
"""

_TWO_ABSENT_INPUTS = """
[pipe.join_reading]
type = "PipeFunc"
description = "Reads what every item shares, then the item's own reading"
inputs = { whole = "Text", reading = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_finish"

[pipe.handle_word_with_whole]
type = "PipeSequence"
description = "Gives nothing when either value is absent"
inputs = { word = "Text", whole = "Text?" }
output = "Text?"
steps = [
    { pipe = "read_word", result = "reading" },
    { pipe = "join_reading", result = "finished" },
]

[pipe.main]
type = "PipeSequence"
description = "Every item reads a value already absent, and one of them fails as well"
inputs = { source = "Text" }
output = "Text[]"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "read_whole", result = "whole" },
    { pipe = "handle_word_with_whole", batch_over = "words", batch_as = "word", result = "results" },
]
""".replace("MODULE", _MODULE)

_OLDER_ABSENCE_RECORDED_LAST = """
[pipe.restate]
type = "PipeFunc"
description = "Reads what every item shares, and is skipped without it"
inputs = { whole = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_finish"

[pipe.join]
type = "PipeFunc"
description = "Reads the item's own reading, then what every item shares"
inputs = { reading = "Text", restated = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_finish"

[pipe.handle_word_with_whole]
type = "PipeSequence"
description = "Fails to read its word, then is skipped for a value absent since before the batch"
inputs = { word = "Text", whole = "Text?" }
output = "Text?"
steps = [
    { pipe = "read_word", result = "reading" },
    { pipe = "restate", result = "restated" },
    { pipe = "join", result = "finished" },
]

[pipe.main]
type = "PipeSequence"
description = "Every item reads a value already absent, and one of them fails before that"
inputs = { source = "Text" }
output = "Text[]"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "read_whole", result = "whole" },
    { pipe = "handle_word_with_whole", batch_over = "words", batch_as = "word", result = "results" },
]
""".replace("MODULE", _MODULE)

_NAME_OF_AN_OLDER_ABSENCE_REBOUND = """
[pipe.restate]
type = "PipeFunc"
description = "Reads what every item shares, and is skipped without it"
inputs = { whole = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_finish"

[pipe.remake]
type = "PipeFunc"
description = "Gives a value where every item shared an absent one"
inputs = { word = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_remake"

[pipe.restate_and_remake]
type = "PipeParallel"
description = "Stores a value under the shared name, then the absence of what was read from it"
inputs = { word = "Text", whole = "Text?" }
output = "Composite"
add_each_output = true
branches = [
    { pipe = "remake", result = "whole" },
    { pipe = "restate", result = "restated" },
]

[pipe.join]
type = "PipeFunc"
description = "Reads what every item shares, then the item's own reading"
inputs = { restated = "Text", reading = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_finish"

[pipe.handle_word_with_whole]
type = "PipeSequence"
description = "Fails to read its word, then stores a value under the name of the older absence"
inputs = { word = "Text", whole = "Text?" }
output = "Text?"
steps = [
    { pipe = "read_word", result = "reading" },
    MIDDLE,
    { pipe = "join", result = "finished" },
]

[pipe.main]
type = "PipeSequence"
description = "Every item reads a value already absent, and one of them fails before that"
inputs = { source = "Text" }
output = "Text[]"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "read_whole", result = "whole" },
    { pipe = "handle_word_with_whole", batch_over = "words", batch_as = "word", result = "results" },
]
""".replace("MODULE", _MODULE)

_TOLERANT_ABOVE_THE_BATCH = """
[pipe.handle_words]
type = "PipeSequence"
description = "Gives the list of the items that succeed, and fails when one of them failed"
inputs = { source = "Text" }
output = "Text[]"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "handle_word", batch_over = "words", batch_as = "word", result = "results" },
]

[pipe.work]
type = "PipeSequence"
description = "Fails with its list, and gives a single value"
inputs = { source = "Text" }
output = "Text??"
steps = [
    { pipe = "handle_words", result = "results" },
    { pipe = "read_whole_again", result = "summary" },
]

[pipe.read_whole_again]
type = "PipeFunc"
description = "Reads the source"
inputs = { source = "Text" }
output = "Text"
function_name = "MODULE.batched_failures_read_whole"

[pipe.main]
type = "PipeSequence"
description = "Goes on without the work"
inputs = { source = "Text" }
output = "Text??"
steps = [{ pipe = "work", result = "worked" }]
""".replace("MODULE", _MODULE)


def _text(working_memory: WorkingMemory, *, name: str) -> str:
    return working_memory.get_stuff_as_str(name=name)


@pipe_func()
def batched_failures_list_words(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=word) for word in _text(working_memory, name="source").split()])


@pipe_func()
def batched_failures_read_word(working_memory: WorkingMemory) -> TextContent:
    word = _text(working_memory, name="word")
    if word == "bad":
        msg = "unreadable"
        raise ValueError(msg)
    return TextContent(text=word)


@pipe_func()
def batched_failures_read_whole(working_memory: WorkingMemory) -> TextContent:
    source = _text(working_memory, name="source")
    if "bad" in source.split():
        msg = "unreadable"
        raise ValueError(msg)
    return TextContent(text=source)


@pipe_func()
def batched_failures_finish(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text=f"done {_text(working_memory, name='reading')}")


@pipe_func()
def batched_failures_remake(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text=f"remade {_text(working_memory, name='word')}")


@pipe_func()
def batched_failures_finish_as_list(working_memory: WorkingMemory) -> ListContent[TextContent]:
    return ListContent[TextContent](items=[TextContent(text=f"done {_text(working_memory, name='reading')}")])


@pipe_func()
def batched_failures_join_word(working_memory: WorkingMemory) -> TextContent:
    return TextContent(text=f"{_text(working_memory, name='word')} of {_text(working_memory, name='whole')}")


async def _execute(main: str, *, source: str) -> PipelexRunResultExecute:  # kw-only: ignore
    return await PipelexMTHDSProtocol().execute(mthds_contents=[_BUNDLE + main], inputs={"source": source})


def _texts(response: PipelexRunResultExecute) -> list[str]:  # kw-only: ignore
    content = response.pipe_output.main_stuff.content
    assert isinstance(content, ListContent)
    return [item.rendered_plain() for item in cast("ListContent[StuffContent]", content).items]


@pytest.mark.asyncio(loop_scope="class")
class TestPipeBatchToleratedItemFailure:
    async def test_a_failure_tolerated_inside_an_item_fails_the_batch(self):
        main = _BATCH_OF_ITEMS_THAT_FAIL.format(output="Text[]", batched="handle_word")

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(main, source="one bad three")

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_FUNCTION_RAISED
        assert problem.location is not None
        assert problem.location.pipe == "read_word"
        assert problem.location.path is not None
        assert problem.location.path[0] == "main"
        assert problem.location.path[-2:] == ["handle_word", "read_word"]

    async def test_items_that_all_succeed_give_their_list(self):
        response = await _execute(_BATCH_OF_ITEMS_THAT_FAIL.format(output="Text[]", batched="handle_word"), source="one two")

        assert _texts(response) == ["done one", "done two"]

    async def test_a_list_left_empty_by_a_tolerated_failure_is_kept_as_it_is(self):
        response = await _execute(_BATCH_OF_ITEMS_THAT_FAIL.format(output="Text[]", batched="handle_word_as_list"), source="one bad three")

        assert _texts(response) == ["done one", "done three"]

    async def test_a_failure_tolerated_before_the_batch_is_no_failure_of_its_items(self):
        """No item failed, so the batch gives its list, every item missing because of the one earlier failure."""
        response = await _execute(_ABSENCE_FROM_BEFORE_THE_BATCH.replace("OUTPUT", "Text?[]"), source="one bad three")

        assert response.state == RunState.COMPLETED
        gaps = cast("ListContent[StuffContent]", response.pipe_output.main_stuff.content).gaps
        assert [gap.record.kind for gap in gaps] == [AbsenceKind.SKIPPED] * 3
        assert [gap.record.origin().producing_pipe for gap in gaps] == ["read_whole"] * 3

    async def test_a_list_missing_items_for_a_failure_before_the_batch_cannot_be_given_without_them(self):
        """Whenever in the run the failure happened, the list that leaves as `Text[]` fails with it."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(_ABSENCE_FROM_BEFORE_THE_BATCH.replace("OUTPUT", "Text[]"), source="one bad three")

        location = exc_info.value.to_problem(view=ProblemView.CALLER).location
        assert location is not None
        assert location.pipe == "read_whole"

    @pytest.mark.parametrize(
        ("topic", "main"),
        [
            ("the input declared first was absent before the batch", _TWO_ABSENT_INPUTS),
            ("a step skipped for what was absent before the batch comes after the item's failure", _OLDER_ABSENCE_RECORDED_LAST),
            (
                "a step stores a value where that older absence was",
                _NAME_OF_AN_OLDER_ABSENCE_REBOUND.replace(
                    "MIDDLE", '{ pipe = "restate", result = "restated" },\n    { pipe = "remake", result = "whole" }'
                ),
            ),
            (
                "a branch stores that value before another branch is skipped",
                _NAME_OF_AN_OLDER_ABSENCE_REBOUND.replace("MIDDLE", '{ pipe = "restate_and_remake", result = "both" }'),
            ),
        ],
    )
    async def test_an_absence_from_before_the_batch_never_hides_the_failure_of_an_item(self, topic: str, main: str):
        """The last step of the item is skipped for two absent inputs, and names the one whose failure is the item's own."""
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _execute(main, source="one bad three")

        location = exc_info.value.to_problem(view=ProblemView.CALLER).location
        assert location is not None, topic
        assert location.pipe == "read_word", topic

    async def test_a_pipe_above_the_batch_tolerates_its_failure(self):
        response = await _execute(_TOLERANT_ABOVE_THE_BATCH, source="one bad three")

        result = response.pipe_output.working_memory.resolve_main_stuff()
        assert isinstance(result, AbsenceRecord)
        assert result.kind == AbsenceKind.FAILED
        assert result.producing_pipe == "work"
        assert result.problem is not None
        assert result.problem.status is None
        assert result.problem.location is not None
        assert result.problem.location.pipe == "read_word"

    @pytest.mark.parametrize(
        ("topic", "main", "site", "named_input"),
        [
            (
                "a batched step",
                """
[pipe.main]
type = "PipeSequence"
description = "Batches a tolerant pipe"
inputs = { source = "Text" }
output = "Text[]"
steps = [
    { pipe = "list_words", result = "words" },
    { pipe = "read_word", batch_over = "words", batch_as = "word", result = "results" },
]
""",
                "sequence_step",
                "results",
            ),
            (
                "a PipeBatch",
                """
[pipe.main]
type = "PipeBatch"
description = "Batches a tolerant pipe"
inputs = { words = "Text[]" }
output = "Text[]"
branch_pipe_code = "read_word"
input_list_name = "words"
input_item_name = "word"
""",
                "batch_result",
                "read_word",
            ),
        ],
    )
    async def test_a_list_that_may_hold_failed_items_is_refused_where_it_leaves_as_a_plain_list(
        self, topic: str, main: str, site: str, named_input: str
    ):
        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(mthds_contents=[_BUNDLE + main])

        items = exc_info.value.validation_error_items()
        assert [item.error_type for item in items] == [PipeValidationErrorType.OPTIONAL_NOT_HANDLED], topic
        assert "'Text?[]'" in items[0].message
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.errors is not None
        assert problem.errors[0].code == CoreCode.METHOD_OPTIONAL_UNHANDLED
        assert problem.errors[0].params is not None
        assert problem.errors[0].params.model_dump(exclude_none=True) == {"pipe": "main", "input": named_input, "site": site}, topic
