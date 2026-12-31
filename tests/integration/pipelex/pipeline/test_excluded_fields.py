"""Every description of a structure class leaves out the fields its author marked `Field(exclude=True)`.

The descriptions are read together, over one bundle whose concepts are backed by registered classes: the input and
output forms, the I/O contracts' JSON Schemas, the graph's concept registry, the inputs template and the output
renderings. The marked fields sit at the top, in a nested model, in a list's item, in an optional structure and on a
base class, marked through the default value or through `Annotated`. None of them may show, by name, by description, by
default or by constraint, and the runtime still reads them.
"""

import json
from typing import TYPE_CHECKING, Annotated, Any, cast

import pytest
import pytest_asyncio
from kajson.kajson_manager import KajsonManager
from pydantic import BaseModel, Field

from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.memory.exceptions import StructureValidationError
from pipelex.core.memory.input_shaper import InputShaper, PipelineInputs
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.interpreter_hub import (
    clear_current_library,
    get_concept_library,
    get_current_library_id_or_none,
    get_library_manager,
    set_current_library,
)
from pipelex.pipe_machinery.rendering.input_renderer import render_inputs, render_inputs_toml
from pipelex.pipe_machinery.rendering.output_renderer import render_output
from pipelex.pipeline.advisory_warnings import collect_advisory_warnings
from pipelex.pipeline.blueprint_selection import collect_entry_pipe_refs
from pipelex.pipeline.input_form import build_input_form, build_output_form
from pipelex.pipeline.pipe_io_contracts import build_pipe_io_contracts
from pipelex.pipeline.validate_bundle import ValidateBundleResult, validate_bundle
from pipelex.validation_error_types import PipeValidationErrorType
from tests.helpers.input_form import as_list, as_object, fields_by_name

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from pipelex.core.stuffs.stuff_content import StuffContent
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract

# Every name, description, default and pattern of a marked field holds this word, and nothing else does.
_MARKER = "unlisted"


class ExcludedFieldsAddress(BaseModel):
    """A nested model with one field left out."""

    city: str = Field(description="The city")
    unlisted_zone: int = Field(default=7, ge=3, exclude=True, description="An unlisted zone")


class ExcludedFieldsLine(StructuredContent):
    """A list item with one field left out."""

    label: str = Field(description="The label")
    unlisted_rank: str = Field(default="unlisted-rank", exclude=True, description="An unlisted rank")


class ExcludedFieldsUnlistedPart(BaseModel):
    """A model reached through a marked field alone, unlisted with it."""

    part: str = Field(description="An unlisted part")


class ExcludedFieldsBase(StructuredContent):
    """The base class, one of whose fields is marked."""

    title: str = Field(description="The title")
    unlisted_base: str = Field(default="unlisted-base", exclude=True, description="An unlisted base field")


class ExcludedFieldsOrder(ExcludedFieldsBase):
    """An order whose marked fields sit at every place a structure can hold one."""

    address: ExcludedFieldsAddress = Field(description="The address")
    lines: list[ExcludedFieldsLine] = Field(description="The lines")
    billing: ExcludedFieldsAddress | None = Field(default=None, description="The billing address")
    unlisted_code: Annotated[str, Field(exclude=True, pattern="^unlisted", max_length=20)] = "unlisted-code"
    unlisted_part: ExcludedFieldsUnlistedPart | None = Field(default=None, exclude=True, description="An unlisted part")


class ExcludedFieldsTicket(StructuredContent):
    """A ticket demanding a field it leaves out of its descriptions."""

    note: str | None = Field(default=None, description="The note")
    unlisted_key: str = Field(exclude=True, description="An unlisted key")


_CLASSES: "list[type[StuffContent]]" = [ExcludedFieldsLine, ExcludedFieldsBase, ExcludedFieldsOrder, ExcludedFieldsTicket]

_MTHDS = """
domain = "excluded_fields"
description = "Concepts backed by classes with excluded fields"
main_pipe = "review"

[concept.Order]
description = "An order"
structure = "ExcludedFieldsOrder"

[concept.Ticket]
description = "A ticket"
structure = "ExcludedFieldsTicket"

[pipe.review]
type = "PipeLLM"
description = "Review an order"
inputs = { order = "Order", batch = "Order[]", ticket = "Ticket" }
output = "Order"
prompt = "Review $order $batch $ticket"

[pipe.split]
type = "PipeLLM"
description = "Split an order"
inputs = { order = "Order" }
output = "Order[]"
prompt = "Split $order"
"""

_ORDER_VALUE: dict[str, Any] = {"title": "First", "address": {"city": "Paris"}, "lines": [{"label": "one"}]}


