import math
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Any

import pytest
from faker.providers.date_time import Provider as FakerDateTimeProvider
from pydantic import AwareDatetime, Field, FutureDate, NaiveDatetime, PastDate, create_model

from pipelex.cogt.content_generation.contract_fact_mocks import MOCK_NUMBER_WINDOW, mock_number
from pipelex.cogt.content_generation.dry_mock import build_mock_object, build_mock_objects
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.language.contract_facts import constraint_break_message
from tests.helpers.mock_scopes import separate_mock_scopes

_BUILDS = 200

_OPEN_UNIT_RANGE: Any = Annotated[int | float, Field(gt=0, lt=1)]


class _Lap(StructuredContent):
    entry_count: int
    exit_count: float | None = None
    entry_day: date
    exit_day: date | None = None


class _Journey(StructuredContent):
    first_count: int
    distance: float
    limit: NumberContent
    spare: NumberContent | None = None
    first_day: date
    lap: _Lap
    last_count: int | float
    last_day: date | None = None
    opened_at: datetime
    closed_at: datetime | None = None
    settled_on: DateContent


def _built_values(*, annotation: Any) -> list[Any]:
    """The values many mocks of a one-field structure hold, each mock built on its own."""
    model = create_model("OneFieldModel", __base__=StructuredContent, value=(annotation, ...))
    factory = DryRunFactory.make_dry_run_factory(model)
    return [getattr(factory.build(), "value") for _ in separate_mock_scopes(count=_BUILDS)]  # ruff: ignore[get-attr-with-constant]


def _moment(*, year: int, offset: tzinfo | None = None) -> datetime:
    return datetime(year, 1, 1, tzinfo=offset)


def _forbid_the_clock(*, monkeypatch: pytest.MonkeyPatch) -> None:
    for clock_reader in ("_parse_date_time", "_parse_start_datetime", "_parse_end_datetime", "_parse_date"):
        monkeypatch.setattr(FakerDateTimeProvider, clock_reader, _fail_on_clock)


def _fail_on_clock(*_args: Any, **_kwargs: Any) -> Any:
    msg = "A mock read the clock"
    raise AssertionError(msg)


