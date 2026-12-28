"""Where a dry run's mocks draw their values from, so the same method always gets the same mocks and the same verdict.

**Each mock draws from a random generator of its own, seeded from where the mock stands**: its pipe, the segments its
controllers gave the pipes above it and itself (`JobMetadata.dry_run_place`), its slot and its concept or class
(`scoped_mock_draws`). One generator for a whole validation would not do: branches run concurrently, mocks are built on
several threads and, in a distributed run, in several processes, so the order in which mocks draw varies, and with it what
each would get. The seed is a constant of the code, never of the release, so a new release does not draw again.

**No provider of mock values calls the `random` module.** A provider draws from `MOCK_RANDOM`, or `MOCK_FAKER` for Faker's
values, which read the generator of the mock being built. Every factory of a model is shared between the threads building
its mocks, so the two are set on every factory once, and it is the context, not the factory, that says which mock is drawing.

**A mock's numbers, its dates, its datetimes, its times and its durations are each ranked in the order the mock builds
them** (`MockRanks`), which is the order its structure declares them, a nested structure's own values included where it
stands. A provider turns a value's rank into the value (`contract_fact_mocks.mock_number`, `temporal_mocks`), so the values
of one kind increase along a mock and none reads another. A scope opened inside another shares its ranks: the mock inputs
of one run draw each from its own seed but are ranked together, so no two share a number. The texts of a site that states a
`pattern` are numbered the same way.

**The first rank comes from the place too.** Two mocks holding the same number would make a template dividing by their
difference fail on every dry run, and a seed of its own for each mock leaves that to luck. So the steps of a sequence, the
branches of a parallel and the items of a batch start from one same number, each adding its own place among them, and
their mocks start at consecutive ranks (`_PlaceNumbers`). The mock inputs of a run take numbers no output takes.

**A class whose validator refuses its mock is given a few others** (`first_accepted_mock`), the first with its values decreasing, the last
with larger numbers.
"""

import random
from collections.abc import Callable, Generator, Hashable
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from functools import lru_cache
from typing import Any, Final, NamedTuple, TypeVar, cast

from faker import Faker
from typing_extensions import override

from pipelex.system.invocation_path import numbered_segment

_T = TypeVar("_T")
_MockT = TypeVar("_MockT")

_SEED: Final[str] = "pipelex-dry-run-mock"
"""What every seed starts with. Changing it draws every mock of every method again."""

_OUTPUT_OFFSETS: Final[range] = range(5)
"""Which of the numbers between two spaced ranks a pipe's output takes. Siblings fewer than five apart that hold numbers of one
rank take each another of them, as five is prime and they are weighted by less. Those further apart may take the same one, and
so may mocks under different controllers."""

_INPUT_OFFSETS: Final[range] = range(_OUTPUT_OFFSETS.stop, _OUTPUT_OFFSETS.stop + 2)
"""Which of them a run's mock input takes: never one a pipe's output does, so a template may divide by their difference."""

RANK_SPACING: Final[int] = _INPUT_OFFSETS.stop
"""How far apart the numbers of consecutive ranks are where they are spaced (`MockRank.spaced`)."""

_FIRST_SPACED_RANKS = 6
"""How many ranks the numbers of a mock may start from where they are spaced, before what its place adds."""

_FIRST_DENSE_RANKS = 30
"""How many ranks the numbers of a mock may start from where they follow one another, before what its place adds."""

_FIRST_TEXTS = 4
"""How many of a site's texts a mock may start from, before what its place adds. A text is drawn after all those before it, so
the few that a mock passes over are drawn for nothing."""

_SHUFFLED_TRIES = 8
"""How many of the mocks built after a refused one take their ranks in an order drawn at random."""

_RETRY_SCALES: Final[tuple[int, ...]] = tuple(1 + RANK_SPACING * times for times in (1, 15, 150, 1_500))
"""What the numbers of the last mocks built after a refused one are multiplied by: about ten to ten thousand. One more than a
multiple of the spacing keeps an output's number apart from every input's."""

