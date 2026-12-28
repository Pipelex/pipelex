"""What a condition, a composition and a function make of the gaps a batch left in a list declared `X?[]`."""

import pytest

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, RunState
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.registries.func_registry import pipe_func

_MODULE = "tests.integration.pipelex.pipes.controller.pipe_batch.test_readers_of_missing_items"

_BUNDLE = f"""
domain = "missing_items_readers"
description = "Pipes that say what is missing"
main_pipe = "main"

[concept.Digest]
description = "What a list says"

[concept.Digest.structure]
summary = {{ type = "text", description = "The digest", required = true }}

[pipe.read_word]
type = "PipeFunc"
description = "Reads a word, and fails on 'bad'"
inputs = {{ word = "Text" }}
output = "Text??"
function_name = "{_MODULE}.missing_items_read_word"

[pipe.main]
type = "PipeSequence"
description = "Reads every word, then says what came of it"
inputs = {{ words = "Text[]" }}
output = "OUTPUT"
steps = [
    {{ pipe = "read_word", batch_over = "words", batch_as = "word", result = "readings" }},
    {{ pipe = "report", result = "told" }},
]
"""

_FUNCTION = f"""
[pipe.report]
type = "PipeFunc"
description = "Tells the items that exist from the missing ones"
inputs = {{ readings = "Text?[]" }}
output = "Text"
function_name = "{_MODULE}.missing_items_report"
"""

_TEMPLATE = '''
[pipe.report]
type = "PipeCompose"
description = "Lists the readings"
inputs = { readings = "Text?[]" }
output = "Text"
template = """
{%- for item in readings %}{{ loop.index }}:{% if item %}{{ item.text }}{% else %}missing{% endif %} {% endfor -%}
/ {{ readings | select | map(attribute='text') | join('+') }}"""
'''

_CONSTRUCT = """
[pipe.report]
type = "PipeCompose"
description = "Writes a digest"
inputs = { readings = "Text?[]" }
output = "Digest"

[pipe.report.construct]
summary = { template = "Read:\\n$readings" }
"""

_CONDITION = """
[pipe.report]
type = "PipeCondition"
description = "Chooses on whether the second word was read"
inputs = { readings = "Text?[]" }
output = "Text"
expression = "'whole' if readings[1] else 'partial'"
default_outcome = "fail"
outcomes = { whole = "say_whole", partial = "say_partial" }

[pipe.say_whole]
type = "PipeCompose"
description = "Says that the list is whole"
output = "Text"
template = "whole"

[pipe.say_partial]
type = "PipeCompose"
description = "Says how many words were read"
inputs = { readings = "Text[]" }
output = "Text"
template = "partial, {{ readings | length }} read"
"""


@pipe_func()
def missing_items_read_word(working_memory: WorkingMemory) -> TextContent:
    word = working_memory.get_stuff_as_str(name="word")
    if word == "bad":
        msg = "unreadable"
        raise ValueError(msg)
    return TextContent(text=word)


@pipe_func()
def missing_items_report(working_memory: WorkingMemory) -> TextContent:
    readings = working_memory.get_stuff_as_list_with_gaps(name="readings", item_type=TextContent)
    told = [f"missing ({reading.record.kind})" if isinstance(reading, GapContent) else reading.require_text() for reading in readings]
    return TextContent(text=", ".join(told))


async def _execute(*, report: str, output: str, words: list[str]) -> PipelexRunResultExecute:
    bundle = _BUNDLE.replace("OUTPUT", output) + report
    return await PipelexMTHDSProtocol().execute(mthds_contents=[bundle], inputs={"words": words})


@pytest.mark.asyncio(loop_scope="class")
class TestReadersOfMissingItems:
    @pytest.mark.parametrize(
        ("topic", "report", "expected_text"),
        [
            ("a function", _FUNCTION, "one, missing (failed), three"),
            ("a template", _TEMPLATE, "1:one 2:missing 3:three / one+three"),
            ("a condition's expression", _CONDITION, "partial, 2 read"),
        ],
    )
    async def test_the_missing_item_is_told_from_the_others(self, topic: str, report: str, expected_text: str):
        response = await _execute(report=report, output="Text", words=["one", "bad", "three"])

        assert response.state == RunState.COMPLETED
        assert response.pipe_output.main_stuff_as_str == expected_text, topic

    async def test_a_field_written_by_a_template_holds_the_reason(self):
        response = await _execute(report=_CONSTRUCT, output="Digest", words=["one", "bad"])

        summary = str(response.pipe_output.main_stuff.content.model_dump(serialize_as_any=True)["summary"])
        gap = response.pipe_output.working_memory.get_stuff_as_list_with_gaps(name="readings", item_type=TextContent).items[1]
        assert isinstance(gap, GapContent)
        assert summary == f"Read:\n • one\n • {gap.reason}\n"
