"""The places of a dry run's mock numbers and dates: how a mock numbers its values in the order it builds them.

A mock's numbers, its dates, its datetimes, its times and its durations are each ranked in the order the mock builds them,
which is the order its structure declares them, a nested structure's own values included where it stands. A provider turns
a value's rank into the value (`contract_fact_mocks.mock_number`, `temporal_mocks`), so the values of one kind increase
along a mock and none reads another.

The ranks belong to the mock being built, through a scope (`scoped_mock_ranks`): one mock, the items of one list or the
mock inputs of one run, so none of those share a number.
"""

import random
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import NamedTuple

_FIRST_RANKS = 12
"""How many ranks a mock may start counting from: two mocks built apart, such as the outputs of two pipes, seldom start at
the same one, so a difference between their numbers is seldom zero."""


class MockValueKind(StrEnum):
    """The kinds of values a mock ranks, each kind apart."""

    NUMBER = "number"
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"
    DURATION = "duration"


class MockRank(NamedTuple):
    """The rank of a value among those of its kind: the mock's first rank, and how many values of the kind came before."""

    first: int
    nb_before: int

    @property
    def place(self) -> int:
        return self.first + self.nb_before


class MockRanks:
    """The ranks one scope has given out so far, for each kind of value."""

    def __init__(self, *, first: int) -> None:
        self._first = first
        self._nb_taken: dict[MockValueKind, int] = {}

    def take(self, *, kind: MockValueKind) -> MockRank:
        nb_before = self._nb_taken.get(kind, 0)
        self._nb_taken[kind] = nb_before + 1
        return MockRank(first=self._first, nb_before=nb_before)


_scoped_mock_ranks: ContextVar[MockRanks | None] = ContextVar("scoped_mock_ranks", default=None)


@contextmanager
def scoped_mock_ranks() -> Generator[MockRanks, None, None]:
    """Rank the values the block builds together. A scope opened inside another joins it."""
    open_ranks = _scoped_mock_ranks.get()
    if open_ranks is not None:
        yield open_ranks
        return
    ranks = MockRanks(first=draw_below(stop=_FIRST_RANKS))
    token = _scoped_mock_ranks.set(ranks)
    try:
        yield ranks
    finally:
        _scoped_mock_ranks.reset(token)


def take_mock_rank(*, kind: MockValueKind) -> MockRank:
    """The next rank of a kind in the open scope. Outside every scope, a value is ranked alone."""
    with scoped_mock_ranks() as ranks:
        return ranks.take(kind=kind)


def draw_below(*, stop: int) -> int:
    """A number from 0 to `stop`, `stop` excluded."""
    return random.randrange(stop)
