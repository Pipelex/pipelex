from __future__ import annotations

import contextlib
import json
import re
import threading
from typing import TYPE_CHECKING, Any, cast

import jsonschema
import pytest
from mthds.protocol.input_form import Aggregate, ChoiceOption, DocumentField, EnumField, ListField, NumberField, ObjectField, ProseField, ProseItem
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ValidationError, create_model

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation import content_generator as content_generator_module
from pipelex.cogt.content_generation import llm_generate as llm_generate_module
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.cogt.content_generation.object_revalidation import revalidate_object_list_generation
from pipelex.cogt.llm.llm_generation import LLMObjectListGeneration
from pipelex.cogt.llm.llm_prompt_trace import LLMPromptTrace
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.cogt.llm.unrendered_llm_prompt import UnrenderedLLMPrompt
from pipelex.core.concepts.choice_options import DubiousOptionReason
from pipelex.core.memory.exceptions import InputShapingError
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes import pattern_search_budgets
from pipelex.core.pipes.inputs import input_contract_check
from pipelex.core.pipes.inputs.exceptions import PipeRunInputsError
from pipelex.core.pipes.inputs.input_contract_check import InputContractBreak, InputContractVerdict
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import (
    clear_current_library,
    get_concept_library,
    get_current_library_id_or_none,
    get_library_manager,
    set_current_library,
)
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.language import contract_facts
from pipelex.pipe_machinery import pipe_abstract, pipe_reading_stored_inputs
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipeline.choice_option_warnings import build_choice_option_warnings
from pipelex.pipeline.input_form import build_input_form, qualify_current_library_crate
from pipelex.pipeline.pipe_io_contracts import build_pipe_io_contracts
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validation_errors import warning_problem_items
from pipelex.runtime_hub import get_class_registry
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from collections.abc import Callable

    from mthds.protocol.pipeline_inputs import PipelineInputs
    from pytest_mock import MockerFixture

    from pipelex.cogt.content_generation.content_generator_protocol import ContentGeneratorProtocol
    from pipelex.system.job_metadata import JobMetadata

_FACTS_MTHDS = """
domain = "facts_projection_test"
description = "Bundle exercising contract facts on fields and slots"

[concept.Order]
description = "A purchase order"

[concept.Order.structure]
reference = { type = "text", description = "The order reference", required = true, pattern = "^PO-[0-9]{3}$", examples = ["PO-001"] }
quantity = { type = "integer", description = "How many", required = true, minimum = 1, maximum = 99 }
buyer_email = { type = "text", description = "Where to write", format = "email" }
line_total = { type = "number", description = "The order's total", unit = "EUR", aggregate = "sum" }

[concept.Amount]
description = "An amount of money"
refines = "Number"
unit = "EUR"

[pipe.take_order]
type = "PipeLLM"
description = "Take an order"
output = "Text"
prompt = "$code $budget $order $tags $tone $price $nda $annex\\n@?mail"

[pipe.take_order.inputs]
code = { concept = "Text", description = "The customer's code", min_length = 3, max_length = 8, examples = ["ABC123"] }
budget = { concept = "Number", minimum = 0, examples = [100] }
order = "Order"
tags = { concept = "Text[]", pattern = "^[a-z]+$" }
tone = { concept = "Text", choices = [{ value = "warm", label = "Warm" }, "formal"] }
mail = { concept = "Text?", format = "email" }
price = "Amount"
nda = { concept = "Document", description = "The NDA to review" }
annex = "Document"
"""


_BACKTRACKING_MTHDS = """
domain = "facts_budget_test"
description = "A plural slot whose pattern backtracks before it matches"

[pipe.list_codes]
type = "PipeCompose"
description = "List the codes"
output = "Text"
template = "$codes"

[pipe.list_codes.inputs]
codes = { concept = "Text[]", pattern = "^(?:(a|aa)+$|.*x)" }
"""


_SLOTS_BACKTRACKING_MTHDS = """
domain = "facts_run_budget_test"
description = "Several plural slots whose pattern backtracks before it matches"

[pipe.list_all_codes]
type = "PipeCompose"
description = "List the codes"
output = "Text"
template = "$codes_a $codes_b $codes_c"

[pipe.list_all_codes.inputs]
codes_a = { concept = "Text[]", pattern = "^(?:(a|aa)+$|.*x)" }
codes_b = { concept = "Text[]", pattern = "^(?:(a|aa)+$|.*x)" }
codes_c = { concept = "Text[]", pattern = "^(?:(a|aa)+$|.*x)" }
"""