_RETRY_RANKS = 20
"""How many ranks a mock built again takes in another order: more values than an ordinary mock holds of one kind."""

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


# Which offset a rank takes: fixed draws, so numbers spaced by ranks are not evenly apart.
_SPACED_OFFSETS: Final[tuple[int, ...]] = tuple(seeded_random(place=("spaced offsets",)).choices(_OUTPUT_OFFSETS, k=997))


class _PlaceNumbers(NamedTuple):
    """What a place gives its mocks' ranks to start from.

    Attributes:
        shared: A number drawn from what the place has in common with its siblings.
        number: The numbers of the place's segments, added up: siblings hold consecutive ones.
        tilt: The same numbers, each weighted by its depth. It tells apart two places whose numbers add up to the same, such
            as the second item of the first step and the first item of the second.
        offsets: The numbers between two spaced ranks the place takes.
    """

    shared: int
    number: int
    tilt: int
    offsets: range = _OUTPUT_OFFSETS

    @classmethod
    def of(cls, *, segments: tuple[str, ...], mock_names: tuple[str | None, ...], offsets: range) -> "_PlaceNumbers":
        """The numbers of the place at `segments`. A mock under no controller has no sibling, and `mock_names` place it.

        The pipe of a condition's outcome stands where the condition does, whose siblings are its own.
        """
        numbered = [numbers for segment in segments if (numbers := numbered_segment(segment=segment)) is not None]
        shared_place: tuple[str | None, ...] = tuple(kind for kind, _ in numbered) if numbered else (*segments, *mock_names)
        return cls(
            shared=_shared_number(place=shared_place),
            number=sum(number for _, number in numbered),
            tilt=sum((1 + depth % (len(_OUTPUT_OFFSETS) - 1)) * number for depth, (_, number) in enumerate(numbered)),
            offsets=offsets,
        )


@lru_cache(maxsize=1024)
def _shared_number(*, place: tuple[str | None, ...]) -> int:
    return seeded_random(place=("first rank", *place)).getrandbits(32)


class MockRank(NamedTuple):
    """The rank of a value among those of its kind, counted from the place's numbers (`_PlaceNumbers`).

    Attributes:
        place: The numbers of the place, whose `number` the values before this one are added to.
        nb_sought: How many distinct values the collection being filled asks for, 0 outside one (`seeking_distinct_values`).
        nb_repeats: How many values that collection drew it already held.
        scale: What a spaced number is multiplied by, where its site's bounds allow the product.
    """

    place: _PlaceNumbers
    nb_sought: int
    nb_repeats: int
    scale: int

    @property
    def nb_offsets(self) -> int:
        """How many values one turn holds before the turns start over (`spaced`)."""
        return len(self.place.offsets)

    def among(self, *, count: int) -> int:
        """This rank's place among `count` choices: another for each next rank, until they start over."""
        return (self.place.shared % min(count, _FIRST_DENSE_RANKS) + self.place.number) % count

    def spaced(self, *, nb_turns: int) -> tuple[int, int, int]:
        """This rank's turn among `nb_turns`, its offset below `RANK_SPACING` in that turn, and how many earlier ranks had both.

        No two ranks of a place share a turn and an offset until the turns started over `nb_offsets` times, nor do two
        siblings' in the same turn unless their places are as many apart, nor an input's and an output's ever.
        """
        nb_laps, turn = divmod(self.place.shared % _FIRST_SPACED_RANKS + self.place.number, nb_turns)
        offset = _SPACED_OFFSETS[(self.place.shared + turn) % len(_SPACED_OFFSETS)]
        return turn, self.place.offsets[(offset + self.place.tilt + nb_laps) % self.nb_offsets], nb_laps // self.nb_offsets


class _Retry(NamedTuple):
    """How a mock its class refused is built again.

    Attributes:
        try_number: Which mock of the class this is, the refused one being 0.
        nb_taken_before: What the scope had given out before the refused one (`MockRanks.nb_taken`).
        order: The order the ranks of each kind are given out in.
        scale: What the mock's numbers are multiplied by (`MockRank.scale`).
    """

    try_number: int
    nb_taken_before: dict[Hashable, int]
    order: list[int]
    scale: int


