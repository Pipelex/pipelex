"""What a construct step renders and rebuilds, shared by its fields and stated to the work policy as one total."""

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import model_validator
from pytest_mock import MockerFixture

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.repeated_values import RepeatedValuesLimits, RepeatsMeter, repeated_values_limits_slot
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_native_concept
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint
from pipelex.pipe_operators.compose.construct_work import CONSTRUCT_COPIES_SLOT
from pipelex.pipe_operators.compose.structured_content_composer import StructuredContentComposer
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle
from pipelex.tools.templating.text_format import TextFormat
from tests.helpers.recording_work_policy import recording_work_policy

_STYLE = TemplatingStyle(tag_style=TagStyle.NO_TAG, text_format=TextFormat.PLAIN)


class _Draft(StructuredContent):
    title: str
    parts: list[str]


class _Chapter(StructuredContent):
    title: str
    parts: list[str]


class _Price(StructuredContent):
    amount: int


class _PriceInCents(StructuredContent):
    amount: int
    currency: str = "EUR"

    @model_validator(mode="before")
    @classmethod
    def _to_cents(cls, values: dict[str, Any]) -> dict[str, Any]:
        values["amount"] *= 100
        return values


class _Quote(StructuredContent):
    prices: list[_PriceInCents]


class _Folder(StructuredContent):
    first: _Chapter
    second: _Chapter


class _Shelf(StructuredContent):
    folder: _Folder


class _Catalog(StructuredContent):
    drafts: dict[str, _Chapter]


class _Table(StructuredContent):
    numbers: list[int]


class _Series(StructuredContent):
    first: list[float]
    second: list[float]


class _Grid(StructuredContent):
    rows: list[Any]
    columns: dict[str, Any]


class _GridOfLists(StructuredContent):
    first: list[list[Any]]
    second: list[list[Any]]


class _GridOfColumns(StructuredContent):
    first: dict[str, list[Any]]
    second: dict[str, list[Any]]


class _GridOfAnything(StructuredContent):
    first: list[Any]
    second: list[Any]


class _GridByName(StructuredContent):
    first: dict[str, dict[str, Any]]
    second: dict[str, dict[str, Any]]


class _DraftsByTitle(StructuredContent):
    first: dict[str, _Chapter]
    second: dict[str, _Chapter]


class _Letter(StructuredContent):
    greeting: str
    closing: str


class _Mail(StructuredContent):
    subject: str
    letter: _Letter


def _composer(*, blueprint: dict[str, object], output_class: type[StuffContent], contents: dict[str, StuffContent]) -> StructuredContentComposer:
    memory = WorkingMemory()
    for name, content in contents.items():
        stuff = StuffFactory.make_stuff(concept=get_native_concept(NativeConceptCode.ANYTHING), content=content, name=name)
        memory.add_new_stuff(name=name, stuff=stuff)
    return StructuredContentComposer(
        templating_style=_STYLE,
        construct_blueprint=ConstructBlueprint.make_from_raw(blueprint),
        working_memory=memory,
        output_class=output_class,
    )


