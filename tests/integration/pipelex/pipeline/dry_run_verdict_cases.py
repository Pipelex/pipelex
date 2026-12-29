"""Bundles whose dry-run verdict depends on the values its mocks hold, and their validation.

Run as a script, it validates every bundle and prints the outcomes as JSON, so a test compares those of several processes.
"""

import asyncio
import json
from typing import Any, ClassVar

from pytest import MonkeyPatch

from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.pipe_run.exceptions import DryRunError
from pipelex.pipelex import Pipelex
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.system.runtime import IntegrationMode

_LOOP = """
domain = "verdicts"
description = "Lines counted"
main_pipe = "list_lines"

[pipe.list_lines]
type = "PipeCompose"
description = "Write as many lines as asked"
inputs = { limit = "Number" }
output = "Text"
template = "{% for index_line in range(1, __LIMIT__ + 1) %}{{ 100 / index_line }} {% endfor %}{{ 100 / __LIMIT__ }}"
"""

# The sandbox refuses the call, which only a loop that iterates reaches.
_REFUSED_CALL_BETWEEN_DAYS = """
domain = "verdicts"
description = "The days of a stay"
main_pipe = "list_days"

[concept.Stay]
description = "A stay"

[concept.Stay.structure]
first_day = { type = "date", description = "The first day", required = true }
last_day = { type = "date", description = "The last day", required = true }

[pipe.list_days]
type = "PipeCompose"
description = "List the days of a stay"
inputs = { stay = "Stay" }
output = "Text"
template = "{% for index_day in range((stay.last_day - stay.first_day).days) %}{{ stay.first_day.fromordinal(1 + index_day) }}{% endfor %}"
"""

_TALLY = """
domain = "verdicts"
description = "Tallies compared"
main_pipe = "compare_tallies"

[concept.Tally]
description = "A tally"

[concept.Tally.structure]
count = { type = "integer", description = "How many", required = true }
share = { type = "number", description = "Which share", required = true, minimum = 0, maximum = 1 }
"""

_PARALLEL = (
    _TALLY
    + """
[pipe.compare_tallies]
type = "PipeSequence"
description = "Tally on each side and compare"
inputs = { request = "Text" }
output = "Text"
steps = [
  { pipe = "tally_both_sides", result = "sides" },
  { pipe = "write_comparison", result = "comparison" },
]

[pipe.tally_both_sides]
type = "PipeParallel"
description = "Tally on each side"
inputs = { request = "Text" }
output = "Composite"
branches = [{ pipe = "tally_left", result = "left" }, { pipe = "tally_right", result = "right" }]
add_each_output = true

[pipe.tally_left]
type = "PipeLLM"
description = "Tally the left side"
inputs = { request = "Text" }
output = "Tally"
prompt = "Tally the left side of $request"

[pipe.tally_right]
type = "PipeLLM"
description = "Tally the right side"
inputs = { request = "Text" }
output = "Tally"
prompt = "Tally the right side of $request"

[pipe.write_comparison]
type = "PipeCompose"
description = "Compare them"
inputs = { left = "Tally", right = "Tally" }
output = "Text"
template = "{{ 100 / (left.count - right.count) }} {{ 1 / (left.share - right.share) }}"
"""
)

_BATCH = (
    _TALLY
    + """
[pipe.compare_tallies]
type = "PipeBatch"
description = "Describe each tally"
inputs = { tallies = "Tally[4]" }
output = "Text[]"
branch_pipe_code = "describe_tally"
input_list_name = "tallies"
input_item_name = "tally"

[pipe.describe_tally]
type = "PipeCompose"
description = "Describe a tally"
inputs = { tally = "Tally" }
output = "Text"
template = "{% for index_line in range(1, tally.count + 1) %}{{ 1 / tally.share / (1 - tally.share) }} {% endfor %}{{ 1 / tally.count }}"
"""
)