class MockRanks:
    """The ranks one scope has given out so far, for each kind of value and each site of numbered texts."""

    def __init__(self, *, place: _PlaceNumbers) -> None:
        self._place = place
        self._nb_taken: dict[Hashable, int] = {}
        self._site_texts: dict[Hashable, Any] = {}
        self._nb_sought = 0
        self._nb_repeats = 0
        self._retry: _Retry | None = None

    def _count(self, *, key: Hashable) -> int:
        nb_before = self._nb_taken.get(key, 0)
        self._nb_taken[key] = nb_before + 1
        return nb_before

    def take(self, *, kind: MockValueKind) -> MockRank:
        nb_before = self._count(key=kind)
        scale = 1
        if self._retry is not None:
            if kind is MockValueKind.NUMBER:
                scale = self._retry.scale
            order = self._retry.order
            nb_before_mock = self._retry.nb_taken_before.get(kind, 0)
            turn, index_order = divmod(nb_before - nb_before_mock, len(order))
            nb_before = nb_before_mock + turn * len(order) + order[index_order]
        place = self._place._replace(number=self._place.number + nb_before)
        return MockRank(place=place, nb_sought=self._nb_sought, nb_repeats=self._nb_repeats, scale=scale)

    def take_text_number(self, *, site: Hashable) -> int:
        """The number of the next text of a site, the one after the site's text the mock took last."""
        try_number = self._retry.try_number if self._retry is not None else 0
        return self._place.shared % _FIRST_TEXTS + self._place.number + self._count(key=site) + try_number

    def site_texts(self, *, site: Hashable, make: Callable[[], _T]) -> _T:
        """What the scope keeps the texts of `site` in, made by `make` when the first mock of the site asks for it."""
        if site not in self._site_texts:
            self._site_texts[site] = make()
        return cast("_T", self._site_texts[site])

    @contextmanager
    def seeking(self, *, count: int) -> Generator[None, None, None]:
        kept = (self._nb_sought, self._nb_repeats)
        self._nb_sought, self._nb_repeats = count, 0
        try:
            yield
        finally:
            self._nb_sought, self._nb_repeats = kept

    def note_repeat(self) -> None:
        self._nb_repeats += 1

    def nb_taken(self) -> dict[Hashable, int]:
        """How many ranks of each kind, and texts of each site, the scope has given out."""
        return dict(self._nb_taken)

    @contextmanager
    def building_again(self, *, retry: _Retry) -> Generator[None, None, None]:
        """Give out again the ranks a refused mock took, in the order of `retry`."""
        self._nb_taken = dict(retry.nb_taken_before)
        self._retry = retry
        try:
            yield
        finally:
            self._retry = None


_scoped_mock_ranks: ContextVar[MockRanks | None] = ContextVar("scoped_mock_ranks", default=None)


def _open_ranks() -> MockRanks:
    """The ranks of the open scope. Outside every scope, a value is ranked alone."""
    ranks = _scoped_mock_ranks.get()
    return ranks if ranks is not None else MockRanks(place=_PlaceNumbers(shared=MOCK_RANDOM.getrandbits(32), number=0, tilt=0))


def take_mock_rank(*, kind: MockValueKind) -> MockRank:
    """The next rank of a kind in the open scope."""
    return _open_ranks().take(kind=kind)


def take_mock_text_number(*, site: Hashable) -> int:
    """The number of the next text of a site in the open scope: consecutive mocks of the site take consecutive texts."""
    return _open_ranks().take_text_number(site=site)


def scoped_site_texts(*, site: Hashable, make: Callable[[], _T]) -> _T:
    """What the open scope keeps the texts of a site in, for the mocks built where no dry run's tally keeps them."""
    return _open_ranks().site_texts(site=site, make=make)


