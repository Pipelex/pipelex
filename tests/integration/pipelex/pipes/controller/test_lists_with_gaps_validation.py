"""What validation says of a list whose items may be missing, from the declared types alone: "Lists With Gaps" of the standard."""

import contextlib
from collections.abc import Generator
from typing import Any

import jsonschema
import pytest
from mthds.protocol.input_form import ListField
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager, set_current_library
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle

_BUNDLE = """
domain = "gaps_validation"
description = "Lists that may hold failed items"
main_pipe = "main"

[concept.Reading]
description = "What was read"

[concept.Reading.structure]
value = { type = "text", description = "The value", required = true }

[concept.Report]
description = "A report over a list"

[concept.Report.structure]
readings = { type = "list", item_type = "concept", item_concept_ref = "Reading", description = "The readings" }

[pipe.read]
type = "PipeLLM"
description = "Reads a word, tolerating its failure"
inputs = { word = "Text" }
output = "Reading??"
prompt = "Read $word"

[pipe.read_or_skip]
type = "PipeCondition"
description = "Reads a word, or gives nothing"
inputs = { word = "Text" }
output = "Reading?"
expression = "word.text"
default_outcome = "continue"
outcomes = { read = "read_strictly" }

[pipe.read_strictly]
type = "PipeLLM"
description = "Reads a word"
inputs = { word = "Text" }
output = "Reading"
prompt = "Read $word"

[pipe.read_all]
type = "PipeBatch"
description = "Reads every word"
inputs = { words = "Text[]" }
output = "Reading?[]"
branch_pipe_code = "read"
input_list_name = "words"
input_item_name = "word"

[pipe.summarize]
type = "PipeLLM"
description = "Reads the readings that exist"
inputs = { readings = "Reading[]" }
output = "Text"
prompt = "Summarize $readings"

[pipe.restate]
type = "PipeLLM"
description = "Restates a reading"
inputs = { reading = "Reading" }
output = "Text"
prompt = "Restate $reading"
"""


def _sequence(*, output: str, steps: list[str], inputs: str = 'words = "Text[]"') -> str:
    written_steps = ",\n    ".join(steps)
    return f"""
[pipe.main]
type = "PipeSequence"
description = "Reads words"
inputs = {{ {inputs} }}
output = "{output}"
steps = [
    {written_steps}
]
"""


_BATCH_READ = '{ pipe = "read", batch_over = "words", batch_as = "word", result = "readings" }'
_BATCH_SKIP = '{ pipe = "read_or_skip", batch_over = "words", batch_as = "word", result = "readings" }'
_BATCH_RESTATE = '{ pipe = "restate", batch_over = "readings", batch_as = "reading", result = "restated" }'


def _condition(*, output: str) -> str:
    return f"""
[pipe.main]
type = "PipeCondition"
description = "Reads the words, or fails"
inputs = {{ words = "Text[]", mode = "Text" }}
output = "{output}"
expression = "mode.text"
default_outcome = "fail"
outcomes = {{ read = "read_all" }}
"""


def _parallel(*, output: str) -> str:
    return f"""
[pipe.main]
type = "PipeParallel"
description = "Reads the words beside nothing else"
inputs = {{ words = "Text[]" }}
output = "{output}"
branches = [{{ pipe = "read_all", result = "readings" }}]
"""


def _batch(*, output: str, batched: str = "read") -> str:
    return f"""
[pipe.main]
type = "PipeBatch"
description = "Reads every word"
inputs = {{ words = "Text[]" }}
output = "{output}"
branch_pipe_code = "{batched}"
input_list_name = "words"
input_item_name = "word"
"""


_OPERATOR_GIVING_GAPS = """
[pipe.main]
type = "PipeLLM"
description = "Lists readings in one call"
inputs = { word = "Text" }
output = "Reading?[]"
prompt = "List the readings of $word"
"""

_EXTRACT_READING_GAPS = """
[pipe.main]
type = "PipeExtract"
description = "Extracts the pages of a list of documents"
inputs = { files = "Document?[]" }
output = "Page[]"
"""


def _reading(*, prompt: str) -> str:
    return f"""
[pipe.main]
type = "PipeLLM"
description = "Reads a list and what it is missing"
inputs = {{ readings = "Reading?[]" }}
output = "Text"
prompt = \"\"\"{prompt}\"\"\"
"""


def _choosing(*, expression: str) -> str:
    return f"""
[pipe.main]
type = "PipeCondition"
description = "Chooses on a list and what it is missing"
inputs = {{ readings = "Reading?[]" }}
output = "Text"
expression = "{expression}"
default_outcome = "summarize"
outcomes = {{ "0" = "summarize" }}
"""