_STRUCTURED_BACKTRACKING_MTHDS = """
domain = "facts_structured_budget_test"
description = "A structured input whose field pattern backtracks before it matches"

[concept.Ticket]
description = "A ticket"

[concept.Ticket.structure]
code = { type = "text", description = "The ticket code", required = true, pattern = "^(?:(a|aa)+$|.*x)" }

[pipe.list_tickets]
type = "PipeCompose"
description = "List the tickets"
inputs = { tickets = "Ticket[]" }
output = "Text"
template = "$tickets"
"""


_COMPOSED_BACKTRACKING_MTHDS = """
domain = "facts_compose_budget_test"
description = "A construct whose list of structures carries a field pattern that backtracks before it matches"

[concept.RawTicket]
description = "A ticket as written down"

[concept.RawTicket.structure]
code = { type = "text", description = "The ticket code", required = true }

[concept.Ticket]
description = "A ticket"

[concept.Ticket.structure]
code = { type = "text", description = "The ticket code", required = true, pattern = "^(?:(a|aa)+$|.*x)" }

[concept.TicketBatch]
description = "A batch of tickets"

[concept.TicketBatch.structure]
tickets = { type = "list", item_type = "concept", item_concept_ref = "facts_compose_budget_test.Ticket", description = "The tickets" }

[pipe.batch_tickets]
type = "PipeCompose"
description = "Batch the tickets"
inputs = { raws = "RawTicket[]" }
output = "TicketBatch"

[pipe.batch_tickets.construct]
tickets = { from = "raws" }
"""


def _charging_nothing(*, budget: contract_facts.PatternSearchBudget) -> contextlib.nullcontext[contract_facts.PatternSearchBudget]:
    """A block that charges its searches to no budget, standing in for the one a generator opens around a generation."""
    return contextlib.nullcontext(budget)


_SEARCH_SECONDS = 0.0625
"""How long each search takes on a `_SearchClock`: under the per-value limit, and a power of two, so that the sums a budget
keeps of it are exact."""

_BUDGETED_SEARCHES = 4
"""How many searches the budget under test pays for, far fewer than the values a test gives it."""


class _SearchClock:
    """A clock only pattern searches move, each by `_SEARCH_SECONDS`, which keeps the texts searched, in order.

    It stands in for the machine's clock and for the engine's own time limit, so how many searches a budget pays for is
    exact, however fast or loaded the machine is. A text is kept only when it is really searched: one refused because a
    budget is spent, or answered from a search the budget decided, is not.
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.searched_texts: list[str] = []

    @classmethod
    def install(cls, *, mocker: MockerFixture) -> _SearchClock:
        """Run every pattern search from here on, in this test, on a new clock.

        Validating a method searches the mock values its dry run draws, so a test that validates one first installs the
        clock afterwards, with the small budget it sets.
        """
        clock = cls()
        mocker.patch.object(contract_facts, "monotonic", side_effect=lambda: clock.now)
        mocker.patch.object(contract_facts, "_compiled_pattern", side_effect=clock.compiled_pattern)
        return clock

    def compiled_pattern(self, *, pattern: str) -> _ClockedPattern:
        """The pattern compiled so that its searches run on this clock."""
        return _ClockedPattern(clock=self, compiled=re.compile(pattern))


class _ClockedPattern:
    """A compiled pattern whose searches take `_SEARCH_SECONDS` of a `_SearchClock`, stopped at their time limit as the
    engine's are.
    """

    def __init__(self, *, clock: _SearchClock, compiled: re.Pattern[str]) -> None:
        self.clock = clock
        self.compiled = compiled

    def search(self, text: str, *, timeout: float) -> re.Match[str] | None:
        self.clock.searched_texts.append(text)
        self.clock.now += min(timeout, _SEARCH_SECONDS)
        if timeout < _SEARCH_SECONDS:
            raise TimeoutError
        return self.compiled.search(text)


def _matching_codes(*, count: int) -> list[str]:
    """Distinct codes the backtracking pattern matches: a value repeated is searched once, its outcome kept by the budget."""
    return [f"ab{index_code}x" for index_code in range(count)]


def _examples_backtracking_mthds(*, count: int) -> str:
    """A structure field with many examples its pattern matches."""
    examples = ", ".join(f'"{code}"' for code in _matching_codes(count=count))
    return f"""
domain = "facts_load_budget_test"
description = "A structure field whose examples are slow to search"

[concept.Ticket]
description = "A ticket"

