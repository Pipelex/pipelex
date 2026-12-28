from typing import Any, Callable

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import Field

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.exceptions import WorkingMemoryStuffNotFoundError
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_native_concept
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint
from pipelex.pipe_operators.compose.exceptions import StructuredContentComposerTypeError, StructuredContentComposerValidationError
from pipelex.pipe_operators.compose.structured_content_composer import StructuredContentComposer
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle

_TEMPLATING_STYLE = TemplatingStyle(tag_style=TagStyle.XML)

# The name recorded absent, and an alias whose target is that name.
_ABSENT_NAME = "sender"
_ALIAS_OF_ABSENT_NAME = "shipper"

# Every way a path can start from an absent root: the name read whole, a field of it, a field of a field of it, and the alias.
_PATHS_OVER_AN_ABSENT_ROOT = [
    pytest.param(_ABSENT_NAME, id="plain"),
    pytest.param(f"{_ABSENT_NAME}.name", id="dotted"),
    pytest.param(f"{_ABSENT_NAME}.address.town", id="deeply-dotted"),
    pytest.param(_ALIAS_OF_ABSENT_NAME, id="alias"),
    pytest.param(f"{_ALIAS_OF_ABSENT_NAME}.name", id="dotted-alias"),
]


class SenderContent(StructuredContent):
    """The sender of a parcel."""

    name: str = Field(description="The sender's name")


class TargetAcceptingNothing(StructuredContent):
    """A target whose every field can do without its source, each in its own way."""

    optional_name: str | None = Field(default=None, description="An optional name")
    defaulted_name: str = Field(default="unknown", description="A defaulted name")
    required_nullable_name: str | None = Field(description="A required name that admits None")
    defaulted_nullable_name: str | None = Field(default="unknown", description="A defaulted name that admits None")


class TargetWithRequiredName(StructuredContent):
    """A target whose name is required."""

    required_name: str = Field(description="A required name")


class ReturnSlip(StructuredContent):
    """A slip nested in a label."""

    reason: str = Field(description="Why the parcel comes back")
    optional_name: str | None = Field(default=None, description="Who it comes back to")
    defaulted_name: str = Field(default="unknown", description="Who it comes back to, or the default")


class TargetWithNestedSlip(StructuredContent):
    """A target holding a nested structure."""

    return_slip: ReturnSlip = Field(description="The return slip")


class TargetWithDictField(StructuredContent):
    """A target whose field takes a list turned into a dict, and could hold nothing."""

    parcels_by_code: dict[str, Any] | None = Field(default=None, description="The parcels, by tracking code")