_DRAWING = """
[pipe.main]
type = "PipeImgGen"
description = "Draws a list and what it is missing"
inputs = { readings = "Reading?[]" }
output = "Image"
prompt = "Draw $readings"
output_filename = "{{ readings[0].value }}.png"
"""


def _composing(*, construct: str) -> str:
    return f"""
[concept.Digest]
description = "A digest of a list"

[concept.Digest.structure]
summary = {{ type = "text", description = "What the list says" }}
report = {{ type = "concept", concept_ref = "Report", description = "The readings" }}

[pipe.main]
type = "PipeCompose"
description = "Writes a digest"
inputs = {{ readings = "Reading?[]" }}
output = "Digest"

[pipe.main.construct]
{construct}
"""


@contextlib.contextmanager
def _keeping_the_outer_library() -> Generator[None]:
    """`validate_bundle` leaves its library open on success: tear it down, and restore the one around the test."""
    outer_library_id = get_current_library_id_or_none()
    try:
        yield
    finally:
        validation_library_id = get_current_library_id_or_none()
        if validation_library_id is not None and validation_library_id != outer_library_id:
            get_library_manager().teardown(library_id=validation_library_id)
        clear_current_library()
        if outer_library_id is not None:
            set_current_library(library_id=outer_library_id)


async def _refusal(main: str) -> tuple[str, str, dict[str, Any]]:  # kw-only: ignore
    """The code, the message and the params of the one refusal of a method."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await validate_bundle(mthds_contents=[_BUNDLE + main])
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.errors is not None
    assert len(problem.errors) == 1, [error.detail for error in problem.errors]
    params = problem.errors[0].params
    message = exc_info.value.validation_error_items()[0].message
    return str(problem.errors[0].code), message, params.model_dump(exclude_none=True) if params is not None else {}


@pytest.mark.asyncio(loop_scope="class")
class TestListsWithGapsValidation:
    @pytest.mark.parametrize(
        ("topic", "main"),
        [
            ("a sequence giving the list with its gaps", _sequence(output="Reading?[]", steps=[_BATCH_READ])),
            ("a list whose items are only skipped is a plain one", _sequence(output="Reading[]", steps=[_BATCH_SKIP])),
            ("a list whose items are only skipped may keep its gaps", _sequence(output="Reading?[]", steps=[_BATCH_SKIP])),
            ("a middle step reads the plain list", _sequence(output="Text", steps=[_BATCH_READ, '{ pipe = "summarize", result = "summary" }'])),
            ("a batch over a list with gaps", _sequence(output="Text?[]", steps=[_BATCH_READ, _BATCH_RESTATE])),
            ("a condition running a pipe that gives gaps", _condition(output="Reading?[]")),
            ("a condition declared a single Anything", _condition(output="Anything")),
            ("a parallel giving a composite", _parallel(output="Composite")),
            ("a batch over a tolerant pipe", _batch(output="Reading?[]")),
            ("a batch over a pipe that may skip", _batch(output="Reading[]", batched="read_or_skip")),
        ],
    )
    async def test_accepted(self, topic: str, main: str):
        with _keeping_the_outer_library():
            result = await validate_bundle(mthds_contents=[_BUNDLE + main])

            assert "main" in {pipe.code for pipe in result.pipes}, topic

    @pytest.mark.parametrize(
        ("topic", "main", "site", "input_name"),
        [
            ("a sequence", _sequence(output="Reading[]", steps=[_BATCH_READ]), "sequence_step", "readings"),
            (
                "a sequence whose last step batches over the gaps",
                _sequence(output="Text[]", steps=[_BATCH_READ, _BATCH_RESTATE]),
                "sequence_step",
                "restated",
            ),
            (
                "a sequence binding the list under another name",
                _sequence(output="Reading[]", steps=[_BATCH_READ, '{ from = "readings", result = "copied" }']),
                "sequence_step",
                "copied",
            ),
            ("a condition", _condition(output="Reading[]"), "condition", None),
            ("a parallel whose field cannot hold a gap", _parallel(output="Report"), "parallel_branch", "readings"),
            ("a batch", _batch(output="Reading[]"), "batch_result", "read"),
        ],
    )
    async def test_a_list_that_may_hold_failed_items_is_refused_where_it_cannot_show_them(
        self, topic: str, main: str, site: str, input_name: str | None
    ):
        code, _, params = await _refusal(main)

        assert code == CoreCode.METHOD_OPTIONAL_UNHANDLED, topic
        assert params["pipe"] == "main"
        assert params["site"] == site
        if input_name is not None:
            assert params["input"] == input_name

    @pytest.mark.parametrize(
        ("topic", "main", "expected_advice"),
        [
            ("a fixed count of items that may be missing", _sequence(output="Reading?[3]", steps=[_BATCH_READ]), "?[]"),
            ("a tolerant list", _sequence(output="Reading??[]", steps=[_BATCH_READ]), "??"),
            ("an operator's output", _OPERATOR_GIVING_GAPS, "Reading??"),
            ("an operator reading one file", _EXTRACT_READING_GAPS, "Document[]"),
        ],
    )
    async def test_a_marker_where_it_says_nothing_is_refused_with_the_declaration_to_write(self, topic: str, main: str, expected_advice: str):
        code, message, _ = await _refusal(main)

        assert code == CoreCode.METHOD_OPTIONAL_MARKER_INVALID, topic
        assert expected_advice in message, topic

    @pytest.mark.parametrize(
        ("topic", "main"),
        [
            ("a list inserted whole", _reading(prompt="@readings")),
            ("a guarded loop", _reading(prompt="{% for item in readings %}{% if item %}{{ item.value }}{% else %}{{ item }}{% endif %}{% endfor %}")),
            ("an expression counting the items that exist", _choosing(expression="readings | select | list | length")),
            ("a construct writing the list with a template", _composing(construct='summary = { template = "Read: $readings" }')),
        ],
    )
    async def test_a_reader_that_minds_the_gaps_is_accepted(self, topic: str, main: str):
        with _keeping_the_outer_library():
            result = await validate_bundle(mthds_contents=[_BUNDLE + main])

            assert "main" in {pipe.code for pipe in result.pipes}, topic

    @pytest.mark.parametrize(
        ("topic", "main", "site", "expected_message_parts"),
        [
            (
                "a loop reading a field",
                _reading(prompt="{% for item in readings %}{{ item.value }}{% endfor %}"),
                "template",
                ["prompt", "'item.value'", "{% if item %}", "'gaps_validation.Reading[]'"],
            ),
            (
                "a filter reading the field of every item",
                _reading(prompt="{{ readings | map(attribute='value') | join }}"),
                "template",
                ["filter `select`"],
            ),
            ("an expression reading a field", _choosing(expression="readings[0].value"), "template", ["expression", "'readings[0].value'"]),
            (
                "a construct template reading a field",
                _composing(construct='summary = { template = "First: {{ readings[0].value }}" }'),
                "template",
                ["construct", "'readings[0].value'"],
            ),
            ("a file name reading a field", _DRAWING, "template", ["output_filename", "'readings[0].value'", "Reading?[]"]),
            (
                "a construct copying the list",
                _composing(construct="report = { readings = { from = 'readings' } }"),
                "construct_field",
                ["'report.readings'", "'gaps_validation.Reading[]'"],
            ),
        ],
    )
    async def test_a_reader_that_ignores_the_gaps_is_refused(self, topic: str, main: str, site: str, expected_message_parts: list[str]):
        code, message, params = await _refusal(main)

        assert code == CoreCode.METHOD_OPTIONAL_UNHANDLED, topic
        assert (params["pipe"], params["site"], params["input"]) == ("main", site, "readings"), topic
        for message_part in expected_message_parts:
            assert message_part in message, topic

    async def test_the_contract_and_the_forms_state_that_items_may_be_missing(self):
        main = """