@contextmanager
def scoped_mock_draws(
    *, slot: str, type_name: str, pipe_code: str | None = None, dry_run_place: tuple[str, ...] = (), is_run_input: bool = False
) -> Generator[None, None, None]:
    """Seed what the block draws from where its mock stands, and rank its values (`MockRanks`).

    Opened by whatever builds a mock, or a list of them, which draw one after the other from the same generator. A scope
    opened inside another draws from its own seed, whatever the other drew before it, and joins its ranks.

    Args:
        slot: The slot the mock fills, such as an input's name, or what it stands for when it fills none.
        type_name: The mock's concept or class.
        pipe_code: The code of the pipe the mock is an output of, `None` for a run's input.
        dry_run_place: Where that pipe runs, from its job's metadata (`JobMetadata.dry_run_place`), so each of its runs
            in one dry run has mocks of its own.
        is_run_input: Whether the mocks are the inputs of a run, whose numbers and dates are never those of an output where
            their site states no bounds.
    """
    mock_names = (pipe_code, slot, type_name)
    random_token = _scoped_random.set(seeded_random(place=(*mock_names, *dry_run_place)))
    offsets = _INPUT_OFFSETS if is_run_input else _OUTPUT_OFFSETS
    ranks = _scoped_mock_ranks.get() or MockRanks(place=_PlaceNumbers.of(segments=dry_run_place, mock_names=mock_names, offsets=offsets))
    ranks_token = _scoped_mock_ranks.set(ranks)
    try:
        yield
    finally:
        _scoped_mock_ranks.reset(ranks_token)
        _scoped_random.reset(random_token)


@contextmanager
def ensured_mock_draws(*, type_name: str) -> Generator[None, None, None]:
    """Draw from the open scope, or from one seeded from the class alone when the caller named no place for the mock."""
    if _scoped_random.get() is not None:
        yield
        return
    with scoped_mock_draws(slot="a mock outside every slot", type_name=type_name):
        yield


@contextmanager
def seeking_distinct_values(*, count: int) -> Generator[Callable[[], None], None, None]:
    """Rank the values the block draws for a collection of `count` distinct ones, whose providers then reach every value
    their site allows (`MockRank.nb_sought`). Yields what to call when a drawn value repeats one the collection holds.
    """
    ranks = _open_ranks()
    with ranks.seeking(count=count):
        yield ranks.note_repeat


def _retry_orders(*, seed: int) -> Generator[tuple[list[int], int], None, None]:
    """The order of the ranks and the scale of the numbers of each mock built after a refused one."""
    increasing = list(range(_RETRY_RANKS))
    decreasing = increasing[::-1]
    yield decreasing, 1
    for index_try in range(_SHUFFLED_TRIES):
        yield seeded_random(place=(seed, "order", index_try)).sample(increasing, k=_RETRY_RANKS), 1
    for scale in _RETRY_SCALES:
        yield increasing, scale
        yield decreasing, scale


def first_accepted_mock(*, build: Callable[[], _MockT], refusal: type[Exception]) -> _MockT:
    """The mock `build` gives, or the first of a few others when its class raises `refusal` on it.

    A validator may want the opposite of what a mock gives, such as a `discount` at most the `price` declared before it, or a
    larger number, such as a salary of at least a thousand. The second mock has the values of each kind decreasing, those
    after it in orders drawn at random, and the last ones have larger and larger numbers, increasing then decreasing. Each
    draws from a seed following from the first one's draws, so the outcome is the same on every dry run. Called in a scope.

    Raises:
        The first mock's refusal, when the class refuses them all.
    """
    ranks = _open_ranks()
    nb_taken_before = ranks.nb_taken()
    try:
        return build()
    except refusal as exc:
        first_refusal = exc
    seed = MOCK_RANDOM.getrandbits(64)
    for try_number, (order, scale) in enumerate(_retry_orders(seed=seed), start=1):
        random_token = _scoped_random.set(seeded_random(place=(seed, try_number)))
        try:
            with ranks.building_again(retry=_Retry(try_number=try_number, nb_taken_before=nb_taken_before, order=order, scale=scale)):
                return build()
        except refusal:
            continue
        finally:
            _scoped_random.reset(random_token)
    raise first_refusal