class TestMockNumbersAndDates:
    @pytest.mark.parametrize(
        ("annotation", "number_type"),
        [
            pytest.param(int, int, id="integer"),
            pytest.param(float, float, id="number-field"),
            pytest.param(int | float, int, id="integer-or-number"),
            pytest.param(int | None, int, id="optional-integer"),
            pytest.param(int | float | None, int, id="optional-integer-or-number"),
            pytest.param(Decimal, Decimal, id="decimal"),
        ],
    )
    def test_an_unbounded_number_is_small_whole_and_positive(self, annotation: Any, number_type: type[Any]) -> None:
        for value in _built_values(annotation=annotation):
            assert type(value) is number_type
            assert value == int(value)
            assert int(value) in MOCK_NUMBER_WINDOW

    def test_an_unbounded_number_content_counts_a_loop(self) -> None:
        """A template looping up to a mocked `Number` iterates more than once: the number is an integer inside the window."""
        factory = DryRunFactory.make_dry_run_factory(NumberContent)
        for _ in separate_mock_scopes(count=_BUILDS):
            number = factory.build(factory_use_construct=True).number
            assert isinstance(number, int)
            assert number in MOCK_NUMBER_WINDOW
            assert len(range(1, number + 1)) > 1

    def test_a_number_content_rebuilt_from_its_schema_is_an_integer_too(self) -> None:
        """A worker mocks the class it rebuilds from the output's JSON schema, which gets the same numbers."""
        rebuilt = SchemaToModelFactory.make_from_json_schema(schema=NumberContent.model_json_schema(), class_name="Quantity")
        for _ in separate_mock_scopes(count=_BUILDS):
            number = build_mock_object(rebuilt).model_dump()["number"]
            assert isinstance(number, int)
            assert number in MOCK_NUMBER_WINDOW

    def test_the_window_starts_above_one(self) -> None:
        assert MOCK_NUMBER_WINDOW.start == 2
        assert MOCK_NUMBER_WINDOW.stop < 1000

    @pytest.mark.parametrize(
        ("facts", "allowed"),
        [
            pytest.param({"minimum": 0}, MOCK_NUMBER_WINDOW, id="minimum-below-the-window"),
            pytest.param({"maximum": 1_000_000_000}, MOCK_NUMBER_WINDOW, id="maximum-past-the-window"),
            pytest.param({"minimum": 0, "maximum": 1_000_000_000}, MOCK_NUMBER_WINDOW, id="both-around-the-window"),
            pytest.param({"minimum": 0, "maximum": math.inf}, MOCK_NUMBER_WINDOW, id="infinite-maximum"),
            pytest.param({"minimum": 1, "maximum": 5}, range(1, 6), id="narrow-range"),
            pytest.param({"minimum": 0, "maximum": 3}, range(1, 4), id="narrow-range-from-zero"),
            pytest.param({"minimum": 0, "maximum": 6}, range(1, 6), id="just-enough-inside"),
            pytest.param({"minimum": 0, "maximum": 10}, range(1, 10), id="enough-inside"),
            pytest.param({"minimum": 1, "maximum": 10}, range(2, 10), id="enough-above-one"),
            pytest.param({"exclusive_minimum": 2, "exclusive_maximum": 5}, range(3, 5), id="exclusive-bounds"),
            pytest.param({"minimum": 2.5, "maximum": 4.5}, range(3, 5), id="fractional-bounds"),
            pytest.param({"minimum": 1900, "maximum": 2100}, range(1901, 2100), id="range-above-the-window"),
            pytest.param({"minimum": 1000}, range(1001, 1001 + len(MOCK_NUMBER_WINDOW)), id="minimum-above-the-window"),
            pytest.param({"exclusive_minimum": 1000}, range(1001, 1001 + len(MOCK_NUMBER_WINDOW)), id="exclusive-minimum-above-the-window"),
            pytest.param({"minimum": 0, "maximum": 2}, range(1, 3), id="one-inside"),
            pytest.param({"minimum": -10, "maximum": 0}, range(-9, 0), id="negative-range"),
            pytest.param({"maximum": 0}, range(-24, 0), id="nothing-above-zero"),
            pytest.param({"minimum": -5, "maximum": 5}, range(1, 6), id="range-around-zero"),
            pytest.param({"maximum": -5}, range(-29, -5), id="maximum-below-the-window"),
        ],
    )
    def test_a_bounded_number_is_whole_and_clear_of_its_bounds_where_enough_are_inside(self, facts: dict[str, Any], allowed: range) -> None:
        for _ in separate_mock_scopes(count=_BUILDS):
            number = mock_number(facts=facts)
            assert isinstance(number, int)
            assert number in allowed
            assert constraint_break_message(value=number, facts=facts) is None

    @pytest.mark.parametrize(
        "facts",
        [
            pytest.param({"exclusive_minimum": 0, "exclusive_maximum": 1}, id="open-unit-range"),
            pytest.param({"minimum": 0.2, "maximum": 0.8}, id="closed-range"),
            pytest.param({"minimum": 0, "maximum": 1}, id="closed-unit-range"),
            pytest.param({"minimum": 1, "maximum": 2}, id="two-whole-bounds"),
            pytest.param({"minimum": -1, "maximum": 1}, id="only-zero-inside"),
        ],
    )
    def test_a_range_with_no_whole_number_inside_gives_a_fraction(self, facts: dict[str, Any]) -> None:
        """A template may divide by a number, by its distance to a bound or by its distance to the next one: none is zero."""
        lower: float = facts["minimum"] if "minimum" in facts else facts["exclusive_minimum"]
        upper: float = facts["maximum"] if "maximum" in facts else facts["exclusive_maximum"]
        for _ in separate_mock_scopes(count=_BUILDS):
            first, second = mock_number(facts=facts), mock_number(facts=facts)
            assert lower < first < upper
            assert lower < second < upper
            assert first != second
            assert first != 0
            assert second != 0

    @pytest.mark.parametrize(
        ("annotation", "constraints", "expected"),
        [
            pytest.param(int, {"ge": 0, "le": 1}, {1}, id="integer-unit-range"),
            pytest.param(int, {"ge": -1, "le": 1}, {-1, 1}, id="integer-around-zero"),
            pytest.param(int, {"ge": 0, "le": 0}, {0}, id="integer-zero-alone"),
            pytest.param(float, {"ge": 0, "le": 0}, {0.0}, id="number-zero-alone"),
            pytest.param(float, {"ge": 0.5, "le": 0.5}, {0.5}, id="number-one-value"),
            pytest.param(int, {"ge": 7, "le": 7}, {7}, id="integer-one-value"),
            pytest.param(int, {"ge": 0, "le": 10, "multiple_of": 5}, {5, 10}, id="multiples"),
            pytest.param(int, {"ge": 0, "le": 5, "multiple_of": 5}, {5}, id="multiple-on-the-bound"),
            pytest.param(int, {"ge": -10, "le": 0, "multiple_of": 5}, {-5, -10}, id="negative-multiples"),
            pytest.param(int, {"ge": 11, "le": 21, "multiple_of": -5}, {15, 20}, id="multiples-of-a-negative-number"),
            pytest.param(float, {"ge": 0, "le": 1, "multiple_of": 0.5}, {0.5, 1.0}, id="fractional-multiples"),
        ],
    )
    def test_a_field_with_few_numbers_takes_every_one_but_zero(self, annotation: Any, constraints: dict[str, Any], expected: set[float]) -> None:
        """Mocks built apart start anywhere among the numbers of the field, and at zero only when it takes nothing else."""
        values = _built_values(annotation=Annotated[annotation, Field(**constraints)])
        assert all(type(value) is annotation for value in values)
        assert set(values) == expected

    @pytest.mark.parametrize(
        "annotation",
        [
            pytest.param(_OPEN_UNIT_RANGE, id="annotated-union"),
            pytest.param(_OPEN_UNIT_RANGE | None, id="optional"),
            pytest.param(Annotated[int | float | None, Field(ge=0, le=1)], id="closed-range"),
            pytest.param(Annotated[int | float, Field(gt=-1, lt=1)], id="only-zero-inside"),
        ],
    )
    def test_an_integer_or_number_field_with_no_whole_number_inside_takes_a_fraction(self, annotation: Any) -> None:
        for value in _built_values(annotation=annotation):
            assert type(value) is float
            assert -1 < value < 1
            assert value != 0

    def test_an_integer_or_number_field_with_a_whole_number_inside_takes_it(self) -> None:
        assert {type(value) for value in _built_values(annotation=Annotated[int | float, Field(ge=0, le=10)])} == {int}

    def test_a_minimum_is_not_the_mock_of_a_multiple_either(self) -> None:
        for value in _built_values(annotation=Annotated[int, Field(ge=1000, multiple_of=10)]):
            assert value > 1000
            assert value % 10 == 0

    @pytest.mark.parametrize(
        ("facts", "expected"),
        [
            pytest.param({"minimum": 1, "maximum": 3}, {1, 2, 3}, id="three"),
            pytest.param({"minimum": 0, "maximum": 2}, {1, 2}, id="never-zero"),
            pytest.param({"minimum": 4, "maximum": 5}, {4, 5}, id="bounds-alone"),
            pytest.param({"minimum": 1, "maximum": 5}, {1, 2, 3, 4, 5}, id="five"),
            pytest.param({"minimum": 0, "maximum": 10}, set(range(1, 10)), id="enough-inside"),
            pytest.param({"minimum": -3, "maximum": 3}, {-3, -2, -1, 1, 2, 3}, id="few-around-zero"),
        ],
    )
    def test_consecutive_numbers_are_all_taken_before_one_twice(self, facts: dict[str, Any], expected: set[int]) -> None:
        for _ in separate_mock_scopes(count=20):
            assert {mock_number(facts=facts, takes_fractions=False) for _ in expected} == expected

    @pytest.mark.parametrize("annotation", [NumberContent, float])
    def test_a_score_from_zero_to_one_divides_on_both_sides(self, annotation: Any) -> None:
        """`1 / score` and `1 / (1 - score)` are both rendered, for a concept-typed field and for a field of its own type."""
        score = constrained_annotation(annotation=annotation, facts={"minimum": 0, "maximum": 1}, states_schema=annotation is float)
        model = create_model("ScoreModel", __base__=StructuredContent, score=(score, ...), other_score=(score, ...))
        for _ in separate_mock_scopes(count=_BUILDS):
            built = build_mock_object(model).model_dump()
            scores = [built[name]["number"] if annotation is NumberContent else built[name] for name in ("score", "other_score")]
            assert all(0 < score < 1 for score in scores)
            assert scores[0] != scores[1]

    @pytest.mark.parametrize(
        "constraints",
        [
            pytest.param({"ge": 0, "le": math.inf}, id="infinite-maximum"),
            pytest.param({"ge": -math.inf, "le": 10}, id="infinite-minimum"),
            pytest.param({"ge": 0, "le": math.inf, "multiple_of": 0.5}, id="infinite-maximum-of-a-multiple"),
            pytest.param({"gt": 1e20, "le": 2e20}, id="past-every-whole-float"),
            pytest.param({"gt": 1e18, "le": 2e18}, id="past-most-whole-floats"),
            pytest.param({"gt": 1e20}, id="open-past-every-whole-float"),
            pytest.param({"lt": -1e20}, id="open-below-every-whole-float"),
            pytest.param({"gt": 1.0, "le": 1.0000000000000002}, id="one-float"),
        ],
    )
    def test_bounds_a_whole_number_cannot_be_held_between_are_honoured(self, constraints: dict[str, Any]) -> None:
        """The build validates each value, so a mock past its bounds fails it."""
        assert all(type(value) is float for value in _built_values(annotation=Annotated[float, Field(**constraints)]))

    def test_a_date_after_the_last_ones_is_still_a_date(self) -> None:
        earliest = date(9999, 12, 20)
        for value in _built_values(annotation=Annotated[date, Field(gt=earliest)]):
            assert value > earliest

    @pytest.mark.parametrize(
        ("constraints", "offset"),
        [
            pytest.param({"ge": date(2031, 5, 1)}, None, id="date"),
            pytest.param({"gt": date(2031, 5, 1), "le": date(2031, 5, 9)}, None, id="two-dates"),
            pytest.param({"ge": datetime(2031, 5, 1, 8), "le": date(2031, 5, 9)}, None, id="datetime-and-date"),
            pytest.param({"ge": date(2031, 5, 1), "le": datetime(2031, 5, 9, tzinfo=UTC)}, UTC, id="date-and-aware-datetime"),
            pytest.param({"ge": datetime(2031, 5, 1, tzinfo=UTC), "le": datetime(2031, 5, 9)}, UTC, id="aware-and-naive-datetimes"),
        ],
    )
    def test_a_datetime_takes_bounds_of_other_types(self, constraints: dict[str, Any], offset: tzinfo | None) -> None:
        """Pydantic takes a date as a datetime's bound, and compares a bound with an offset to a value without one."""
        for value in _built_values(annotation=Annotated[datetime, Field(**constraints)]):
            assert value.replace(tzinfo=None) >= datetime(2031, 5, 1)
            assert value.tzinfo == offset

    @pytest.mark.parametrize("opening_hour", [pytest.param(8, id="a-whole-day-inside"), pytest.param(10, id="only-a-part-of-a-day-inside")])
    def test_a_datetime_between_close_bounds_is_strictly_between_them(self, opening_hour: int) -> None:
        """A mock datetime is a whole number of days after 09:00, but for bounds with no such moment inside."""
        opening, closing = datetime(2031, 5, 1, opening_hour), datetime(2031, 5, 1, 18)
        for value in _built_values(annotation=Annotated[datetime, Field(ge=opening, le=closing)]):
            assert opening < value < closing

    def test_an_honouring_example_comes_first(self) -> None:
        facts = {"minimum": 0, "examples": [0.5, 12_000_000, -1]}
        drawn = {mock_number(facts=facts) for _ in separate_mock_scopes(count=_BUILDS)}
        assert drawn <= {0.5, 12_000_000}

    @pytest.mark.parametrize(
        ("annotation", "facts", "allowed"),
        [
            pytest.param(int, {"minimum": 0}, MOCK_NUMBER_WINDOW, id="integer-minimum"),
            pytest.param(float, {"maximum": 1_000_000_000}, MOCK_NUMBER_WINDOW, id="number-maximum"),
            pytest.param(float, {"minimum": 0, "maximum": 100}, range(2, 101), id="number-range"),
        ],
    )
    @pytest.mark.parametrize("is_optional", [False, True])
    def test_a_bounded_field_takes_a_number_near_the_window(self, annotation: Any, facts: dict[str, Any], allowed: range, is_optional: bool) -> None:
        """The bounds of a field typed by a field type, which pydantic states natively, are honoured as a concept's are."""
        constrained = constrained_annotation(annotation=annotation, facts=facts)
        for value in _built_values(annotation=constrained | None if is_optional else constrained):
            assert type(value) is annotation
            assert value in allowed

    def test_a_multiple_is_still_honoured(self) -> None:
        for value in _built_values(annotation=Annotated[int, Field(ge=10, multiple_of=5)]):
            assert value >= 10
            assert value % 5 == 0

    def test_numbers_and_dates_increase_in_declaration_order(self) -> None:
        """Every number, date and datetime of a mock is greater than the one before it, nested structures included."""
        for _ in separate_mock_scopes(count=_BUILDS):
            journey = build_mock_object(_Journey)
            assert journey.spare is not None
            assert journey.lap.exit_count is not None
            numbers = [
                journey.first_count,
                journey.distance,
                journey.limit.number,
                journey.spare.number,
                journey.lap.entry_count,
                journey.lap.exit_count,
                journey.last_count,
            ]
            assert all(before < after for before, after in pairwise(numbers)), numbers
            assert journey.lap.exit_day is not None
            assert journey.last_day is not None
            days = [journey.first_day, journey.lap.entry_day, journey.lap.exit_day, journey.last_day, journey.settled_on.date]
            assert all(before < after for before, after in pairwise(days)), days
            assert journey.closed_at is not None
            assert journey.opened_at < journey.closed_at

    @pytest.mark.parametrize("facts", [{"minimum": 1900, "maximum": 2100}, {"minimum": 0, "maximum": 100}, {"minimum": 1000}])
    def test_bounded_numbers_of_one_structure_increase_too(self, facts: dict[str, Any]) -> None:
        bounded: Any = constrained_annotation(annotation=NumberContent, facts=facts, states_schema=False)
        model = create_model("BoundedPairModel", __base__=StructuredContent, start=(bounded, ...), end=(bounded, ...))
        for _ in separate_mock_scopes(count=_BUILDS):
            built = build_mock_object(model).model_dump()
            assert built["start"]["number"] < built["end"]["number"]

    def test_the_numbers_of_a_list_of_mocks_all_differ(self) -> None:
        for _ in separate_mock_scopes(count=_BUILDS):
            counts = [number for lap in build_mock_objects(_Lap, count=3) for number in (lap.entry_count, lap.exit_count)]
            assert len(set(counts)) == len(counts)

    def test_two_separate_mocks_rarely_share_a_number(self) -> None:
        """The mocks of two slots are numbered apart, so a difference between them is seldom zero."""
        factory = DryRunFactory.make_dry_run_factory(NumberContent)
        numbers = {factory.build().number for _ in separate_mock_scopes(count=_BUILDS)}
        assert len(numbers) > 12

    def test_a_mock_holding_very_many_numbers_stays_in_the_window(self) -> None:
        many_fields: dict[str, Any] = {f"field_{index_field}": (int, ...) for index_field in range(500)}
        many_numbers_model: type[StructuredContent] = create_model("ManyNumbersModel", __base__=StructuredContent, **many_fields)
        values = build_mock_object(many_numbers_model).model_dump().values()
        assert all(value in MOCK_NUMBER_WINDOW for value in values)

    @pytest.mark.parametrize(
        ("annotation", "earliest", "latest"),
        [
            pytest.param(date, date(2025, 1, 1), date(2025, 12, 31), id="date"),
            pytest.param(datetime, _moment(year=2025), _moment(year=2026), id="datetime"),
            pytest.param(NaiveDatetime, _moment(year=2025), _moment(year=2026), id="naive-datetime"),
            pytest.param(AwareDatetime, _moment(year=2025, offset=UTC), _moment(year=2026, offset=UTC), id="aware-datetime"),
            pytest.param(time, time.min, time.max, id="time"),
            pytest.param(timedelta, timedelta(hours=1), timedelta(days=30), id="duration"),
            pytest.param(PastDate, date(2025, 1, 1), date(2025, 12, 31), id="past-date"),
            pytest.param(FutureDate, date(2100, 1, 1), date(2101, 1, 1), id="future-date"),
            pytest.param(Annotated[date, Field(ge=date(2031, 5, 1), lt=date(2031, 5, 4))], date(2031, 5, 1), date(2031, 5, 3), id="bounded-date"),
            pytest.param(Annotated[date, Field(le=date(2001, 1, 1))], date(2000, 12, 8), date(2000, 12, 31), id="date-with-an-early-end"),
            pytest.param(
                Annotated[datetime, Field(gt=_moment(year=2031, offset=UTC))],
                _moment(year=2031, offset=UTC),
                _moment(year=2032, offset=UTC),
                id="bounded-aware-datetime",
            ),
        ],
    )
    def test_no_date_or_time_reads_the_clock(self, annotation: Any, earliest: Any, latest: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Polyfactory's own dates and times count from today, through Faker's parser of relative dates."""
        _forbid_the_clock(monkeypatch=monkeypatch)
        for value in _built_values(annotation=annotation):
            assert type(value) is type(earliest)
            assert earliest <= value <= latest

    @pytest.mark.parametrize("container", [dict, list, tuple, set, frozenset])
    def test_a_container_of_anything_holds_texts(self, container: type[Any], monkeypatch: pytest.MonkeyPatch) -> None:
        """Polyfactory fills a bare container with a mix that holds dates read from the clock and numbers of any size."""
        _forbid_the_clock(monkeypatch=monkeypatch)
        for value in _built_values(annotation=container):
            assert type(value) is container
            assert value
            assert all(isinstance(item, str) for item in (value.values() if container is dict else value))

    def test_a_loop_between_the_hours_of_two_times_iterates(self) -> None:
        model = create_model("OpeningHoursModel", __base__=StructuredContent, opens=(time, ...), closes=(time, ...))
        for _ in separate_mock_scopes(count=_BUILDS):
            built = build_mock_object(model).model_dump()
            assert built["opens"].hour < built["closes"].hour