[pipe.main]
type = "PipeSequence"
description = "Restates the readings that exist"
inputs = { readings = "Reading?[]" }
output = "Text?[]"
steps = [{ pipe = "restate", batch_over = "readings", batch_as = "reading", result = "restated" }]
"""
        with _keeping_the_outer_library():
            result = await validate_bundle(mthds_contents=[_BUNDLE + main])
            artifacts = build_pipe_io_artifacts(pipes=result.pipes)

        contract = artifacts.pipe_io_contracts["gaps_validation.main"]
        for slot in (contract.inputs["readings"], contract.output):
            assert slot.multiplicity == "variable"
            assert slot.presence == "plain"
            assert slot.model_dump(mode="json")["optional_items"] is True
        gap = {"_absent": True, "variable_name": "readings", "kind": "not_provided", "reason": "No page."}
        input_schema = contract.inputs["readings"].json_schema
        jsonschema.validate([{"value": "ok"}, gap], input_schema)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate([{"value": "ok"}, {"_absent": True}], input_schema)
        assert contract.output.json_schema is not None
        assert len(contract.output.json_schema["properties"]["items"]["items"]["anyOf"]) == 2

        input_node = artifacts.input_form["gaps_validation.main"].fields[0]
        output_node = artifacts.output_form["gaps_validation.main"].field
        assert isinstance(input_node, ListField)
        assert isinstance(output_node, ListField)
        assert input_node.optional_items
        assert output_node.optional_items

        plain = artifacts.pipe_io_contracts["gaps_validation.summarize"].inputs["readings"].model_dump(mode="json")
        assert "optional_items" not in plain
        assert "anyOf" not in plain["json_schema"]["items"]
