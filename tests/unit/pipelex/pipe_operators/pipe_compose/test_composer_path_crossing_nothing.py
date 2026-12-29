from typing import Any, Callable

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import Field

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.exceptions import StoredValueNotLoadedError
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_native_concept
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint
from pipelex.pipe_operators.compose.exceptions import (
    StructuredContentComposerTypeError,
    StructuredContentComposerValidationError,
    StructuredContentComposerValueError,
)
from pipelex.pipe_operators.compose.structured_content_composer import StructuredContentComposer
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of

_TEMPLATING_STYLE = TemplatingStyle(tag_style=TagStyle.XML)

# Paths crossing the order's unset address, one or two segments before their end.
_PATHS_CROSSING_NOTHING = ["order.address.town", "order.address.region.name"]


class Region(StructuredContent):
    """The region of an address."""

    name: str = Field(description="The region's name")


class Address(StructuredContent):
    """An address."""

    town: str = Field(description="The town")
    region: Region | None = Field(default=None, description="The region, when it is known")


class OrderLine(StructuredContent):
    """A line of an order."""

    code: str = Field(description="The code of the item")


class Order(StructuredContent):
    """An order whose address and note may be unset."""

    item: str = Field(description="The item ordered")
    address: Address | None = Field(default=None, description="The address, when it is known")
    note: TextContent | None = Field(default=None, description="A note, when there is one")
    labels: dict[str, str] = Field(default_factory=dict, description="Free labels")
    lines: list[OrderLine] = Field(default_factory=empty_list_factory_of(OrderLine), description="The lines")


class TargetAcceptingNothing(StructuredContent):
    """A target whose fields can each do without their source."""

    optional_town: str | None = Field(default=None, description="An optional town")
    defaulted_town: str = Field(default="unknown", description="A defaulted town")


class TargetWithRequiredTown(StructuredContent):
    """A target whose town is required."""

    required_town: str = Field(description="A required town")


class TargetWithDictField(StructuredContent):
    """A target whose field takes a list turned into a dict, and could hold nothing."""

    lines_by_code: dict[str, Any] | None = Field(default=None, description="The lines, by code")


@pytest.mark.asyncio(loop_scope="class")
class TestStructuredContentComposerPathCrossingNothing:
    """A path crossing a field that holds nothing gives its target field nothing, as one ending on such a field does."""

    def _make_composer(self, *, order: Order, construct: dict[str, Any], output_class: type[StructuredContent]) -> StructuredContentComposer:
        working_memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(concept=get_native_concept(NativeConceptCode.TEXT), content=order, name="order"),
        )
        return StructuredContentComposer(
            templating_style=_TEMPLATING_STYLE,
            construct_blueprint=ConstructBlueprint.make_from_raw(construct),
            working_memory=working_memory,
            output_class=output_class,
        )

    def _check_named_facts(self, error: StructuredContentComposerValueError, *, path: str, segment: str, available_fields: list[str]) -> None:
        # The pipe running the construct gives its own name; here the composer runs alone.
        params = error.with_params(pipe="write_label").to_problem(view=ProblemView.OPERATOR).params
        assert params is not None
        assert params.model_dump(exclude_none=True) == {"pipe": "write_label", "path": path, "segment": segment, "available_fields": available_fields}

    @pytest.mark.parametrize("from_path", _PATHS_CROSSING_NOTHING)
    async def test_an_optional_target_holds_nothing_and_a_defaulted_one_takes_its_default(
        self, load_empty_library: Callable[[], str], from_path: str
    ):
        load_empty_library()
        composer = self._make_composer(
            order=Order(item="Mug"),
            construct={"optional_town": {"from": from_path}, "defaulted_town": {"from": from_path}},
            output_class=TargetAcceptingNothing,
        )

        result = await composer.compose()

        assert isinstance(result, TargetAcceptingNothing)
        assert result.optional_town is None
        assert result.defaulted_town == "unknown"

    async def test_a_required_target_is_refused_as_an_invalid_output(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        composer = self._make_composer(
            order=Order(item="Mug"), construct={"required_town": {"from": "order.address.town"}}, output_class=TargetWithRequiredTown
        )

        with pytest.raises(StructuredContentComposerValidationError, match="required_town") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.PIPE_OUTPUT_INVALID

    async def test_list_to_dict_keyed_by_is_refused(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        composer = self._make_composer(
            order=Order(item="Mug"),
            construct={"lines_by_code": {"from": "order.address.lines", "list_to_dict_keyed_by": "code"}},
            output_class=TargetWithDictField,
        )

        with pytest.raises(StructuredContentComposerTypeError, match="list_to_dict_keyed_by requires") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.PIPE_OUTPUT_INVALID

    @pytest.mark.parametrize(
        ("from_path", "missing_segment", "available_fields"),
        [
            ("order.adress.town", "adress", ["item", "address", "note", "labels", "lines"]),
            ("order.address.twon", "twon", ["town", "region"]),
            ("order.address.town.name", "name", []),
            ("order.note.name", "name", []),
            ("order.labels.color", "color", []),
        ],
    )
    async def test_a_segment_a_present_value_lacks_still_raises(
        self, load_empty_library: Callable[[], str], from_path: str, missing_segment: str, available_fields: list[str]
    ):
        """The refusal names the declared fields at that point, never the inner fields of a text nor the keys of a dictionary."""
        load_empty_library()
        composer = self._make_composer(
            order=Order(item="Mug", address=Address(town="Quimper"), note=TextContent(text="Fragile"), labels={"colour": "blue"}),
            construct={"optional_town": {"from": from_path}},
            output_class=TargetAcceptingNothing,
        )

        with pytest.raises(StructuredContentComposerValueError, match=f"attribute '{missing_segment}' not found") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.METHOD_FIELD_PATH_UNRESOLVED
        self._check_named_facts(exc_info.value, path=from_path, segment=missing_segment, available_fields=available_fields)

    async def test_a_key_attribute_the_items_lack_is_refused_by_name(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        composer = self._make_composer(
            order=Order(item="Mug", lines=[OrderLine(code="A1")]),
            construct={"lines_by_code": {"from": "order.lines", "list_to_dict_keyed_by": "sku"}},
            output_class=TargetWithDictField,
        )

        with pytest.raises(StructuredContentComposerValueError, match="does not have attribute 'sku'") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.METHOD_FIELD_PATH_UNRESOLVED
        self._check_named_facts(exc_info.value, path="order.lines", segment="sku", available_fields=["code"])

    async def test_a_stored_text_is_read_as_its_value_and_never_as_nothing(self, load_empty_library: Callable[[], str]):
        """A stored text's value field holds `None`, its value living at its URL: the path reads the loaded value, or says it was not loaded."""
        load_empty_library()
        stored_note = TextContent(url="pipelex-storage://notes/order-118.txt")
        construct = {"optional_town": {"from": "order.note.text"}}
        order = Order(item="Mug", note=stored_note)

        with pytest.raises(StoredValueNotLoadedError):
            await self._make_composer(order=order, construct=construct, output_class=TargetAcceptingNothing).compose()

        stored_note.accept_loaded_text(text="Leave it at the gate")
        result = await self._make_composer(order=order, construct=construct, output_class=TargetAcceptingNothing).compose()

        assert isinstance(result, TargetAcceptingNothing)
        assert result.optional_town == "Leave it at the gate"