@pytest.mark.asyncio(loop_scope="class")
class TestExcludedFields:
    @pytest_asyncio.fixture(loop_scope="class")
    async def result(self, load_empty_library: "Callable[[], str]") -> "AsyncGenerator[ValidateBundleResult, None]":
        """The validated bundle, its library left open for the descriptions to read."""
        outer_library_id = load_empty_library()
        # The process-global registry: `validate_bundle` seeds its own library's registry from it.
        registry = KajsonManager.get_class_registry()
        for structure_class in _CLASSES:
            registry.register_class(structure_class)
        try:
            yield await validate_bundle(mthds_contents=[_MTHDS])
        finally:
            for structure_class in _CLASSES:
                registry.unregister_class(structure_class)
            validation_library_id = get_current_library_id_or_none()
            if validation_library_id is not None and validation_library_id != outer_library_id:
                set_current_library(library_id=outer_library_id)
                get_library_manager().teardown(library_id=validation_library_id)
            clear_current_library()

    @staticmethod
    def _pipe(result: ValidateBundleResult, *, code: str) -> "PipeAbstract":
        return next(pipe for pipe in result.pipes if pipe.code == code)

    async def test_the_input_form_leaves_them_out_at_every_depth(self, result: ValidateBundleResult) -> None:
        descriptor = build_input_form(result.pipes)["excluded_fields.review"]

        assert _MARKER not in descriptor.model_dump_json()
        slots = {slot.name: slot for slot in descriptor.fields}
        order_fields = fields_by_name(slots["order"])
        assert list(order_fields) == ["title", "address", "lines", "billing"]
        assert list(fields_by_name(order_fields["address"])) == ["city"]
        assert list(fields_by_name(order_fields["billing"])) == ["city"]
        batch_item = as_list(slots["batch"]).item
        assert "title" in batch_item.model_dump_json()
        assert [field.name for field in as_object(slots["ticket"]).fields] == ["note"]

    async def test_the_output_form_leaves_them_out(self, result: ValidateBundleResult) -> None:
        output_form = build_output_form(result.pipes)

        for pipe_ref in ("excluded_fields.review", "excluded_fields.split"):
            description = output_form[pipe_ref].model_dump_json()
            assert "title" in description
            assert _MARKER not in description

    async def test_the_contract_schemas_leave_them_out(self, result: ValidateBundleResult) -> None:
        contracts = build_pipe_io_contracts(result.pipes)

        for contract in contracts.values():
            description = contract.model_dump_json()
            assert "title" in description
            assert _MARKER not in description.lower()

    async def test_the_graph_concept_registry_leaves_them_out(self, result: ValidateBundleResult) -> None:
        concepts = self._pipe(result, code="review")._make_concept_data_for_registry(library_crate=None)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert "title" in json.dumps(concepts)
        assert _MARKER not in json.dumps(concepts).lower()

    async def test_the_inputs_template_leaves_them_out(self, result: ValidateBundleResult) -> None:
        pipe = self._pipe(result, code="review")

        for template in (render_inputs(pipe), render_inputs(pipe, explicit=True), render_inputs_toml(pipe)):
            assert "title" in template
            assert _MARKER not in template

    @pytest.mark.parametrize("output_format", list(ConceptRepresentationFormat))
    async def test_the_output_renderings_leave_them_out(self, result: ValidateBundleResult, output_format: ConceptRepresentationFormat) -> None:
        for code in ("review", "split"):
            rendering = render_output(self._pipe(result, code=code), output_format=output_format)
            assert "title" in rendering
            assert _MARKER not in rendering.lower()

    async def test_a_value_the_form_describes_runs_and_the_defaults_still_apply(self, result: ValidateBundleResult) -> None:
        working_memory = InputShaper.shape(
            {"order": _ORDER_VALUE},
            input_specs=self._pipe(result, code="split").inputs,
            concept_provider=get_concept_library(),
            read_scope=None,
        )

        order = cast("ExcludedFieldsOrder", working_memory.root["order"].content)
        assert (order.unlisted_code, order.unlisted_base, order.address.unlisted_zone) == ("unlisted-code", "unlisted-base", 7)

    async def test_a_caller_may_still_send_an_excluded_field(self, result: ValidateBundleResult) -> None:
        working_memory = InputShaper.shape(
            {"order": {**_ORDER_VALUE, "unlisted_code": "unlisted-sent"}},
            input_specs=self._pipe(result, code="split").inputs,
            concept_provider=get_concept_library(),
            read_scope=None,
        )

        assert cast("ExcludedFieldsOrder", working_memory.root["order"].content).unlisted_code == "unlisted-sent"

    async def test_a_required_excluded_field_is_read_when_sent_and_named_when_missing(self, result: ValidateBundleResult) -> None:
        """The caller sends the required one; those it leaves out take their defaults."""
        input_specs = self._pipe(result, code="review").inputs
        inputs = cast("PipelineInputs", {"order": _ORDER_VALUE, "batch": [_ORDER_VALUE], "ticket": {"unlisted_key": "k-1"}})

        working_memory = InputShaper.shape(inputs, input_specs=input_specs, concept_provider=get_concept_library(), read_scope=None)
        assert cast("ExcludedFieldsTicket", working_memory.root["ticket"].content).unlisted_key == "k-1"
        order = cast("ExcludedFieldsOrder", working_memory.root["order"].content)
        assert (order.unlisted_code, order.unlisted_base, order.address.unlisted_zone) == ("unlisted-code", "unlisted-base", 7)

        with pytest.raises(StructureValidationError, match="unlisted_key"):
            InputShaper.shape(
                {**inputs, "ticket": {"note": "hello"}}, input_specs=input_specs, concept_provider=get_concept_library(), read_scope=None
            )

    async def test_a_required_excluded_field_keeps_the_empty_object_lint_silent(self, result: ValidateBundleResult) -> None:
        """The form of `Ticket` shows no required field, yet the empty object does not satisfy the class."""
        warnings = collect_advisory_warnings(
            pipes=result.pipes, entry_pipe_refs=collect_entry_pipe_refs(result.blueprints), dry_run_result=result.dry_run_result
        )

        assert PipeValidationErrorType.INPUT_PRESENCE_VACUOUS not in [warning.error_type for warning in warnings]
