from typing import Annotated, Any, Callable

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, Field

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_native_concept
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint
from pipelex.pipe_operators.compose.exceptions import ConstructFieldBlueprintTypeError
from pipelex.pipe_operators.compose.structured_content_composer import StructuredContentComposer
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle


class RepairSlip(StructuredContent):
    reason: str = Field(description="Why the bike comes in")


class RepairReceipt(StructuredContent):
    reason: str = Field(description="What was paid for")


class PlainRepairSlip(BaseModel):
    reason: str = Field(description="Why the bike comes in")


class RepairTicket(StructuredContent):
    """A ticket with one field per type a nested table may meet."""

    text: str | None = Field(default=None, description="A text")
    free_dict: dict[str, str] = Field(default_factory=dict, description="A dict no structure describes")
    optional_dict: dict[str, str] | None = Field(default=None, description="An optional dict")
    annotated_dict: Annotated[dict[str, str], "by part"] | None = Field(default=None, description="An annotated dict")
    texts: list[str] | None = Field(default=None, description="A list of texts")
    slips: list[RepairSlip] | None = Field(default=None, description="A list of structures")
    slips_by_part: dict[str, RepairSlip] | None = Field(default=None, description="A dict of structures")
    anything: Any = Field(default=None, description="Any value")
    slip_or_receipt: RepairSlip | RepairReceipt | None = Field(default=None, description="One structure or another")

    slip: RepairSlip | None = Field(default=None, description="A structure")
    plain_slip: PlainRepairSlip | None = Field(default=None, description="A model which is no content of its own")
    annotated_slip: Annotated[RepairSlip, "the slip"] | None = Field(default=None, description="An annotated structure")
    annotated_optional_slip: Annotated[RepairSlip | None, "the slip"] | None = Field(default=None, description="An annotated optional structure")


@pytest.mark.asyncio(loop_scope="class")
class TestComposerNestedFieldType:
    """A nested table builds a structure, so the composer refuses one under a field of any other type."""

    def _make_composer(self, *, construct: dict[str, Any]) -> StructuredContentComposer:
        return StructuredContentComposer(
            templating_style=TemplatingStyle(tag_style=TagStyle.XML),
            construct_blueprint=ConstructBlueprint.make_from_raw(construct),
            working_memory=WorkingMemoryFactory.make_from_single_stuff(
                stuff=StuffFactory.make_stuff(
                    concept=get_native_concept(NativeConceptCode.TEXT), content=TextContent(text="Flat tyre"), name="complaint"
                ),
            ),
            output_class=RepairTicket,
        )

    @pytest.mark.parametrize(
        ("topic", "nested_table"),
        [
            ("from", {"reason": {"from": "complaint"}}),
            ("template", {"reason": {"template": "Reason: $complaint"}}),
            ("fixed", {"reason": "Flat tyre"}),
            ("nested", {"reason": {"detail": "Flat tyre"}}),
        ],
    )
    @pytest.mark.parametrize(
        ("field_name", "shown_type"),
        [
            ("text", "`str`"),
            ("free_dict", "`dict[str, str]`"),
            ("optional_dict", "`dict[str, str]`"),
            ("annotated_dict", "`dict[str, str]`"),
            ("texts", "`list[str]`"),
            ("slips", "`list[RepairSlip]`"),
            ("slips_by_part", "`dict[str, RepairSlip]`"),
            ("anything", "`Any`"),
            ("slip_or_receipt", "`RepairSlip | RepairReceipt | None`"),
        ],
    )
    async def test_a_nested_table_under_another_type_is_refused(
        self, field_name: str, shown_type: str, topic: str, nested_table: dict[str, Any], load_empty_library: Callable[[], str]
    ):
        """Both walks of the construct refuse it: the one finding the paths to load, which runs first, and the composition."""
        load_empty_library()
        composer = self._make_composer(construct={field_name: nested_table})

        with pytest.raises(ConstructFieldBlueprintTypeError) as paths_exc_info:
            composer.from_paths_extracting_values()
        with pytest.raises(ConstructFieldBlueprintTypeError) as compose_exc_info:
            await composer.compose()

        for refusal in (paths_exc_info.value, compose_exc_info.value):
            assert refusal.resolve_error_code() == CoreCode.METHOD_SCHEMA_VIOLATION, topic
            assert f"'{field_name}' of RepairTicket" in refusal.message, topic
            assert refusal.given_params["field_path"] == f"construct.{field_name}", topic
            finding = refusal.given_params["finding"]
            assert finding in refusal.message, topic
            assert f"the field is a {shown_type}" in finding, topic
            assert '`{ from = "..." }`' in finding, topic
            assert "a concept whose structure" in finding, topic

    async def test_the_refusal_locates_a_field_of_a_nested_structure(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        composer = self._make_composer(construct={"slip": {"reason": {"detail": {"from": "complaint"}}}})

        with pytest.raises(ConstructFieldBlueprintTypeError) as exc_info:
            await composer.compose()

        assert exc_info.value.given_params["field_path"] == "construct.slip.reason"

    @pytest.mark.parametrize("field_name", ["slip", "plain_slip", "annotated_slip", "annotated_optional_slip"])
    async def test_a_nested_table_under_a_structure_is_composed(self, field_name: str, load_empty_library: Callable[[], str]):
        load_empty_library()
        composer = self._make_composer(construct={field_name: {"reason": {"from": "complaint"}}})

        assert composer.from_paths_extracting_values() == frozenset({"complaint"})
        ticket = await composer.compose()

        assert getattr(ticket, field_name).reason == "Flat tyre"
