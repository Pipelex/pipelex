"""Where a dry run's mocks draw their values from, so the same method always gets the same mocks and the same verdict.

**Each mock draws from a random generator of its own, seeded from where the mock stands**: its pipe, its slot and its
concept or class (`scoped_mock_draws`). One generator for a whole validation would not do: branches run concurrently,
mocks are built on several threads and, in a distributed run, in several processes, so the order in which mocks draw
varies, and with it what each would get. The seed is a constant of the code, never of the release, so a new release does not
draw again.

**No provider of mock values calls the `random` module.** A provider draws from `MOCK_RANDOM`, or `MOCK_FAKER` for Faker's
values, which read the generator of the mock being built. Every factory of a model is shared between the threads building
its mocks, so the two are set on every factory once, and it is the context, not the factory, that says which mock is drawing.

**A mock's numbers, its dates, its datetimes, its times and its durations are each ranked in the order the mock builds
them**, which is the order its structure declares them, a nested structure's own values included where it stands. A provider
turns a value's rank into the value (`contract_fact_mocks.mock_number`, `temporal_mocks`), so the values of one kind increase
along a mock and none reads another. The ranks go with the scope too (`scoped_mock_ranks`), and a scope opened inside
another shares its ranks: the mock inputs of one run draw each from its own seed but are ranked together, so no two share a
number. A mock takes the numbered texts of a site that states a `pattern` the same way, one after the other.
"""

import random
from collections.abc import Generator, Hashable
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Any, Final, NamedTuple

from faker import Faker
from typing_extensions import override

_SEED: Final[str] = "pipelex-dry-run-mock"
"""What every seed starts with. Changing it draws every mock of every method again."""

_FIRST_RANKS = 12
"""How many ranks a mock may start counting from: two mocks built apart, such as the outputs of two pipes, seldom start at
the same one, so a difference between their numbers is seldom zero."""

_FIRST_TEXTS = 100
"""How many of a site's numbered texts a mock may start from, so two mocks built apart seldom hold the same text."""

_scoped_random: ContextVar[random.Random | None] = ContextVar("scoped_mock_random", default=None)
_unscoped_random: ContextVar[random.Random | None] = ContextVar("unscoped_mock_random", default=None)


def seeded_random(*, place: tuple[Any, ...]) -> random.Random:
    """A generator seeded from the text of a place, which gives the same draws in every process.

    Python seeds a generator from a text's own characters, while `hash()` changes with each process.
    """
    return random.Random(repr((_SEED, *place)))


def _current_random() -> random.Random:
    """The generator of the mock being built.

    A factory opens a scope for any build that has none, so only a provider called by itself draws outside every scope. It
    then draws from a generator kept for the rest of its context, seeded as well.
    """
    scoped = _scoped_random.get()
    if scoped is not None:
        return scoped
    unscoped = _unscoped_random.get()
    if unscoped is None:
        unscoped = seeded_random(place=())
        _unscoped_random.set(unscoped)
    return unscoped


class _MockRandom(random.Random):
    """A generator whose every draw comes from the generator of the mock being built. All of `random.Random`'s methods draw
    through these two.
    """

    @override
    def random(self) -> float:
        return _current_random().random()

    @override
    def getrandbits(self, k: int, /) -> int:
        return _current_random().getrandbits(k)


def _make_mock_faker() -> Faker:
    faker = Faker()
    # Faker's own setter puts the generator on this instance alone, every other instance keeping its shared one.
    faker.random = MOCK_RANDOM  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
    return faker


MOCK_RANDOM: Final[random.Random] = _MockRandom()
"""The generator every provider of mock values draws from."""

MOCK_FAKER: Final[Faker] = _make_mock_faker()
"""The Faker whose values come from `MOCK_RANDOM`."""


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

    def __init__(self, *, first: int, first_text: int) -> None:
        self._first = first
        self._first_text = first_text
        self._nb_taken: dict[MockValueKind, int] = {}
        self._nb_texts_taken: dict[Hashable, int] = {}

    def take(self, *, kind: MockValueKind) -> MockRank:
        nb_before = self._nb_taken.get(kind, 0)
        self._nb_taken[kind] = nb_before + 1
        return MockRank(first=self._first, nb_before=nb_before)

    def take_text_number(self, *, site: Hashable) -> int:
        """The number of the next text of a site, the one after the site's text the mock took last."""
        nb_before = self._nb_texts_taken.get(site, 0)
        self._nb_texts_taken[site] = nb_before + 1
        return self._first_text + nb_before


_scoped_mock_ranks: ContextVar[MockRanks | None] = ContextVar("scoped_mock_ranks", default=None)


@contextmanager
def scoped_mock_ranks() -> Generator[MockRanks, None, None]:
    """Rank the values the block builds together. A scope opened inside another joins it."""
    open_ranks = _scoped_mock_ranks.get()
    if open_ranks is not None:
        yield open_ranks
        return
    ranks = MockRanks(first=MOCK_RANDOM.randrange(_FIRST_RANKS), first_text=MOCK_RANDOM.randrange(_FIRST_TEXTS))
    token = _scoped_mock_ranks.set(ranks)
    try:
        yield ranks
    finally:
        _scoped_mock_ranks.reset(token)


def take_mock_rank(*, kind: MockValueKind) -> MockRank:
    """The next rank of a kind in the open scope. Outside every scope, a value is ranked alone."""
    with scoped_mock_ranks() as ranks:
        return ranks.take(kind=kind)


def take_mock_text_number(*, site: Hashable) -> int:
    """The number of the next text of a site in the open scope: consecutive mocks of the site take consecutive texts."""
    with scoped_mock_ranks() as ranks:
        return ranks.take_text_number(site=site)


@contextmanager
def scoped_mock_draws(*, slot: str, type_name: str, pipe_code: str | None = None) -> Generator[None, None, None]:
    """Seed what the block draws from where its mock stands, and rank its values (`scoped_mock_ranks`).

    Opened by whatever builds a mock, or a list of them, which draw one after the other from the same generator. A scope
    opened inside another draws from its own seed, whatever the other drew before it.

    Args:
        slot: The slot the mock fills, such as an input's name, or what it stands for when it fills none.
        type_name: The mock's concept or class.
        pipe_code: The code of the pipe the mock is an output of, `None` for a run's input.
    """
    token = _scoped_random.set(seeded_random(place=(pipe_code, slot, type_name)))
    try:
        with scoped_mock_ranks():
            yield
    finally:
        _scoped_random.reset(token)


@contextmanager
def ensured_mock_draws(*, type_name: str) -> Generator[None, None, None]:
    """Draw from the open scope, or from one seeded from the class alone when the caller named no place for the mock."""
    if _scoped_random.get() is not None:
        yield
        return
    with scoped_mock_draws(slot="a mock outside every slot", type_name=type_name):
        yield