_BRANCH_AND_INPUT = """
domain = "verdicts"
description = "Quotes against a budget"
main_pipe = "compare_with_budget"

[concept.Quote]
description = "A quote"

[concept.Quote.structure]
price = { type = "number", description = "The price", required = true }
due_day = { type = "date", description = "The due day", required = true }

[pipe.compare_with_budget]
type = "PipeSequence"
description = "How far each quote is from the budget"
inputs = { topic = "Text", budget = "Number", deadline = "Date" }
output = "Text"
steps = [{ pipe = "quote_both", result = "quotes" }, { pipe = "write_ratio", result = "ratio" }]

[pipe.quote_both]
type = "PipeParallel"
description = "Ask both sellers"
inputs = { topic = "Text" }
output = "Composite"
branches = [{ pipe = "quote_left", result = "left" }, { pipe = "quote_right", result = "right" }]
add_each_output = true

[pipe.quote_left]
type = "PipeLLM"
description = "Ask the left seller"
inputs = { topic = "Text" }
output = "Quote"
prompt = "Quote for $topic"

[pipe.quote_right]
type = "PipeLLM"
description = "Ask the right seller"
inputs = { topic = "Text" }
output = "Quote"
prompt = "Another quote for $topic"

[pipe.write_ratio]
type = "PipeCompose"
description = "Divide by each difference"
inputs = { left = "Quote", right = "Quote", budget = "Number", deadline = "Date" }
output = "Text"
template = '''
{{ 100 / (left.price - budget.number) }} {{ 100 / (right.price - budget.number) }}
{{ 100 / (left.due_day - deadline.date).days }} {{ 100 / (right.due_day - deadline.date).days }}
'''
"""

# The first step reads the input the sequence declares last.
_INPUTS_READ_IN_ANOTHER_ORDER = """
domain = "verdicts"
description = "A range written"
main_pipe = "write_range"

[pipe.write_range]
type = "PipeSequence"
description = "Write the range"
inputs = { start = "Number", end = "Number" }
output = "Text"
steps = [{ pipe = "describe_end", result = "note" }, { pipe = "write_ratio", result = "ratio" }]

[pipe.describe_end]
type = "PipeLLM"
description = "Describe the end"
inputs = { end = "Number" }
output = "Text"
prompt = "Describe $end"

[pipe.write_ratio]
type = "PipeCompose"
description = "Divide by the length of the range, or by nothing when it is empty"
inputs = { start = "Number", end = "Number", note = "Text" }
output = "Text"
template = "{{ note }} {{ 100 / ([end.number - start.number, 0] | max) }}"
"""

_ROW_FIELD = """
domain = "verdicts"
description = "The machines of a workbook"
main_pipe = "read_machines"

[concept.Machine]
description = "A machine"

[concept.Machine.structure]
serial = { type = "text", description = "The serial number", required = true }
__FIELD__ = { type = "integer", description = "Which one", required = true }

[pipe.read_machines]
type = "PipeStructure"
description = "Read the machines"
inputs = { workbook = "Document" }
output = "Machine[]"
row_field = "__FIELD__"
"""


class DryRunVerdictCases:
    VALID: ClassVar[dict[str, str]] = {
        "loop-to-a-number": _LOOP.replace("__LIMIT__", "limit.number"),
        "loop-to-a-converted-number": _LOOP.replace("__LIMIT__", "(limit.number | int)"),
        "parallel": _PARALLEL,
        "batch": _BATCH,
        "branches-and-inputs": _BRANCH_AND_INPUT,
        "inputs-read-in-another-order": _INPUTS_READ_IN_ANOTHER_ORDER,
        "row-field-named-factory": _ROW_FIELD.replace("__FIELD__", "factory"),
        "row-field-named-model-class": _ROW_FIELD.replace("__FIELD__", "model_class"),
    }
    INVALID: ClassVar[dict[str, str]] = {"refused-call-between-two-days": _REFUSED_CALL_BETWEEN_DAYS}


async def validation_outcome(*, bundle: str) -> dict[str, Any]:
    """What a validation answers, and the values of every mock it built, whatever the order they were built in."""
    mocks: list[str] = []
    build_mock = DryRunFactory.build_mock

    def recording_build_mock(*args: Any, **build_values: Any) -> Any:
        mock = build_mock(*args, **build_values)
        mocks.append(f"{type(mock).__name__} {mock.model_dump(mode='json')}")
        return mock

    with MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(DryRunFactory, "build_mock", recording_build_mock)
        try:
            await validate_bundle(mthds_contents=[bundle])
            refusal = None
        except (ValidateBundleError, DryRunError) as exc:
            # A call the template sandbox refuses is reported as the dry run's own error.
            refusal = str(exc)
    return {"refusal": refusal, "mocks": sorted(mocks)}


async def every_validation_outcome() -> dict[str, dict[str, Any]]:
    return {
        name: await validation_outcome(bundle=bundle) for name, bundle in (*DryRunVerdictCases.VALID.items(), *DryRunVerdictCases.INVALID.items())
    }


if __name__ == "__main__":
    Pipelex.make(integration_mode=IntegrationMode.PYTEST, needs_inference=False)
    print("OUTCOMES", json.dumps(asyncio.run(every_validation_outcome())))