[concept.Ticket.structure]
code = {{ type = "text", description = "The ticket code", required = true, pattern = "^(?:(a|aa)+$|.*x)", examples = [{examples}] }}
"""


def _teardown_validation_library(outer_library_id: str) -> None:
    validation_library_id = get_current_library_id_or_none()
    if validation_library_id is not None and validation_library_id != outer_library_id:
        set_current_library(library_id=outer_library_id)
        get_library_manager().teardown(library_id=validation_library_id)
    clear_current_library()


def _value_branches(schema: dict[str, Any], property_name: str) -> list[dict[str, Any]]:
    """Every arm of a value property that holds the value: each non-null `anyOf` arm, or the property itself."""
    value_schema: dict[str, Any] = schema["properties"][property_name]
    branches: list[dict[str, Any]] = [branch for branch in value_schema.get("anyOf", []) if branch.get("type") != "null"]
    return branches or [value_schema]


@pytest.mark.asyncio(loop_scope="class")
class TestContractFactProjection:
    async def test_facts_reach_the_schema_the_descriptors_and_the_generated_class(self, load_empty_library: Callable[[], str]) -> None:
        """One bundle, every projection: the slot schema, the descriptors and the generated structure class."""
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_FACTS_MTHDS])
            io_contracts = build_pipe_io_contracts(result.pipes)
            input_form = build_input_form(result.pipes)
            pipe = next(pipe for pipe in result.pipes if pipe.code == "take_order")
            order_class = pipe.inputs.root["order"].concept
            structure_class = get_concept_library().get_structure_class(concept=order_class)
            order_schema = structure_class.model_json_schema()
            with pytest.raises(ValueError, match="does not match the pattern"):
                structure_class.model_validate({"reference": "nope", "quantity": 3})
            with pytest.raises(ValueError, match="less than or equal to 99"):
                structure_class.model_validate({"reference": "PO-001", "quantity": 120})
            accepted = structure_class.model_validate({"reference": "PO-001", "quantity": 3, "buyer_email": "a@example.com"})
        finally:
            _teardown_validation_library(outer_library_id)

        contract = io_contracts["facts_projection_test.take_order"]
        code_texts = _value_branches(contract.inputs["code"].json_schema, "text")
        assert [(branch["minLength"], branch["maxLength"], branch["examples"]) for branch in code_texts] == [(3, 8, ["ABC123"])]
        # A number holds an integer or a float: each arm carries the facts, so a float out of bounds is refused too.
        budget_schema = contract.inputs["budget"].json_schema
        budget_numbers = _value_branches(budget_schema, "number")
        assert [branch.get("type") for branch in budget_numbers] == ["integer", "number"]
        assert all(branch["minimum"] == 0 and branch["examples"] == [100] for branch in budget_numbers)
        budget_validator = jsonschema.Draft202012Validator(budget_schema)
        # The stubs leave the overload's second argument unknown, as in `test_anything_schema_agreement`.
        assert not budget_validator.is_valid({"number": -1.5})  # pyright: ignore[reportUnknownMemberType]
        assert not budget_validator.is_valid({"number": -1})  # pyright: ignore[reportUnknownMemberType]
        assert budget_validator.is_valid({"number": 2.5})  # pyright: ignore[reportUnknownMemberType]
        tone_texts = _value_branches(contract.inputs["tone"].json_schema, "text")
        assert [branch["enum"] for branch in tone_texts] == [["warm", "formal"]]
        tags_schema = contract.inputs["tags"].json_schema
        assert "^[a-z]+$" in json.dumps(tags_schema)
        # The bare concept's schema stays shared and untouched: a slot without facts states none.
        assert "minLength" not in json.dumps(contract.inputs["tone"].json_schema)

        fields = {field.name: field for field in input_form["facts_projection_test.take_order"].fields}
        code_field = fields["code"]
        assert isinstance(code_field, ProseField)
        assert code_field.description == "The customer's code"
        assert (code_field.min_length, code_field.max_length, code_field.examples) == (3, 8, ["ABC123"])
        budget_field = fields["budget"]
        assert isinstance(budget_field, NumberField)
        assert (budget_field.minimum, budget_field.examples) == (0, [100])
        tone_field = fields["tone"]
        assert isinstance(tone_field, EnumField)
        assert tone_field.choices == ["warm", "formal"]
        # One option carries a word, so every option is listed, the plain one by its value alone.
        assert tone_field.options == [ChoiceOption(value="warm", label="Warm"), ChoiceOption(value="formal")]
        # A native slot's own description replaces the concept's generic definition (L-261107-df1c70); a slot declaring
        # none keeps its concept's, as the descriptor spec states.
        nda_field = fields["nda"]
        assert isinstance(nda_field, DocumentField)
        assert nda_field.description == "The NDA to review"
        annex_field = fields["annex"]
        assert isinstance(annex_field, DocumentField)
        assert annex_field.description != "The NDA to review"
        price_field = fields["price"]
        assert isinstance(price_field, NumberField)
        assert price_field.unit == "EUR"
        order_field = fields["order"]
        assert isinstance(order_field, ObjectField)
        line_total = next(field for field in order_field.fields if field.name == "line_total")
        assert isinstance(line_total, NumberField)
        assert (line_total.unit, line_total.aggregate) == ("EUR", Aggregate.SUM)
        tags_field = fields["tags"]
        assert isinstance(tags_field, ListField)
        assert isinstance(tags_field.item, ProseItem)
        assert tags_field.item.pattern == "^[a-z]+$"

        reference_schema = order_schema["properties"]["reference"]
        assert reference_schema["pattern"] == "^PO-[0-9]{3}$"
        assert reference_schema["examples"] == ["PO-001"]
        assert order_schema["properties"]["quantity"]["minimum"] == 1
        assert accepted.model_dump()["quantity"] == 3

    @pytest.mark.parametrize(
        ("inputs", "refusal"),
        [
            ({"code": "AB", "budget": 5, "tone": "warm"}, "fewer than 3 characters"),
            ({"code": "ABC", "budget": -1, "tone": "warm"}, "below the minimum 0"),
            ({"code": "ABC", "budget": 5, "tone": "shouty"}, "not one of the options"),
            ({"code": "ABC", "budget": 5, "tone": "warm", "tags": ["fine", "NOT"]}, "does not match the pattern"),
            ({"code": "ABC", "budget": 5, "tone": "warm", "mail": "not-an-email"}, "not well-formed as email"),
            ({"code": "ABC", "budget": 5, "tone": "formal", "tags": ["fine"], "mail": "a@example.com"}, None),
        ],
    )
    async def test_the_input_gate_enforces_slot_constraints(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata, inputs: dict[str, Any], refusal: str | None
    ) -> None:
        """A caller's value breaking its slot's facts or options is `input.invalid`; a value honouring them passes."""
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_FACTS_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "take_order")
            working_memory = WorkingMemoryFactory.make_from_pipeline_inputs(
                cast("PipelineInputs", inputs), concept_provider=get_concept_library(), input_specs=pipe.inputs, read_scope=None
            )
            run_params = PipeRunParamsFactory.make_run_params()
            if refusal is None:
                await pipe.ensure_inputs_honour_their_contracts(working_memory=working_memory, pipe_run_params=run_params, job_metadata=job_metadata)
            else:
                with pytest.raises(PipeRunInputsError, match=refusal) as exc_info:
                    await pipe.ensure_inputs_honour_their_contracts(
                        working_memory=working_memory, pipe_run_params=run_params, job_metadata=job_metadata
                    )
                assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
        finally:
            _teardown_validation_library(outer_library_id)

    @pytest.mark.parametrize(
        ("slot", "stored_text", "is_list", "refusal"),
        [
            pytest.param("code", "AB", False, "fewer than 3 characters", id="length"),
            pytest.param("tone", "shouty", False, "not one of the options", id="choices"),
            pytest.param("tags", "NOT", True, "does not match the pattern", id="pattern-on-an-item"),
            pytest.param("mail", "not-an-email", False, "not well-formed as email", id="format"),
            pytest.param("code", "ABC", False, None, id="honoured"),
        ],
    )
    async def test_the_input_gate_reads_a_text_given_by_url(
        self,
        mocker: MockerFixture,
        load_empty_library: Callable[[], str],
        job_metadata: JobMetadata,
        slot: str,
        stored_text: str,
        is_list: bool,
        refusal: str | None,
    ) -> None:
        """A text the caller gave by URL is loaded through the leaf and checked as its real value, never skipped."""
        content_generator = ContentGenerator.make_inline()
        load_stored_texts = mocker.patch.object(content_generator, "load_stored_texts", new=mocker.AsyncMock(return_value=[stored_text]))
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_FACTS_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "take_order")
            reference = TextContent.model_validate({"url": _STORED_URL, "size": len(stored_text), "mime_type": "text/plain", "preview": ""})
            content: Any = ListContent[TextContent](items=[TextContent(text="fine"), reference]) if is_list else reference
            stuff = StuffFactory.make_stuff(concept=pipe.inputs.root[slot].concept, content=content, name=slot)
            working_memory = WorkingMemoryFactory.make_from_multiple_stuffs(stuff_list=[stuff], main_name=slot)
            run_params = PipeRunParamsFactory.make_run_params()
            if refusal is None:
                await pipe.ensure_inputs_honour_their_contracts(working_memory=working_memory, pipe_run_params=run_params, job_metadata=job_metadata)
                # The text checked is kept on its content, so the run reads the value that was checked.
                assert reference.is_loaded
                assert reference.require_value() == stored_text
            else:
                with pytest.raises(PipeRunInputsError, match=refusal) as exc_info:
                    await pipe.ensure_inputs_honour_their_contracts(
                        working_memory=working_memory, pipe_run_params=run_params, job_metadata=job_metadata
                    )
                assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
        finally:
            _teardown_validation_library(outer_library_id)
        load_stored_texts.assert_awaited_once()
        uri_references = load_stored_texts.call_args.kwargs["uri_references"]
        assert [uri_reference.uri for uri_reference in uri_references] == [_STORED_URL]

    @pytest.mark.parametrize(
        ("stored_text", "refusal"),
        [
            pytest.param("ABCDEFGHIJ", "more than 8 characters", id="too-long"),
            pytest.param("ABCDEF", None, id="honoured"),
        ],
    )
    async def test_the_input_gate_reads_a_large_text_the_normalizer_stored(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata, stored_text: str, refusal: str | None
    ) -> None:
        """A text past the inline threshold is stored before the gate, and the gate still checks the text it holds."""
        content_generator = ContentGenerator.make_inline()
        load_spy = mocker.patch.object(content_generator, "load_stored_texts", new=mocker.AsyncMock(return_value=[]))
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_FACTS_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "take_order")
            content = TextContent(text=stored_text)
            content.accept_storage(url=_STORED_URL, size=len(stored_text), mime_type="text/plain", preview="")
            assert content.is_stored
            stuff = StuffFactory.make_stuff(concept=pipe.inputs.root["code"].concept, content=content, name="code")
            working_memory = WorkingMemoryFactory.make_from_multiple_stuffs(stuff_list=[stuff], main_name="code")
            run_params = PipeRunParamsFactory.make_run_params()
            if refusal is None:
                await pipe.ensure_inputs_honour_their_contracts(working_memory=working_memory, pipe_run_params=run_params, job_metadata=job_metadata)
            else:
                with pytest.raises(PipeRunInputsError, match=refusal):
                    await pipe.ensure_inputs_honour_their_contracts(
                        working_memory=working_memory, pipe_run_params=run_params, job_metadata=job_metadata
                    )
        finally:
            _teardown_validation_library(outer_library_id)
        # The value was kept loaded when it was stored, so nothing is dispatched to read it again.
        load_spy.assert_not_called()

    async def test_the_input_gate_refuses_a_stored_text_it_cannot_read(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """A stored value the gate cannot read is refused, never let through unchecked: a pipe class that cannot reach the
        leaf checks in process with the base's body, which reads nothing.
        """
        mocker.patch.object(
            pipe_reading_stored_inputs.PipeReadingStoredInputs,
            "_check_input_contracts_through_leaf",
            new=vars(pipe_abstract.PipeAbstract)["_check_input_contracts_through_leaf"],
        )
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_FACTS_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "take_order")
            reference = TextContent.model_validate({"url": _STORED_URL, "size": 3, "mime_type": "text/plain", "preview": ""})
            stuff = StuffFactory.make_stuff(concept=pipe.inputs.root["tone"].concept, content=reference, name="tone")
            working_memory = WorkingMemoryFactory.make_from_multiple_stuffs(stuff_list=[stuff], main_name="tone")
            with pytest.raises(PipeRunInputsError, match="could not be read") as exc_info:
                await pipe.ensure_inputs_honour_their_contracts(
                    working_memory=working_memory, pipe_run_params=PipeRunParamsFactory.make_run_params(), job_metadata=job_metadata
                )
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_input_gate_raises_the_refusal_the_leaf_records(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """The gate searches nothing itself: a generator whose leaf runs elsewhere, a workflow engine's activity, answers
        the verdict, and the gate keeps the texts it read and raises the refusal it names, as recorded.
        """
        content_generator = mocker.MagicMock()
        content_generator.check_input_contracts = mocker.AsyncMock(
            return_value=InputContractVerdict(
                texts=["shouty"], contract_break=InputContractBreak(input_name="tone", message="'shouty' is not one of the options", field="text")
            )
        )
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=content_generator)
        searched = mocker.patch.object(input_contract_check, "contract_break")
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_FACTS_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "take_order")
            reference = TextContent.model_validate({"url": _STORED_URL, "size": 6, "mime_type": "text/plain", "preview": ""})
            stuff = StuffFactory.make_stuff(concept=pipe.inputs.root["tone"].concept, content=reference, name="tone")
            working_memory = WorkingMemoryFactory.make_from_multiple_stuffs(stuff_list=[stuff], main_name="tone")
            with pytest.raises(PipeRunInputsError, match="not one of the options") as exc_info:
                await pipe.ensure_inputs_honour_their_contracts(
                    working_memory=working_memory, pipe_run_params=PipeRunParamsFactory.make_run_params(), job_metadata=job_metadata
                )
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
            assert exc_info.value.to_problem(view=ProblemView.CALLER).model_dump(mode="json")["params"] == {"input": "tone", "field": "text"}
            assert reference.require_value() == "shouty"
        finally:
            _teardown_validation_library(outer_library_id)
        searched.assert_not_called()
        check = content_generator.check_input_contracts.call_args.kwargs["input_contract_check"]
        assert [uri_reference.uri for uri_reference in check.uri_references] == [_STORED_URL]
        assert list(check.slots) == ["tone"]

    async def test_the_values_of_one_input_share_one_pattern_search_budget(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """Values that each match after a slow search, under the per-value limit, are refused once the input's shared
        budget runs out, so a long list cannot spend the per-value limit once per item.
        """
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_BACKTRACKING_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "list_codes")
            clock = _SearchClock.install(mocker=mocker)
            mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * _SEARCH_SECONDS)
            codes = _matching_codes(count=40)
            working_memory = WorkingMemoryFactory.make_from_pipeline_inputs(
                cast("PipelineInputs", {"codes": codes}), concept_provider=get_concept_library(), input_specs=pipe.inputs, read_scope=None
            )
            with pytest.raises(PipeRunInputsError, match="the values of one input share were spent") as exc_info:
                await pipe.ensure_inputs_honour_their_contracts(
                    working_memory=working_memory, pipe_run_params=PipeRunParamsFactory.make_run_params(), job_metadata=job_metadata
                )
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
            assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_slots_of_one_run_share_one_pattern_search_budget(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """Slots each within their own budget are refused once the run's inputs together pass the run's budget, and the
        check runs off the event loop.

        One slot's four values stay within the ten searches the run's budget pays for, and only the three slots together
        pass it.
        """
        checking_threads: set[str] = set()
        real_contract_break = input_contract_check.contract_break

        def recording_contract_break(**kwargs: Any) -> str | None:
            checking_threads.add(threading.current_thread().name)
            return real_contract_break(**kwargs)

        mocker.patch.object(input_contract_check, "contract_break", side_effect=recording_contract_break)
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_SLOTS_BACKTRACKING_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "list_all_codes")
            clock = _SearchClock.install(mocker=mocker)
            mocker.patch.object(pattern_search_budgets, "get_max_run_input_pattern_search_seconds", return_value=10 * _SEARCH_SECONDS)
            inputs = {f"codes_{slot}": [f"{slot}{index_code}x" for index_code in range(4)] for slot in ("a", "b", "c")}
            working_memory = WorkingMemoryFactory.make_from_pipeline_inputs(
                cast("PipelineInputs", inputs), concept_provider=get_concept_library(), input_specs=pipe.inputs, read_scope=None
            )
            with pytest.raises(PipeRunInputsError, match="one run's inputs share were spent") as exc_info:
                await pipe.ensure_inputs_honour_their_contracts(
                    working_memory=working_memory, pipe_run_params=PipeRunParamsFactory.make_run_params(), job_metadata=job_metadata
                )
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
            assert clock.searched_texts == [code for codes in inputs.values() for code in codes][:10]
            assert checking_threads
            assert all(name.startswith("pipelex-run-input") for name in checking_threads)
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_items_of_one_structured_input_share_one_pattern_search_budget(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str]
    ) -> None:
        """A structured input's items whose field each matches after a slow search are refused while they are shaped,
        once the input's shared budget runs out.
        """
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_STRUCTURED_BACKTRACKING_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "list_tickets")
            clock = _SearchClock.install(mocker=mocker)
            mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * _SEARCH_SECONDS)
            codes = _matching_codes(count=60)
            tickets = [{"code": code} for code in codes]
            with pytest.raises(InputShapingError, match="could not be built") as exc_info:
                WorkingMemoryFactory.make_from_pipeline_inputs(
                    cast("PipelineInputs", {"tickets": tickets}), concept_provider=get_concept_library(), input_specs=pipe.inputs, read_scope=None
                )
            # The caller's refusal names the field, never its value; the validator's own sentence is the cause.
            assert "the values of one input share were spent" in str(exc_info.value.__cause__)
            assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]
        finally:
            _teardown_validation_library(outer_library_id)

    @pytest.mark.parametrize("is_validated_by_the_leaf", [True, False])
    async def test_the_objects_of_one_generated_list_share_one_pattern_search_budget(
        self,
        mocker: MockerFixture,
        load_empty_library: Callable[[], str],
        job_metadata: JobMetadata,
        content_generator: ContentGeneratorProtocol,
        is_validated_by_the_leaf: bool,
    ) -> None:
        """The objects a model writes for one list, each with a field that matches after a slow search, are refused
        once the output's shared budget runs out, whether the leaf validated them into the caller's class or
        handed back objects the generator validates.
        """
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_STRUCTURED_BACKTRACKING_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "list_tickets")
            clock = _SearchClock.install(mocker=mocker)
            mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * _SEARCH_SECONDS)
            ticket_concept = pipe.inputs.get_required_stuff_spec(variable_name="tickets").concept
            ticket_class = get_class_registry().get_required_subclass(name=ticket_concept.structure_class_name, base_class=StuffContent)
            rebuilt_ticket_class = create_model(ticket_class.__name__, code=(str, ...))
            codes = _matching_codes(count=60)
            rows = [{"code": code} for code in codes]

            def leaf_writing_tickets(**_: Any) -> list[BaseModel]:
                if is_validated_by_the_leaf:
                    return [ticket_class.model_validate(row) for row in rows]
                return [rebuilt_ticket_class.model_validate(row) for row in rows]

            mocker.patch.object(content_generator_module, "llm_gen_object_list", new=mocker.AsyncMock(side_effect=leaf_writing_tickets))
            with pytest.raises(ValidationError, match="the values of one output share were spent"):
                await content_generator.make_object_list(
                    job_metadata=job_metadata,
                    cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                    object_class=ticket_class,
                    unrendered_prompt=UnrenderedLLMPrompt.make_from_texts(
                        user_text="write the tickets", templating_style=resolve_templating_style(authored=None)
                    ),
                    llm_setting_for_object_list=LLMSetting(model="test-model", temperature=0.5),
                )
            assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_objects_of_one_list_a_model_writes_share_one_pattern_search_budget_where_they_are_generated(
        self,
        mocker: MockerFixture,
        load_empty_library: Callable[[], str],
        job_metadata: JobMetadata,
        content_generator: ContentGeneratorProtocol,
    ) -> None:
        """The objects of one list a model writes, each with a field that matches after a slow search, are refused once
        the output's shared budget runs out where the model's answer is validated, as on a worker that generates
        them for another runtime, with no budget opened around the generation.
        """
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_STRUCTURED_BACKTRACKING_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "list_tickets")
            clock = _SearchClock.install(mocker=mocker)
            mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * _SEARCH_SECONDS)
            ticket_concept = pipe.inputs.get_required_stuff_spec(variable_name="tickets").concept
            ticket_class = get_class_registry().get_required_subclass(name=ticket_concept.structure_class_name, base_class=StuffContent)
            codes = _matching_codes(count=60)
            rows = [{"code": code} for code in codes]

            def answer_validated_by_the_worker(*, llm_job: Any, schema: type[BaseModel]) -> BaseModel:  # ruff: ignore[unused-function-argument]
                return schema.model_validate({"items": rows})

            worker = mocker.Mock()
            worker.gen_object = mocker.AsyncMock(side_effect=answer_validated_by_the_worker)
            mocker.patch.object(llm_generate_module, "get_llm_worker", return_value=worker)
            mocker.patch.object(content_generator_module, "charging_pattern_searches_to", side_effect=_charging_nothing)
            with pytest.raises(ValidationError, match="the values of one output share were spent"):
                await content_generator.make_object_list(
                    job_metadata=job_metadata,
                    cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                    object_class=ticket_class,
                    unrendered_prompt=UnrenderedLLMPrompt.make_from_texts(
                        user_text="write the tickets", templating_style=resolve_templating_style(authored=None)
                    ),
                    llm_setting_for_object_list=LLMSetting(model="test-model", temperature=0.5),
                )
            assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_objects_of_one_list_another_runtime_returns_share_one_pattern_search_budget(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture
    ) -> None:
        """The objects of one list generated elsewhere and returned as data, each with a field that matches after a slow
        search, are refused once the output's shared budget runs out while the caller validates them.
        """
        outer_library_id = load_empty_library()
        try:
            result = await validate_bundle(mthds_contents=[_STRUCTURED_BACKTRACKING_MTHDS])
            pipe = next(pipe for pipe in result.pipes if pipe.code == "list_tickets")
            clock = _SearchClock.install(mocker=mocker)
            mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * _SEARCH_SECONDS)
            ticket_concept = pipe.inputs.get_required_stuff_spec(variable_name="tickets").concept
            ticket_class = get_class_registry().get_required_subclass(name=ticket_concept.structure_class_name, base_class=StuffContent)
            rebuilt_ticket_class = create_model(ticket_class.__name__, code=(str, ...))
            codes = _matching_codes(count=60)
            generation = LLMObjectListGeneration[Any](
                generated_objects=[rebuilt_ticket_class.model_validate({"code": code}) for code in codes],
                rendered_prompt=LLMPromptTrace(user_text="write the tickets"),
            )
            with pytest.raises(ValidationError, match="the values of one output share were spent"):
                revalidate_object_list_generation(generation=generation, object_class=ticket_class, is_mock_built=False, dump_mode="json")
            assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_structures_one_construct_composes_share_one_pattern_search_budget(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str]
    ) -> None:
        """The structures one construct composes, each with a field that matches after a slow search, are refused once
        the output's shared budget runs out, rather than each spending the per-value limit.
        """
        clock = _SearchClock.install(mocker=mocker)
        mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * _SEARCH_SECONDS)
        outer_library_id = load_empty_library()
        codes = _matching_codes(count=60)
        inputs = {
            "raws": {"concept": "facts_compose_budget_test.RawTicket", "content": [{"code": code} for code in codes]},
        }
        try:
            with pytest.raises(PipelexError) as exc_info:
                await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(
                    mthds_contents=[_COMPOSED_BACKTRACKING_MTHDS], pipe_code="batch_tickets", inputs=cast("PipelineInputs", inputs)
                )
            # The run's refusal names the field, never its value; the validator's own sentence is down its causes.
            causes: list[BaseException] = []
            cause: BaseException | None = exc_info.value
            while cause is not None:
                causes.append(cause)
                cause = cause.__cause__ or cause.__context__
            assert any("the values of one output share were spent" in str(cause) for cause in causes)
            assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_the_examples_of_one_method_load_share_one_pattern_search_budget(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str]
    ) -> None:
        """A field whose many examples are each slow to search refuses its pattern as malformed once the load's budget is
        spent, rather than holding the load for as long as it has examples.
        """
        clock = _SearchClock.install(mocker=mocker)
        mocker.patch.object(pattern_search_budgets, "get_max_method_load_pattern_search_seconds", return_value=_BUDGETED_SEARCHES * _SEARCH_SECONDS)
        outer_library_id = load_empty_library()
        try:
            with pytest.raises(PipelexError) as exc_info:
                await validate_bundle(mthds_contents=[_examples_backtracking_mthds(count=200)])
        finally:
            _teardown_validation_library(outer_library_id)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        items = problem.errors or []
        assert [(item.code, item.params.as_wire() if item.params is not None else None) for item in items] == [
            (CoreCode.METHOD_CONTRACT_FACT_INVALID, {"field_path": "concept.Ticket.structure.code", "fact": "pattern", "reason": "malformed"})
        ]
        assert clock.searched_texts == _matching_codes(count=200)[:_BUDGETED_SEARCHES]

    async def test_a_misplaced_fact_is_refused_as_contract_fact_invalid(self, load_empty_library: Callable[[], str]) -> None:
        """A fact its site's value class rules out is refused under the standard's code, with its fact, reason and site."""
        outer_library_id = load_empty_library()
        try:
            with pytest.raises(PipelexError) as exc_info:
                await validate_bundle(mthds_contents=[_MISPLACED_FACT_MTHDS])
        finally:
            _teardown_validation_library(outer_library_id)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.METHOD_INVALID
        assert [(item.code, item.params.as_wire() if item.params is not None else None) for item in problem.errors or []] == [
            (
                CoreCode.METHOD_CONTRACT_FACT_INVALID,
                {"fact": "unit", "reason": "inapplicable", "field_path": "concept.Parcel.structure.label"},
            )
        ]

    async def test_dubious_string_options_warn_without_refusing(self, load_empty_library: Callable[[], str]) -> None:
        """An empty or repeated plain option is a warning carrying its site and reason; the bundle stays valid."""
        outer_library_id = load_empty_library()
        try:
            await validate_bundle(mthds_contents=[_DUBIOUS_MTHDS])
            warnings = build_choice_option_warnings(qualified=qualify_current_library_crate())
        finally:
            _teardown_validation_library(outer_library_id)
        assert [(warning.error_type, warning.params) for warning in warnings] == [
            (
                PipeValidationErrorType.CHOICE_OPTION_DUBIOUS,
                {"field_path": "concept.Ticket.structure.tier", "reason": DubiousOptionReason.DUPLICATE_VALUE},
            ),
            (
                PipeValidationErrorType.CHOICE_OPTION_DUBIOUS,
                {"field_path": "pipe.triage.inputs.tone", "reason": DubiousOptionReason.EMPTY_VALUE},
            ),
        ]
        assert [item.code for item in warning_problem_items(warnings=warnings)] == [CoreCode.METHOD_CHOICE_OPTION_DUBIOUS] * 2


_STORED_URL = "pipelex-storage://facts-test/inputs/value.txt"

_MISPLACED_FACT_MTHDS = """
domain = "misplaced_fact_test"
description = "Bundle putting a unit on a text field"

[concept.Parcel]
description = "A parcel"

[concept.Parcel.structure]
label = { type = "text", description = "The label", unit = "kg" }
"""

_DUBIOUS_MTHDS = """
domain = "dubious_options_test"
description = "Bundle with dubious plain options"

[concept.Ticket]
description = "A support ticket"

[concept.Ticket.structure]
tier = { description = "The tier", choices = ["gold", "gold", "silver"], required = true }

[pipe.triage]
type = "PipeLLM"
description = "Triage the ticket"
inputs = { tone = { concept = "Text", choices = ["", "warm"] } }
output = "Ticket"
prompt = "Triage in a $tone tone"
"""
