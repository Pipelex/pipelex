"""Mock dates, datetimes, times and durations, for the dry run.

Each is computed from its rank in the mock (`mock_draws`), counted from a fixed day and never from today, so a loop over
the days between two dates iterates when a structure declares the first before the last, and a mock is the same whatever
the day it is built.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pydantic import AwareDatetime, FutureDate, FutureDatetime, NaiveDatetime, PastDate, PastDatetime

from pipelex.cogt.content_generation.contract_fact_mocks import mock_number
from pipelex.cogt.content_generation.mock_draws import MOCK_RANDOM, MockValueKind, take_mock_rank

_START = datetime(2025, 1, 6, 9, 0)
"""The fixed moment mock dates and datetimes are counted from."""

_START_DAY = _START.date()

_FUTURE_START = datetime(2100, 1, 4, 9, 0)
"""The fixed moment mocks of pydantic's future dates are counted from."""

_ONE_DAY = timedelta(days=1)
_HOURS_PER_DAY = 24
_QUARTERS_PER_HOUR = 4
_MINUTES_PER_QUARTER = 15


def mock_days(*, bounds: Mapping[str, Any] | None = None, kind: MockValueKind, takes_fractions: bool) -> timedelta:
    """How long after its fixed start a mock date or datetime comes: a number of days, later for each next rank.

    `bounds` are the site's, as lengths of time from the same start, under the keys of the contract facts stating bounds. With
    `takes_fractions`, bounds less than two days apart give a part of a day.
    """
    facts = {key: bound / _ONE_DAY for key, bound in (bounds or {}).items()}
    return timedelta(days=mock_number(facts=facts, kind=kind, takes_fractions=takes_fractions))


def mock_date(*, start: date = _START_DAY, bounds: Mapping[str, date] | None = None) -> date:
    """A date some days after `start`, inside the site's bounds."""
    return start + mock_days(bounds={key: bound - start for key, bound in (bounds or {}).items()}, kind=MockValueKind.DATE, takes_fractions=False)


def mock_datetime(*, start: datetime = _START, bounds: Mapping[str, datetime] | None = None) -> datetime:
    """A datetime some days after `start`, inside the site's bounds and with their UTC offset."""
    if bounds:
        start = start.replace(tzinfo=next(iter(bounds.values())).tzinfo)
    return start + mock_days(bounds={key: bound - start for key, bound in (bounds or {}).items()}, kind=MockValueKind.DATETIME, takes_fractions=True)


def mock_time() -> time:
    """A time of day, in a later hour for each next rank, starting over past midnight."""
    rank = take_mock_rank(kind=MockValueKind.TIME)
    return time(hour=rank.place % _HOURS_PER_DAY, minute=MOCK_RANDOM.randrange(_QUARTERS_PER_HOUR) * _MINUTES_PER_QUARTER)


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