@pytest.mark.asyncio(loop_scope="class")
class TestConstructWork:
    @pytest.fixture(autouse=True)
    def empty_library(self, load_empty_library: Callable[[], str]) -> None:
        load_empty_library()

    async def test_two_fields_reading_one_value_share_the_value_built_from_it(self) -> None:
        """A value built once as another class serves every field asking for that class, as a value of that class does."""
        composer = _composer(
            blueprint={"first": {"from": "draft"}, "second": {"from": "draft"}},
            output_class=_Folder,
            contents={"draft": _Draft(title="One", parts=["a", "b"])},
        )
        with recording_work_policy() as policy:
            folder = await composer.compose()

        assert isinstance(folder, _Folder)
        assert folder.first == _Chapter(title="One", parts=["a", "b"])
        assert folder.second is folder.first
        assert len(policy.amounts_at(place=WorkPlace.CONSTRUCT_COPIES, measure=WorkMeasure.VALUES)) == 1

    async def test_the_values_rebuilt_are_stated_as_the_total_of_the_step(self) -> None:
        """The fields of a nested table add to the total of the construct holding it."""
        drafts = {name: _Draft(title=name, parts=["a", "b"]) for name in ("one", "two")}
        composer = _composer(
            blueprint={"folder": {"first": {"from": "one"}, "second": {"from": "two"}}},
            output_class=_Shelf,
            contents=dict(drafts),
        )
        with recording_work_policy() as policy:
            await composer.compose()
        amounts = policy.amounts_at(place=WorkPlace.CONSTRUCT_COPIES, measure=WorkMeasure.VALUES)
        assert len(amounts) == 2
        assert amounts[1] == 2 * amounts[0]

    async def test_a_refusal_to_rebuild_reaches_the_caller(self) -> None:
        composer = _composer(
            blueprint={"first": {"from": "draft"}, "second": {"from": "draft"}},
            output_class=_Folder,
            contents={"draft": _Draft(title="One", parts=["a"] * 100)},
        )
        with recording_work_policy(limits={WorkPlace.CONSTRUCT_COPIES: 50}), pytest.raises(WorkRefusedError) as exc_info:
            await composer.compose()
        assert exc_info.value.place == WorkPlace.CONSTRUCT_COPIES

    async def test_values_past_the_repetition_limits_are_refused_before_they_are_built(self, mocker: MockerFixture) -> None:
        """Each draft is rebuilt once: the two together pass the limit that either alone is within."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=RepeatedValuesLimits(max_values=150, max_characters=10_000))
        validate = mocker.spy(_Chapter, "model_validate")
        composer = _composer(
            blueprint={"first": {"from": "one"}, "second": {"from": "two"}},
            output_class=_Folder,
            contents={name: _Draft(title=name, parts=["a"] * 100) for name in ("one", "two")},
        )

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            await composer.compose()

        assert exc_info.value.slot == CONSTRUCT_COPIES_SLOT
        assert exc_info.value.unit == "values"
        assert validate.call_count == 1

    @pytest.mark.parametrize(
        ("path", "content"),
        [
            pytest.param("table.numbers", _Table(numbers=[1] * 100), id="plain-list"),
            pytest.param("table", ListContent[NumberContent](items=[NumberContent(number=1)] * 100), id="list-of-numbers"),
        ],
    )
    async def test_plain_lists_past_the_repetition_limits_are_refused_before_they_are_built(
        self, mocker: MockerFixture, path: str, content: StuffContent
    ) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=RepeatedValuesLimits(max_values=150, max_characters=10_000))
        validate = mocker.spy(_Series, "model_validate")
        composer = _composer(
            blueprint={"first": {"from": path}, "second": {"from": path}},
            output_class=_Series,
            contents={"table": content},
        )

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            await composer.compose()

        assert exc_info.value.slot == CONSTRUCT_COPIES_SLOT
        assert validate.call_count == 0

    @pytest.mark.parametrize(
        ("path", "output_class"),
        [
            pytest.param("grid.rows", _GridOfLists, id="list-of-lists"),
            pytest.param("grid.columns", _GridOfColumns, id="mapping-of-lists"),
        ],
    )
    async def test_the_lists_a_typed_field_builds_again_inside_a_plain_one_count(
        self, mocker: MockerFixture, path: str, output_class: type[StructuredContent]
    ) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=RepeatedValuesLimits(max_values=150, max_characters=10_000))
        validate = mocker.spy(output_class, "model_validate")
        composer = _composer(
            blueprint={"first": {"from": path}, "second": {"from": path}},
            output_class=output_class,
            contents={"grid": _Grid(rows=[[1] * 100], columns={"one": [1] * 100})},
        )

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            await composer.compose()

        assert exc_info.value.slot == CONSTRUCT_COPIES_SLOT
        assert validate.call_count == 0

    async def test_the_lists_an_untyped_field_keeps_inside_a_plain_one_are_not_counted(self, mocker: MockerFixture) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=RepeatedValuesLimits(max_values=150, max_characters=10_000))
        row = [1] * 100
        composer = _composer(
            blueprint={"first": {"from": "grid.rows"}, "second": {"from": "grid.rows"}},
            output_class=_GridOfAnything,
            contents={"grid": _Grid.model_construct(rows=[row], columns={})},
        )

        grid = await composer.compose()

        assert isinstance(grid, _GridOfAnything)
        assert grid.first[0] is row
        assert grid.second[0] is row

    @pytest.mark.parametrize(
        ("path", "content", "output_class"),
        [
            pytest.param(
                "drafts",
                ListContent[_Draft](items=[_Draft(title=str(index), parts=["a"] * 8) for index in range(10)]),
                _DraftsByTitle,
                id="structures",
            ),
            pytest.param(
                "drafts.rows",
                _Grid(rows=[{"title": str(index), **{f"field_{number}": number for number in range(5)}} for index in range(10)], columns={}),
                _GridByName,
                id="plain-mappings",
            ),
        ],
    )
    async def test_lists_keyed_by_an_attribute_past_the_repetition_limits_are_refused_before_they_are_built(
        self, mocker: MockerFixture, path: str, content: StuffContent, output_class: type[StructuredContent]
    ) -> None:
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=RepeatedValuesLimits(max_values=150, max_characters=10_000))
        validate = mocker.spy(output_class, "model_validate")
        keyed: dict[str, object] = {"from": path, "list_to_dict_keyed_by": "title"}
        composer = _composer(blueprint={"first": keyed, "second": keyed}, output_class=output_class, contents={"drafts": content})

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            await composer.compose()

        assert exc_info.value.slot == CONSTRUCT_COPIES_SLOT
        assert validate.call_count == 0

    async def test_a_list_keyed_by_an_attribute_counts_as_a_copy_of_its_items(self) -> None:
        """The items keep their names in the mapping, so a name two items share leaves the others matched to their source."""
        drafts = ListContent[_Draft](items=[_Draft(title=title, parts=[title] * 20) for title in ("one", "one", "two", "three")])
        composer = _composer(
            blueprint={"drafts": {"from": "drafts", "list_to_dict_keyed_by": "title"}}, output_class=_Catalog, contents={"drafts": drafts}
        )
        catalog = await composer.compose()

        meter = RepeatsMeter()
        meter.add(value=drafts)
        for origin, copied in composer.construct_work.copies:
            meter.note_copy(origin=origin, copied=copied, owner=catalog, is_rebuilt=True)
        written_before = meter.written.values
        repeated_values = meter.add(value=catalog).values

        # Only the catalog itself, its mapping and the three names it is keyed by are new.
        assert meter.written.values - written_before - repeated_values <= 5

    async def test_a_value_of_the_fields_own_class_is_never_counted(self) -> None:
        chapter = _Chapter(title="One", parts=["a"])
        composer = _composer(
            blueprint={"first": {"from": "chapter"}, "second": {"from": "chapter"}}, output_class=_Folder, contents={"chapter": chapter}
        )
        with recording_work_policy() as policy:
            folder = await composer.compose()
        assert isinstance(folder, _Folder)
        assert folder.first is folder.second
        assert policy.requests == []

    async def test_the_texts_rendered_are_stated_as_the_total_of_the_step(self) -> None:
        composer = _composer(
            blueprint={"subject": {"template": "Hello"}, "letter": {"greeting": {"template": "Dear reader"}, "closing": {"template": "Bye"}}},
            output_class=_Mail,
            contents={},
        )
        with recording_work_policy() as policy:
            await composer.compose()
        assert policy.amounts_at(place=WorkPlace.CONSTRUCT_TEXTS, measure=WorkMeasure.ITEMS) == [1, 1, 2, 2, 3, 3]
        assert policy.amounts_at(place=WorkPlace.CONSTRUCT_TEXTS, measure=WorkMeasure.CHARACTERS) == [0, 5, 5, 16, 16, 19]

    async def test_an_item_s_validator_that_edits_its_input_runs_once_on_each_item(self) -> None:
        """The check that an item fits its class leaves nothing of itself in the item the output is built from."""
        composer = _composer(
            blueprint={"prices": {"from": "prices"}},
            output_class=_Quote,
            contents={"prices": ListContent[_Price](items=[_Price(amount=2), _Price(amount=3)])},
        )
        with recording_work_policy() as policy:
            quote = await composer.compose()

        assert isinstance(quote, _Quote)
        assert [price.amount for price in quote.prices] == [200, 300]
        # Each item is written out to check it, then for the output: two items of two values, twice.
        assert policy.amounts_at(place=WorkPlace.CONSTRUCT_COPIES, measure=WorkMeasure.VALUES) == [8]
