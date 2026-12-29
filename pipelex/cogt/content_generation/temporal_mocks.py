"""Mock dates, datetimes, times and durations, for the dry run.

Each is computed from its rank in the mock (`mock_draws`), counted from a fixed day and never from today, so a loop over
the days between two dates iterates when a structure declares the first before the last, and a mock is the same whatever
the day it is built.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, TypeVar

from pydantic import AwareDatetime, FutureDate, FutureDatetime, NaiveDatetime, PastDate, PastDatetime

from pipelex.cogt.content_generation.contract_fact_mocks import mock_number
from pipelex.cogt.content_generation.mock_draws import RANK_SPACING, MockValueKind, take_mock_rank
from pipelex.language.contract_facts import ContractFactKey

_START = datetime(2025, 1, 6, 9, 0)
"""The fixed moment mock dates and datetimes are counted from."""

_START_DAY = _START.date()

_FUTURE_START = datetime(2100, 1, 4, 9, 0)
"""The fixed moment mocks of pydantic's future dates are counted from."""

_ONE_DAY = timedelta(days=1)
_HOURS_PER_DAY = 24
_MINUTES_PER_OFFSET = 60 // RANK_SPACING

_DateT = TypeVar("_DateT", bound=date)


def mock_days(*, bounds: Mapping[str, Any] | None = None, kind: MockValueKind, takes_fractions: bool) -> timedelta:
    """How long after its fixed start a mock date or datetime comes: a number of days, later for each next rank.

    `bounds` are the site's, as lengths of time from the same start, under the keys of the contract facts stating bounds. With
    `takes_fractions`, bounds less than two days apart give a part of a day.
    """
    facts = {key: bound / _ONE_DAY for key, bound in (bounds or {}).items()}
    return timedelta(days=mock_number(facts=facts, kind=kind, takes_fractions=takes_fractions))


def _reached_bounds(*, bounds: Mapping[str, _DateT] | None, latest: _DateT) -> dict[str, _DateT]:
    """The site's bounds, with the latest date there is as the upper one of a site that states a lower one alone."""
    if not bounds or ContractFactKey.MAXIMUM in bounds or ContractFactKey.EXCLUSIVE_MAXIMUM in bounds:
        return dict(bounds or {})
    return {**bounds, ContractFactKey.MAXIMUM: latest}


def mock_date(*, start: date = _START_DAY, bounds: Mapping[str, date] | None = None) -> date:
    """A date some days after `start`, inside the site's bounds."""
    lengths = {key: bound - start for key, bound in _reached_bounds(bounds=bounds, latest=date.max).items()}
    return start + mock_days(bounds=lengths, kind=MockValueKind.DATE, takes_fractions=False)


def mock_datetime(*, start: datetime = _START, bounds: Mapping[str, date] | None = None) -> datetime:
    """A datetime some days after `start`, inside the site's bounds and with their UTC offset.

    Bounds are read as pydantic reads them: a date is its midnight, and a bound without an offset has that of the value.
    """
    moments = {key: bound if isinstance(bound, datetime) else datetime.combine(bound, time()) for key, bound in (bounds or {}).items()}
    offset = next((moment.tzinfo for moment in moments.values() if moment.tzinfo is not None), start.tzinfo)
    start = start.replace(tzinfo=offset)
    moments = {key: moment if moment.tzinfo is not None else moment.replace(tzinfo=offset) for key, moment in moments.items()}
    lengths = {key: moment - start for key, moment in _reached_bounds(bounds=moments, latest=datetime.max.replace(tzinfo=offset)).items()}
    return start + mock_days(bounds=lengths, kind=MockValueKind.DATETIME, takes_fractions=True)


def mock_time() -> time:
    """A time of day, in a later hour for each next rank, starting over past midnight, and at another minute for each day over."""
    hour, offset, nb_repeats = take_mock_rank(kind=MockValueKind.TIME).spaced(nb_turns=_HOURS_PER_DAY)
    nb_seconds, minutes = divmod(nb_repeats, _MINUTES_PER_OFFSET)
    return time(hour=hour, minute=offset * _MINUTES_PER_OFFSET + minutes, second=nb_seconds % 60)


def mock_duration() -> timedelta:
    """A duration of some hours, longer for each next rank."""
    return timedelta(hours=mock_number(facts={}, kind=MockValueKind.DURATION))


TEMPORAL_PROVIDERS: dict[Any, Callable[[], Any]] = {
    date: mock_date,
    datetime: mock_datetime,
    time: mock_time,
    timedelta: mock_duration,
    PastDate: mock_date,
    PastDatetime: mock_datetime,
    NaiveDatetime: mock_datetime,
    AwareDatetime: lambda: mock_datetime(start=_START.replace(tzinfo=UTC)),
    FutureDate: lambda: mock_date(start=_FUTURE_START.date()),
    FutureDatetime: lambda: mock_datetime(start=_FUTURE_START),
}
"""The mock of each type holding a date, a time or a duration."""