@pytest.mark.asyncio(loop_scope="class")
class TestStructuredContentComposerAbsentInput:
    """A path whose root has a recorded absence gives its target field nothing, as a path reaching an empty field does."""

    @pytest.fixture
    def working_memory_with_absent_sender(self, load_empty_library: Callable[[], str]) -> WorkingMemory:
        load_empty_library()
        working_memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(
                concept=get_native_concept(NativeConceptCode.TEXT),
                content=SenderContent(name="Atelier Morvan"),
                name=_ABSENT_NAME,
            ),
        )
        working_memory.set_alias(_ALIAS_OF_ABSENT_NAME, target=_ABSENT_NAME)
        # Resolving the name as absent removes its value and leaves the alias pointing to it.
        working_memory.record_resolved_absence(
            AbsenceRecord(variable_name=_ABSENT_NAME, kind=AbsenceKind.DECLARED_ABSENT, reason="The parcel names no sender")
        )
        return working_memory

    def _make_composer(
        self, *, construct: dict[str, Any], working_memory: WorkingMemory, output_class: type[StructuredContent]
    ) -> StructuredContentComposer:
        return StructuredContentComposer(
            templating_style=_TEMPLATING_STYLE,
            construct_blueprint=ConstructBlueprint.make_from_raw(construct),
            working_memory=working_memory,
            output_class=output_class,
        )

    @pytest.mark.parametrize("from_path", _PATHS_OVER_AN_ABSENT_ROOT)
    async def test_a_field_that_can_do_without_its_source_holds_nothing_or_its_default(
        self, working_memory_with_absent_sender: WorkingMemory, from_path: str
    ):
        composer = self._make_composer(
            construct={
                "optional_name": {"from": from_path},
                "defaulted_name": {"from": from_path},
                "required_nullable_name": {"from": from_path},
                "defaulted_nullable_name": {"from": from_path},
            },
            working_memory=working_memory_with_absent_sender,
            output_class=TargetAcceptingNothing,
        )

        result = await composer.compose()

        assert isinstance(result, TargetAcceptingNothing)
        assert result.optional_name is None
        assert result.defaulted_name == "unknown"
        assert result.required_nullable_name is None
        assert result.defaulted_nullable_name is None

    async def test_a_required_field_is_refused_as_an_invalid_output(self, working_memory_with_absent_sender: WorkingMemory):
        composer = self._make_composer(
            construct={"required_name": {"from": f"{_ABSENT_NAME}.name"}},
            working_memory=working_memory_with_absent_sender,
            output_class=TargetWithRequiredName,
        )

        with pytest.raises(StructuredContentComposerValidationError, match="required_name") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.PIPE_OUTPUT_INVALID

    async def test_a_nested_construct_follows_the_same_rule(self, working_memory_with_absent_sender: WorkingMemory):
        composer = self._make_composer(
            construct={
                "return_slip": {
                    "reason": "Not collected",
                    "optional_name": {"from": f"{_ALIAS_OF_ABSENT_NAME}.name"},
                    "defaulted_name": {"from": f"{_ABSENT_NAME}.name"},
                }
            },
            working_memory=working_memory_with_absent_sender,
            output_class=TargetWithNestedSlip,
        )

        result = await composer.compose()

        assert isinstance(result, TargetWithNestedSlip)
        assert result.return_slip.reason == "Not collected"
        assert result.return_slip.optional_name is None
        assert result.return_slip.defaulted_name == "unknown"

    async def test_a_value_wins_over_an_absence_noted_under_the_same_name(self, working_memory_with_absent_sender: WorkingMemory):
        """An absence may be noted beside a value, as a skipped pipe's empty list is, and a reader takes the value."""
        working_memory_with_absent_sender.set_stuff(
            name=_ABSENT_NAME,
            stuff=StuffFactory.make_stuff(
                concept=get_native_concept(NativeConceptCode.TEXT),
                content=SenderContent(name="Maëlle Le Gall"),
                name=_ABSENT_NAME,
            ),
        )
        working_memory_with_absent_sender.record_absence(
            AbsenceRecord(variable_name=_ABSENT_NAME, kind=AbsenceKind.NOT_PROVIDED, reason="Noted beside the value")
        )
        composer = self._make_composer(
            construct={"required_name": {"from": f"{_ABSENT_NAME}.name"}},
            working_memory=working_memory_with_absent_sender,
            output_class=TargetWithRequiredName,
        )

        result = await composer.compose()

        assert isinstance(result, TargetWithRequiredName)
        assert result.required_name == "Maëlle Le Gall"

    @pytest.mark.parametrize(
        ("from_path", "field_name", "output_class"),
        [
            pytest.param("recipient", "optional_name", TargetAcceptingNothing, id="plain"),
            pytest.param("recipient.name", "optional_name", TargetAcceptingNothing, id="dotted"),
            pytest.param("recipient.name", "required_name", TargetWithRequiredName, id="dotted-required-field"),
        ],
    )
    async def test_a_name_with_neither_a_value_nor_an_absence_still_raises(
        self, working_memory_with_absent_sender: WorkingMemory, from_path: str, field_name: str, output_class: type[StructuredContent]
    ):
        composer = self._make_composer(
            construct={field_name: {"from": from_path}},
            working_memory=working_memory_with_absent_sender,
            output_class=output_class,
        )

        with pytest.raises(WorkingMemoryStuffNotFoundError, match="recipient") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.RUNTIME_UNEXPECTED

    @pytest.mark.parametrize("from_path", [_ABSENT_NAME, f"{_ABSENT_NAME}.parcels"])
    async def test_list_to_dict_keyed_by_refuses_an_absent_root(self, working_memory_with_absent_sender: WorkingMemory, from_path: str):
        """The modifier needs a list, so even an optional target field cannot do without it."""
        composer = self._make_composer(
            construct={"parcels_by_code": {"from": from_path, "list_to_dict_keyed_by": "code"}},
            working_memory=working_memory_with_absent_sender,
            output_class=TargetWithDictField,
        )

        with pytest.raises(StructuredContentComposerTypeError, match="list_to_dict_keyed_by requires") as exc_info:
            await composer.compose()

        assert exc_info.value.resolve_error_code() == CoreCode.PIPE_OUTPUT_INVALID
