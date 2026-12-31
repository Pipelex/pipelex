"""Mock values that honour a site's contract facts, for the dry run.

Polyfactory honours the bounds pydantic states natively on a field typed by a field type, but not the sites whose facts
pydantic does not state or polyfactory would build without bound: a field typed by a concept (`Number`, `Text`), whose facts
a validator enforces on the value the concept carries, and a text field with any text constraint, whose `pattern` and
`format` a validator asserts and whose lengths polyfactory would fill to their full size. For those the mock factory asks
this module for a value. Each value is checked against every fact with the same judgment the runtime enforces
(`constraint_break_message`), so a mock is never a value the site refuses; when no candidate satisfies the facts, the most
natural candidate is returned and validation refuses it, as for any site no value can satisfy.

A mock is a value the dry run builds and the standard sets no size for, so its size is bounded here, never at the language:
a mock text holds at most `MAX_MOCK_TEXT_LENGTH` characters, which leaves a site whose `min_length` passes it, with nothing
a realistic method writes, without an honouring mock rather than holding a gigabyte for a validation, and every mock text
adds its length to the dry run's budget of mock text (`spend_dry_run_mock_text_characters`). A pattern's draws are bounded
before they are drawn: the generator repeats an open repeat (`+`, `*`, `{n,}`) at most a few times, but those bounds
multiply when repeats nest, so each site's draws are planned from the longest text the pattern can draw and the steps the
generator takes to draw it, the generator's repeat limit lowered until that text fits the site's `max_length` and
`MAX_PATTERN_DRAW_LENGTH` and those steps `_PATTERN_DRAW_STEPS`, and fewer draws made of a pattern whose texts are long or
take many steps (`_pattern_draw_plan`). A second set of draws, at the highest repeat limit whose draws fit
`MAX_PATTERN_DRAW_LENGTH`, keeps within reach the texts a site's `min_length` asks for, and a third repeats open repeats
about as many times as that length takes (`_pattern_draw_plans`). A
character class is drawn from by its character's place among its members, never by listing every character of its
ranges, so a wide class costs a draw no more than a narrow one (`_ClassDrawingRegexFactory`). The candidates stop at
the first one whose search against the pattern passes its time limit.

A site's texts are numbered, in the order of draws seeded from its text facts, and no two are the same (`_SiteTexts`). A
mock takes the number its own rank gives it (`take_mock_text_number`), so the items of a list hold different texts, and a
text depends on the site and the number alone, never on which mock asked first.

The draws of all of a dry run's texts are bounded too, since a list holds a thousand texts of one site: a site's draws are
planned once, a site stops drawing once its draws took `_SITE_DRAW_STEPS`, its mocks then sharing the texts it has, each
text is drawn once per dry run, and the steps every draw takes count against the dry run's budget
(`spend_dry_run_mock_draw_steps`). The runtime searches a pattern with the `regex`
engine, which reads constructs polyfactory's generator cannot draw from, such as atomic groups `(?>…)`,
possessive repeats `a++` and conditionals `(?(1)…|…)`: the first two are drawn from in their plain form, `(?:…)` and
`a+`, whose matches are checked like any draw, and a pattern the generator still cannot read gives no draw, so the mock
falls back to the site's examples and plain candidates, never crashing the dry run.

A number mock is small, whole and positive unless the site's bounds or examples say otherwise, since a template may loop
up to it, index with it or divide by it (`mock_number`). It keeps an integer exact: an example is returned as it is written, and the bounds are
compared as integers, so a bound past a float's precision, such as `9007199254740993`, is honoured.
"""

import importlib
import math
import re
import sys
import threading
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from functools import lru_cache
from string import printable
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from polyfactory.value_generators.regex import RegexFactory
from typing_extensions import override

from pipelex.cogt.content_generation.mock_draws import (
    MOCK_RANDOM,
    RANK_SPACING,
    MockRank,
    MockValueKind,
    scoped_site_texts,
    seeded_random,
    take_mock_rank,
    take_mock_text_number,
)
from pipelex.core.pipes.declared_item_count import spend_dry_run_mock_draw_steps, spend_dry_run_mock_text_characters
from pipelex.core.pipes.declared_item_count_scope import get_scoped_dry_run_mock_tally
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.language.contract_facts import (
    TEXT_CONSTRAINT_KEYS,
    ContractFactKey,
    ValueFormat,
    constraint_break_message,
    format_sample,
    format_short_sample,
    is_plain_number,
    pattern_search_overruns,
)

if TYPE_CHECKING:
    from random import Random

_LOWER_BOUND_KEYS = (ContractFactKey.MINIMUM, ContractFactKey.EXCLUSIVE_MINIMUM)
_UPPER_BOUND_KEYS = (ContractFactKey.MAXIMUM, ContractFactKey.EXCLUSIVE_MAXIMUM)

# The facts a site's texts are drawn from, whatever else the site states.
_SITE_FACT_KEYS = (ContractFactKey.PATTERN, ContractFactKey.MIN_LENGTH, ContractFactKey.MAX_LENGTH, ContractFactKey.FORMAT)

_WINDOW_RANKS = 100
"""How many numbers of a mock follow one another before they start over from the window's start."""

MOCK_NUMBER_WINDOW = range(2, 2 + _WINDOW_RANKS * RANK_SPACING)
"""Where a mock number lies when its site's bounds allow it. It starts at 2, so a loop up to the number iterates more than
once. The first numbers of a mock are its lowest ones, so a few nested loops stay far below a template's render budget."""

_LEAST_SPACED_RANKS = 13
"""How many spaced ranks a site's bounds must leave for its numbers to be spaced. Where they leave fewer, its numbers follow
one another."""

_ENOUGH_CHOICES = 5
"""How many whole numbers a mock chooses among, where its site's bounds hold as many: with five, siblings fewer than five
apart hold different ones."""

_FRACTIONS = 9
"""How many numbers are told apart in a range that holds no whole one but zero."""

_NEGATIVE_NUMBERS = 24
"""How many numbers are told apart in a range that holds negative ones alone, the greatest it holds."""

_PATTERN_DRAWS = 100
"""How many draws in a row a site makes without a new text that honours it, before it is held to have no other. A miss is
the same on every dry run, so a site that one draw in ten honours must not be given up on."""

_GENERATOR_REPEAT_LIMIT = 10
"""The most times polyfactory's generator repeats an open repeat (`+`, `*`, `{n,}`) beyond its lower count, its default."""

MAX_MOCK_TEXT_LENGTH = 100_000
"""The most characters a mock text holds, whatever the site's `min_length`."""

MAX_PATTERN_DRAW_LENGTH = MAX_MOCK_TEXT_LENGTH
"""The longest text a pattern's draw may be, whatever the site's `max_length`: the longest mock text."""

_PATTERN_DRAW_STEPS = 200_000
"""The most steps polyfactory's generator may take for one draw, each construct it visits a step, whether it draws a
character or none, as an anchor or an empty group does."""

_PATTERN_DRAWS_STEPS = 1_000_000
"""The most steps a site's draws may take together to find one text, so a pattern that takes many steps is drawn from fewer times."""

_SITE_DRAW_STEPS = 50_000
"""The steps a site's draws take before it draws no other text, its later mocks sharing those it has: a thousand or so texts
of an ordinary pattern, such as a reference code's, and a single one of a pattern whose draw takes as many."""

_PATTERN_DRAW_CHARACTERS = 200_000
"""The most characters a site's draws in a row without a new text may hold together, so a pattern whose texts are long is drawn from fewer times."""

_DRAW_PLANS_KEPT = 1024
"""How many sites' draw plans are kept, each planned from the site's pattern and its shortest and longest text alone."""

_SATURATED_LENGTH = 1 << 62
"""Where the estimate of a draw's length stops counting: past any bound it is compared with."""

# The parser polyfactory's generator reads a pattern with, read here to plan its draws.
_PATTERN_PARSER: Any = importlib.import_module("re._parser")

_PLAIN_MOCK_LENGTH = 5
"""The length of the plain mock of a site stating no `min_length`, within its `max_length`."""

# A pattern read as tokens: an escape, a character class, an atomic group's opening, a possessive repeat, or any other
# character. Only the two `regex` constructs the generator does not read are rewritten, so the rest is kept as written.
_GENERATOR_TOKENS = re.compile(r"\\.|\[\^?\]?(?:\\.|[^\]\\])*\]|\(\?>|\{\d*,?\d*\}\+|[*+?]\+|.", re.DOTALL)
_ATOMIC_GROUP_OPENING = "(?>"


class _DrawPlan(NamedTuple):
    """How to draw from a pattern.

    Attributes:
        repeat_limit: The most times the generator repeats an open repeat beyond its lower count.
        nb_draws: How many draws to make in a row without a new text that honours the site.
        draw_steps: The most steps one draw takes, reading the pattern included.
        is_near_limit: Whether an open repeat is repeated about `repeat_limit` times, rather than up to it.
    """

    repeat_limit: int
    nb_draws: int
    draw_steps: int
    is_near_limit: bool = False


class _CharacterClass(NamedTuple):
    """A character class as `_ClassDrawingRegexFactory` draws from it, read once per class.

    Attributes:
        members: The class's members in their written order, a range as a range of code points and the characters of
            consecutive other items as one list.
        nb_characters: How many characters the members hold together.
        negated_choices: For a negated class, the printable characters none of its members is, else `None`.
    """

    members: tuple[Sequence[Any], ...]
    nb_characters: int
    negated_choices: list[str] | None


class _ClassDrawingRegexFactory(RegexFactory):
    r"""Polyfactory's pattern generator, drawing a character class's character by its place among the class's members
    rather than from a list of them all.

    The generator lists every character of each range of a class on every visit, so a class costs as many steps as the
    characters its ranges span each time it is drawn from. Here a range stays a range of code points, and each class is
    read once per draw and kept for the draw, so a visit costs one step for each range it is written with, and its character is
    drawn with the same random call, over the same characters, as the generator's own draw. The characters are in the same
    order too, except those of a negated class or of `\W`, which the generator reads from a set in an order that changes with
    each process, and which are put in a fixed one here.
    """

    def __init__(self, *, generator_random: "Random", limit: int, is_near_limit: bool = False) -> None:
        super().__init__(random=generator_random, limit=limit)
        self._is_near_limit = is_near_limit
        # Keyed by the identity of the parsed class, which the entry holds so the identity is never reused; each draw
        # parses the pattern anew, so the classes are dropped when it ends.
        self._read_classes: dict[int, tuple[Any, _CharacterClass]] = {}

    @override
    def __call__(self, string_or_regex: str | re.Pattern[str]) -> str:
        try:
            return super().__call__(string_or_regex)  # pyright: ignore[reportUnknownMemberType]
        finally:
            self._read_classes.clear()

    @override
    def _handle_repeat(self, start_range: int, end_range: Any, value: Any) -> str:
        # An empty group draws nothing however many times it is repeated, so its turns are not taken.
        if not len(value):
            return ""
        if self._is_near_limit:
            # One more or one less, so the lengths of several repeats add up to any length around the one asked for.
            nb_repeats = max(start_range, min(end_range, self._limit + self._random.randint(-1, 1)))
            return super()._handle_repeat(nb_repeats, nb_repeats, value)
        return super()._handle_repeat(start_range, end_range, value)

    @override
    def _handle_in(self, value: tuple[Any, ...]) -> Any:
        kept = self._read_classes.get(id(value))
        if kept is None:
            kept = (value, self._read_class(value=value))
            self._read_classes[id(value)] = kept
        character_class = kept[1]
        if character_class.negated_choices is not None:
            # As the generator does: a printable character none of the class's members is.
            return self._random.choice(character_class.negated_choices)
        if not character_class.nb_characters:
            # As the generator's own draw from a class with no member: `_pattern_draw` reads it as no draw.
            msg = "Cannot choose from an empty sequence"
            raise IndexError(msg)
        place = self._random.randrange(character_class.nb_characters)
        for member in character_class.members:
            if place < len(member):
                drawn = member[place]
                return chr(drawn) if isinstance(member, range) else drawn
            place -= len(member)
        msg = "A drawn place lies past the class's members"
        raise IndexError(msg)

    def _read_class(self, *, value: tuple[Any, ...]) -> _CharacterClass:
        members: list[Sequence[Any]] = []
        characters: list[str] = []
        is_negated = False
        for index_item, item in enumerate(value):
            opcode, argument = item
            opcode_name = str(opcode).lower()
            if opcode_name == "range":
                if characters:
                    members.append(characters)
                    characters = []
                members.append(range(argument[0], argument[1] + 1))
            elif index_item == 0 and opcode_name == "negate":
                is_negated = True
            elif opcode_name == "category" and str(argument).lower() == "category_not_word":
                # Polyfactory lists these in a set's order, which changes with the process.
                characters.extend(sorted(self._handle_state(item)))  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
            else:
                characters.extend(self._handle_state(item))  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
        if characters:
            members.append(characters)
        negated_choices: list[str] | None = None
        if is_negated:
            excluded = {character for member in members if not isinstance(member, range) for character in member}
            excluded.update(character for character in printable for member in members if isinstance(member, range) and ord(character) in member)
            # In the order of `printable`, never a set's, which changes with the process.
            negated_choices = [character for character in printable if character not in excluded]
        return _CharacterClass(members=tuple(members), nb_characters=sum(len(member) for member in members), negated_choices=negated_choices)


def _honours(*, value: Any, facts: Mapping[str, Any]) -> bool:
    return constraint_break_message(value=value, facts=facts) is None


def _honouring_examples(*, facts: Mapping[str, Any]) -> list[Any]:
    examples = facts.get(ContractFactKey.EXAMPLES)
    if not isinstance(examples, list):
        return []
    return [example for example in cast("list[Any]", examples) if _honours(value=example, facts=facts)]


def _whole_bounds(*, facts: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """The least and the greatest whole number the site's bounds allow, `None` where it states no bound. The least passes
    the greatest when the range holds no whole number. Each is computed as an integer, so a bound past a float's precision
    is honoured exactly.
    """
    lower_bounds: list[int] = []
    if ContractFactKey.MINIMUM in facts:
        lower_bounds.append(math.ceil(facts[ContractFactKey.MINIMUM]))
    if ContractFactKey.EXCLUSIVE_MINIMUM in facts:
        lower_bounds.append(math.floor(facts[ContractFactKey.EXCLUSIVE_MINIMUM]) + 1)
    upper_bounds: list[int] = []
    if ContractFactKey.MAXIMUM in facts:
        upper_bounds.append(math.floor(facts[ContractFactKey.MAXIMUM]))
    if ContractFactKey.EXCLUSIVE_MAXIMUM in facts:
        upper_bounds.append(math.ceil(facts[ContractFactKey.EXCLUSIVE_MAXIMUM]) - 1)
    return max(lower_bounds, default=None), min(upper_bounds, default=None)


def _whole_numbers_inside(*, facts: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """The least and the greatest whole number strictly between the site's bounds, `None` on a side it leaves open. The least
    passes the greatest when there is none.
    """
    lower_bounds = [facts[key] for key in _LOWER_BOUND_KEYS if key in facts]
    upper_bounds = [facts[key] for key in _UPPER_BOUND_KEYS if key in facts]
    least = math.floor(max(lower_bounds)) + 1 if lower_bounds else None
    greatest = math.ceil(min(upper_bounds)) - 1 if upper_bounds else None
    return least, greatest


def holds_whole_number_inside(*, facts: Mapping[str, Any]) -> bool:
    """Whether a whole number other than zero lies strictly between the site's bounds."""
    least, greatest = _whole_numbers_inside(facts=facts)
    return least is None or greatest is None or (least <= greatest and (least, greatest) != (0, 0))


def _finite_bounds(*, facts: Mapping[str, Any]) -> dict[str, Any]:
    """The site's bounds alone, an infinite one left out, since it bounds nothing."""
    bounds = {key: facts[key] for key in (*_LOWER_BOUND_KEYS, *_UPPER_BOUND_KEYS) if key in facts}
    return {key: bound for key, bound in bounds.items() if not isinstance(bound, float) or math.isfinite(bound)}


def _whole_choices(*, facts: Mapping[str, Any], nb_sought: int) -> tuple[list[Sequence[int]], list[Sequence[int]]]:
    """The whole numbers a mock takes between bounds that hold few, then those left for a collection asking for them all.

    The numbers come in groups: those strictly inside the bounds, the positive ones or else the greatest negative ones, then
    the bounds of the same sign, then the other negative ones. A mock takes the first groups alone, as soon as they hold
    `_ENOUGH_CHOICES`, so it keeps clear of the bounds wherever that leaves enough to tell siblings apart. Zero comes after
    them all: it is a mock's number only when the bounds allow nothing else.
    """
    least_inside, greatest_inside = _whole_numbers_inside(facts=facts)
    least, greatest = _whole_bounds(facts=facts)
    if greatest is None or greatest_inside is None:
        msg = "The whole numbers of a site with no upper bound are spaced, never listed"
        raise ValueError(msg)
    if greatest_inside >= 1:
        inside = range(1 if least_inside is None else max(1, least_inside), greatest_inside + 1)
    else:
        stop = min(greatest_inside, -1) + 1
        lowest = stop - max(_NEGATIVE_NUMBERS, nb_sought)
        inside = range(lowest if least_inside is None else max(lowest, least_inside), stop)
    ends = [bound for bound in dict.fromkeys((greatest, least)) if bound and bound not in inside and (not inside or (bound > 0) == (inside[0] > 0))]

    def is_left(*, number: int) -> bool:
        return (least is None or number >= least) and number <= greatest and number not in inside and number not in ends

    highest_negative = min(greatest, -1, *(number - 1 for number in (*inside[:1], *ends) if number < 0))
    lowest_negative = highest_negative - max(_ENOUGH_CHOICES, nb_sought) + 1
    negatives = range(highest_negative, (lowest_negative if least is None else max(lowest_negative, least)) - 1, -1)
    groups: list[Sequence[int]] = [inside, ends, [number for number in (1,) if is_left(number=number)], negatives]
    nb_groups = 1
    while nb_groups < len(groups) and sum(len(group) for group in groups[:nb_groups]) < _ENOUGH_CHOICES:
        nb_groups += 1
    return groups[:nb_groups], [*groups[nb_groups:], [number for number in (0,) if is_left(number=number)]]


def _nth_of(*, sequences: Sequence[Sequence[int]], index: int) -> int:
    for sequence in sequences:
        if index < len(sequence):
            return sequence[index]
        index -= len(sequence)
    msg = "A drawn place lies past the numbers to choose from"
    raise IndexError(msg)


def _fraction(*, facts: Mapping[str, Any], rank: MockRank) -> float | None:
    """A fractional number strictly between the site's bounds, never zero, `None` when no float is between them."""
    lower = float(max(facts[key] for key in _LOWER_BOUND_KEYS if key in facts))
    upper = float(min(facts[key] for key in _UPPER_BOUND_KEYS if key in facts))
    count = max(_FRACTIONS, rank.nb_sought)
    nb_steps = 1 + rank.among(count=count)
    fraction = lower + (upper - lower) * nb_steps / (count + 1)
    if fraction == 0:
        fraction = lower + (upper - lower) * (nb_steps + 0.5) / (count + 1)
    # Rounding can put a fraction of a very narrow range on one of its ends.
    return fraction if lower < fraction < upper else None


def _ranked_number(*, bounds: Mapping[str, Any], rank: MockRank, takes_fractions: bool) -> int | float:
    """The number of a rank between the site's bounds."""
    least_inside, greatest_inside = _whole_numbers_inside(facts=bounds)
    start = MOCK_NUMBER_WINDOW.start if least_inside is None else max(MOCK_NUMBER_WINDOW.start, least_inside)
    # A whole number of ranks past the window's start, so a run's input and an output differ whatever lower bound each has.
    start += (MOCK_NUMBER_WINDOW.start - start) % RANK_SPACING
    nb_turns = max(_WINDOW_RANKS, math.ceil(rank.nb_sought / rank.nb_offsets))
    if greatest_inside is not None:
        nb_turns = min(nb_turns, (greatest_inside - start + 1) // RANK_SPACING)
    if nb_turns >= _LEAST_SPACED_RANKS and nb_turns * rank.nb_offsets >= rank.nb_sought:
        turn, offset, _ = rank.spaced(nb_turns=nb_turns)
        number = start + turn * RANK_SPACING + offset
        scaled = number * rank.scale
        return scaled if greatest_inside is None or scaled <= greatest_inside else number
    usual, others = _whole_choices(facts=bounds, nb_sought=rank.nb_sought)
    nb_usual, nb_others = (sum(len(numbers) for numbers in sequences) for sequences in (usual, others))
    is_bounded_below = any(key in bounds for key in _LOWER_BOUND_KEYS)
    if takes_fractions and is_bounded_below and (not usual[0] or nb_usual + nb_others < rank.nb_sought):
        fraction = _fraction(facts=bounds, rank=rank)
        if fraction is not None:
            return fraction
    if nb_usual + nb_others == 0:
        # The bounds hold one fractional number, or none the site takes, which then refuses its mock as it would any.
        lower = max(bounds[key] for key in _LOWER_BOUND_KEYS if key in bounds)
        upper = min(bounds[key] for key in _UPPER_BOUND_KEYS if key in bounds)
        return float(lower) / 2 + float(upper) / 2
    if nb_usual == 0 or (rank.nb_repeats and nb_others):
        # A collection that repeats a number has them all, so it takes the others in turn, then any of them.
        index_other = max(rank.nb_repeats, 1) - 1
        if index_other < nb_others:
            return _nth_of(sequences=others, index=index_other)
    if rank.nb_repeats > nb_others:
        return _nth_of(sequences=[*usual, *others], index=MOCK_RANDOM.randrange(nb_usual + nb_others))
    return _nth_of(sequences=usual, index=rank.among(count=nb_usual))


def _float_near_a_bound(*, bounds: Mapping[str, Any], rank: MockRank) -> float | None:
    """A float the bounds allow, close to one of them, for bounds too large or too close for a whole number to be one."""
    steps = 1 + rank.among(count=_WINDOW_RANKS)
    lowers = [float(bounds[key]) for key in _LOWER_BOUND_KEYS if key in bounds and abs(bounds[key]) <= sys.float_info.max]
    uppers = [float(bounds[key]) for key in _UPPER_BOUND_KEYS if key in bounds and abs(bounds[key]) <= sys.float_info.max]
    candidates = [
        *(lower + steps * math.ulp(lower) for lower in lowers),
        *(upper - steps * math.ulp(upper) for upper in uppers),
        *(math.nextafter(lower, math.inf) for lower in lowers),
        *(math.nextafter(upper, -math.inf) for upper in uppers),
        *lowers,
        *uppers,
    ]
    return next((candidate for candidate in candidates if math.isfinite(candidate) and _honours(value=candidate, facts=bounds)), None)


def mock_number(*, facts: Mapping[str, Any], kind: MockValueKind = MockValueKind.NUMBER, takes_fractions: bool = True) -> int | float:
    """A number a template can count, loop up to and divide by, inside the site's bounds.

    An honouring example is returned as it is written when there is one. Otherwise the number is whole, inside
    `MOCK_NUMBER_WINDOW`, and greater than the numbers of the mock before it (`mock_draws`).

    Bounds that exclude the window's start move the window to the nearest numbers they allow. When they hold few numbers,
    those are taken one after the other before starting over (`_whole_choices`): bounds from 0 to 10 give 1 to 9, those from
    0 to 1 a fraction, and those from -10 to 0 a negative number. A template may divide by a number or by its distance to a
    bound, so the number is a bound only when few others are inside, and zero only when the site allows nothing else. A
    collection takes them too once it holds every other number.

    Args:
        facts: The site's contract facts, or its bounds under the keys of the facts that state them.
        kind: The kind of value the number stands for, ranked apart from the others.
        takes_fractions: Whether the site takes a fractional number, which it is given when nothing whole but zero is
            strictly inside its bounds. The number is then one a float can hold within them, if any is.
    """
    examples = [example for example in _honouring_examples(facts=facts) if is_plain_number(value=example)]
    if examples:
        return cast("int | float", MOCK_RANDOM.choice(examples))
    rank = take_mock_rank(kind=kind)
    bounds = _finite_bounds(facts=facts)
    number = _ranked_number(bounds=bounds, rank=rank, takes_fractions=takes_fractions)
    if not takes_fractions or not bounds or abs(number) > sys.float_info.max or _honours(value=float(number), facts=bounds):
        return number
    fitting = _float_near_a_bound(bounds=bounds, rank=rank)
    return number if fitting is None else fitting


def _length_bounds(*, facts: Mapping[str, Any]) -> tuple[int, int]:
    """The shortest and longest a mock text of the site may be: its lengths, the longest capped at `MAX_MOCK_TEXT_LENGTH`."""
    min_length = facts.get(ContractFactKey.MIN_LENGTH)
    max_length = facts.get(ContractFactKey.MAX_LENGTH)
    shortest = min(min_length, MAX_MOCK_TEXT_LENGTH) if isinstance(min_length, int) and min_length > 0 else 0
    longest = min(max_length, MAX_MOCK_TEXT_LENGTH) if isinstance(max_length, int) else MAX_MOCK_TEXT_LENGTH
    return shortest, longest


def _padded(*, text: str, shortest: int) -> list[str]:
    """A text lengthened to `shortest` with letters after it, then before it, so a pattern anchored at one end still matches."""
    missing = shortest - len(text)
    if missing <= 0:
        return []
    return [f"{text}{'a' * missing}", f"{'a' * missing}{text}"]


def _generator_dialect(*, pattern: str) -> str:
    """The pattern with the `regex` constructs the generator does not read written in their plain form: an atomic group
    `(?>…)` as `(?:…)`, and a possessive repeat (`a*+`, `a++`, `a?+`, `a{2,}+`) as its greedy one.

    The plain form matches every text the pattern matches and more, so each draw is still checked against the pattern.
    """
    tokens: list[str] = []
    for token_match in _GENERATOR_TOKENS.finditer(pattern):
        token = token_match.group()
        if token == _ATOMIC_GROUP_OPENING:
            tokens.append("(?:")
        elif len(token) > 1 and token.endswith("+") and token[0] in "*+?{":
            tokens.append(token[:-1])
        else:
            tokens.append(token)
    return "".join(tokens)


def _longest_draw(*, items: Any, repeat_limit: int, group_lengths: dict[int, int]) -> int:
    """The longest text polyfactory's generator draws from parsed pattern items with `repeat_limit`, never less.

    It mirrors the generator's cases: a literal, a class or any character draws one character, an anchor or a negative
    lookaround none, a branch its longest alternative, a group, a positive lookaround and a backreference what their
    contents draw, and a repeat its contents as many times as the generator repeats them, its lower count or up to
    `repeat_limit`, whichever is more, within its upper count. A construct the generator has no draw for draws nothing,
    since the generator then gives no draw at all.
    """
    total = 0
    for opcode, value in items:
        match str(opcode).lower():
            case "literal" | "not_literal" | "in" | "any":
                length = 1
            case "branch":
                length = max((_longest_draw(items=branch, repeat_limit=repeat_limit, group_lengths=group_lengths) for branch in value[1]), default=0)
            case "subpattern":
                length = _longest_draw(items=value[3], repeat_limit=repeat_limit, group_lengths=group_lengths)
                if value[0]:
                    group_lengths[value[0]] = length
            case "assert":
                length = _longest_draw(items=value[1], repeat_limit=repeat_limit, group_lengths=group_lengths)
            case "groupref":
                length = group_lengths.get(value, 0)
            case "min_repeat" | "max_repeat":
                least, most, repeated = value
                repetitions = max(least, min(most, repeat_limit))
                length = repetitions * _longest_draw(items=repeated, repeat_limit=repeat_limit, group_lengths=group_lengths)
            case _:
                length = 0
        total = min(total + length, _SATURATED_LENGTH)
    return total


def _draw_steps(*, items: Any, repeat_limit: int) -> int:
    """The most steps polyfactory's generator takes to draw from parsed pattern items with `repeat_limit`, never less.

    Every construct it visits is a step, whether it draws a character or none: a repeat of an anchor or of an empty group
    draws nothing, yet the generator still visits its contents each time it repeats them. A repeat with no contents
    is one step, since `_ClassDrawingRegexFactory` takes none of its turns.
    """
    total = 0
    for opcode, value in items:
        match str(opcode).lower():
            case "branch":
                steps = 1 + max((_draw_steps(items=branch, repeat_limit=repeat_limit) for branch in value[1]), default=0)
            case "subpattern":
                steps = 1 + _draw_steps(items=value[3], repeat_limit=repeat_limit)
            case "assert" | "assert_not":
                steps = 1 + _draw_steps(items=value[1], repeat_limit=repeat_limit)
            case "min_repeat" | "max_repeat":
                least, most, repeated = value
                repetitions = max(least, min(most, repeat_limit))
                steps = 1 + repetitions * _draw_steps(items=repeated, repeat_limit=repeat_limit)
            case _:
                steps = 1
        total = min(total + steps, _SATURATED_LENGTH)
    return total


def _pattern_draw_plan(*, parsed: Any, pattern_length: int, longest: int) -> _DrawPlan | None:
    """How to draw from a parsed pattern so no draw is longer than `longest`, or `None` when no repeat limit gives such draws.

    The repeat limit is the generator's own, lowered until the longest text the pattern can then draw fits `longest` and
    a draw takes at most `_PATTERN_DRAW_STEPS`, so no draw is ever built past them: open repeats nested `n` deep would
    otherwise draw texts `_GENERATOR_REPEAT_LIMIT ** n` long, or take as many steps to draw nothing. The draws together
    hold at most `_PATTERN_DRAW_CHARACTERS` and take at most `_PATTERN_DRAWS_STEPS`, and are one at least.
    """
    for repeat_limit in range(_GENERATOR_REPEAT_LIMIT, -1, -1):
        longest_draw = _longest_draw(items=parsed, repeat_limit=repeat_limit, group_lengths={})
        if longest_draw > longest:
            continue
        steps = _draw_steps(items=parsed, repeat_limit=repeat_limit)
        if steps > _PATTERN_DRAW_STEPS:
            continue
        # The generator reads the whole pattern again for each draw.
        return _DrawPlan(repeat_limit=repeat_limit, nb_draws=_nb_draws(longest_draw=longest_draw, steps=steps), draw_steps=steps + pattern_length)
    return None


def _nb_draws(*, longest_draw: int, steps: int) -> int:
    """How many draws in a row a plan makes without a new text, fewer when its draws are long or take many steps."""
    return min(
        _PATTERN_DRAWS,
        max(1, _PATTERN_DRAW_CHARACTERS // max(longest_draw, 1)),
        max(1, _PATTERN_DRAWS_STEPS // max(steps, 1)),
    )


def _long_draw_plan(*, parsed: Any, pattern_length: int, shortest: int) -> _DrawPlan | None:
    """How to draw texts about `shortest` long, `None` when no number of repeats reaches it, or when a draw would take too many steps.

    Each open repeat is repeated about as many times as the least repeat limit whose longest draw reaches `shortest`, since the
    generator, repeating it any number of times up to that limit, would seldom reach a length the site also bounds above.
    """
    if _longest_draw(items=parsed, repeat_limit=shortest, group_lengths={}) < shortest:
        return None
    repeat_limit = bisect_left(range(shortest), shortest, key=lambda limit: _longest_draw(items=parsed, repeat_limit=limit, group_lengths={}))
    if repeat_limit == 0:
        # Every draw is that long already.
        return None
    steps = _draw_steps(items=parsed, repeat_limit=repeat_limit + 1)
    if steps > _PATTERN_DRAW_STEPS:
        return None
    longest_draw = _longest_draw(items=parsed, repeat_limit=repeat_limit + 1, group_lengths={})
    return _DrawPlan(
        repeat_limit=repeat_limit,
        nb_draws=_nb_draws(longest_draw=longest_draw, steps=steps),
        draw_steps=steps + pattern_length,
        is_near_limit=True,
    )


@lru_cache(maxsize=_DRAW_PLANS_KEPT)
def _pattern_draw_plans(*, pattern: str, shortest: int, longest: int) -> tuple[_DrawPlan, ...]:
    """How to draw from a pattern for a site whose texts are from `shortest` to `longest` long: first draws that all fit the
    site, then, with a higher repeat limit, draws that may not. Planned once for the texts of a site.

    Fitting every draw to the site lowers the repeat limit for every repeat at once, which can leave out the texts that
    reach a `min_length`, as `b{2,3}c{2,3}` drawn no longer than five never draws five characters. The second plan draws
    with the highest repeat limit whose draws fit `MAX_PATTERN_DRAW_LENGTH`, its draws too long for the site left out.

    A third plan draws texts about `shortest` long (`_long_draw_plan`), and comes first when the others reach no such text.
    """
    try:
        parsed = _PATTERN_PARSER.parse(_generator_dialect(pattern=pattern))
    except (re.error, RecursionError):
        return ()
    plans: list[_DrawPlan] = []
    for longest_draw_allowed in (min(longest, MAX_PATTERN_DRAW_LENGTH), MAX_PATTERN_DRAW_LENGTH):
        plan = _pattern_draw_plan(parsed=parsed, pattern_length=len(pattern), longest=longest_draw_allowed)
        if plan is not None and all(plan.repeat_limit != planned.repeat_limit for planned in plans):
            plans.append(plan)
    long_plan = _long_draw_plan(parsed=parsed, pattern_length=len(pattern), shortest=shortest)
    if long_plan is not None:
        is_reached = any(_longest_draw(items=parsed, repeat_limit=plan.repeat_limit, group_lengths={}) >= shortest for plan in plans)
        plans.insert(len(plans) if is_reached else 0, long_plan)
    return tuple(plans)


def _pattern_draw(*, pattern: str, generator: RegexFactory) -> str | None:
    """A text drawn from the pattern by polyfactory's generator, or `None` when the generator cannot draw from it.

    The generator reads a pattern with Python's own parser and maps each construct to a draw: one it has no draw for, such
    as a conditional, is a `KeyError`, and a class it finds no character for, such as one excluding every printable
    character, an `IndexError`.
    """
    try:
        return generator(_generator_dialect(pattern=pattern))
    except (KeyError, IndexError):
        return None


class _SiteTexts:
    """The texts of a site, numbered in the order they are found, each honouring the site and no two the same.

    The draws are seeded from the site, and the site stops drawing on a count of its own draws alone, so a text depends on
    the site and its number, whichever mock asks for it first. A text is drawn when a mock first asks for its number, after
    those before it. The site is complete once its draws took `_SITE_DRAW_STEPS`, or give no new text, and a number past its
    last text then starts over from the first. A site that nothing honours has one text, the most natural it tried.
    """

    def __init__(self, *, facts: Mapping[str, Any]) -> None:
        self._facts = facts
        self._shortest, self._longest = _length_bounds(facts=facts)
        text_format = facts.get(ContractFactKey.FORMAT)
        self._format = ValueFormat(text_format) if isinstance(text_format, str) and text_format in set(ValueFormat) else None
        self._texts: list[str] = []
        self._first_candidate: str | None = None
        self._plans: deque[_DrawPlan] | None = None
        self._generator: RegexFactory | None = None
        self._nb_draws_without_text = 0
        self._nb_steps = 0
        self._is_complete = False
        # The threads building a dry run's mocks share the texts of a site, and a draw starts from what the last one left.
        self._lock = threading.Lock()

    def text(self, *, number: int) -> str:
        """The text of a number.

        Raises:
            DryRunMockTextBudgetError: The steps of its draws would take the dry run past `max_dry_run_mock_text_characters`.
        """
        with self._lock:
            while not self._is_complete and number >= len(self._texts):
                if self._plans is None:
                    self._start()
                elif self._plans and (not self._texts or self._nb_steps < _SITE_DRAW_STEPS):
                    self._draw(plans=self._plans)
                else:
                    self._complete()
            return self._texts[number % len(self._texts)]

    def _start(self) -> None:
        """Try the format's samples, the most natural texts of a site stating one, and plan the draws of one they do not honour."""
        self._plans = deque()
        if self._format is not None and self._keep_text_among(
            candidates=[format_sample(text_format=self._format), format_short_sample(text_format=self._format)]
        ):
            self._is_complete = True
            return
        pattern = self._facts.get(ContractFactKey.PATTERN)
        if isinstance(pattern, str) and not self._is_complete:
            self._plans.extend(_pattern_draw_plans(pattern=pattern, shortest=self._shortest, longest=self._longest))

    def _draw(self, *, plans: deque[_DrawPlan]) -> None:
        """Make one draw from the first plan, and drop the plan once it gives no new text."""
        plan = plans[0]
        pattern = self._facts[ContractFactKey.PATTERN]
        if self._generator is None:
            place = (*(self._facts.get(key) for key in _SITE_FACT_KEYS), plan.repeat_limit, plan.is_near_limit)
            self._generator = _ClassDrawingRegexFactory(
                generator_random=seeded_random(place=place), limit=plan.repeat_limit, is_near_limit=plan.is_near_limit
            )
        # Refused before anything changes, so a site that a dry run's budget stopped is not held to have no other text.
        spend_dry_run_mock_draw_steps(count=plan.draw_steps)
        self._nb_steps += plan.draw_steps
        drawn = _pattern_draw(pattern=pattern, generator=self._generator)
        if drawn is not None and len(drawn) <= self._longest and self._keep_text_among(candidates=self._candidates(drawn=drawn)):
            self._nb_draws_without_text = 0
            return
        self._nb_draws_without_text += 1
        if drawn is None or self._nb_draws_without_text >= plan.nb_draws:
            plans.popleft()
            self._generator = None
            self._nb_draws_without_text = 0

    def _candidates(self, *, drawn: str) -> Iterator[str]:
        r"""The texts a draw is tried as, most natural first.

        A pattern is searched, not matched whole: a draw for `@corp\.com$` reads `@corp.com`, which a format may refuse alone,
        so each draw is also tried after the format's own sample and after a single letter, and lengthened to the site's
        `min_length`.
        """
        yield drawn
        yield f"a{drawn}"
        if self._format is ValueFormat.EMAIL and drawn.startswith("@"):
            yield f"someone{drawn}"
        yield from _padded(text=drawn, shortest=self._shortest)

    def _keep_text_among(self, *, candidates: Iterable[str]) -> bool:
        """Keep the first candidate honouring the site when the site does not have it yet, and say whether it did.

        A candidate whose search passes its time limit completes the site: a pattern that backtracks catastrophically would
        spend that limit on every other one.
        """
        for candidate in candidates:
            if self._first_candidate is None:
                self._first_candidate = candidate
            if pattern_search_overruns(value=candidate, facts=self._facts):
                self._texts = self._texts or [self._first_candidate]
                self._is_complete = True
                return False
            if _honours(value=candidate, facts=self._facts):
                if candidate in self._texts:
                    return False
                self._texts.append(candidate)
                return True
        return False

    def _complete(self) -> None:
        """Draw no more. A site no draw honours is given a plain run of letters when it honours it, else the first text tried."""
        if not self._texts:
            plain = "a" * min(self._shortest or _PLAIN_MOCK_LENGTH, self._longest)
            if not self._keep_text_among(candidates=[plain]):
                self._texts = [self._first_candidate or plain]
        self._is_complete = True


def _site_text(*, facts: Mapping[str, Any]) -> str:
    """The text a mock of a site takes: an honouring example, or the site's text of the number the mock's rank gives.

    A site's texts are kept for the dry run, or for the open scope of mocks when no tally counts the dry run, so each is
    drawn once. A site with an honouring example is never drawn for, and its example is not kept, as the other fields
    stating the same constraints would take it.
    """
    example = next((example for example in _honouring_examples(facts=facts) if isinstance(example, str)), None)
    if example is not None:
        return example
    site_facts: dict[str, Any] = {key: facts[key] for key in _SITE_FACT_KEYS if key in facts}
    if not isinstance(facts.get(ContractFactKey.PATTERN), str):
        # Nothing is drawn for a site stating no pattern, which has one text.
        return _SiteTexts(facts=site_facts).text(number=0)
    site = tuple(site_facts.items())
    number = take_mock_text_number(site=site)
    tally = get_scoped_dry_run_mock_tally()
    keep_site_texts = tally.site_texts if tally is not None else scoped_site_texts
    return keep_site_texts(site=site, make=lambda: _SiteTexts(facts=site_facts)).text(number=number)


def mock_text(*, facts: Mapping[str, Any]) -> str:
    """A text honouring every one of the site's facts, or the most natural candidate when none does, its length added to
    the dry run's budget of mock text.

    The search stops at the first candidate whose search against the site's `pattern` passes its time limit: a pattern
    that backtracks catastrophically would spend that limit on every candidate.

    Raises:
        DryRunMockTextBudgetError: The text, or the steps of its draws, would take the dry run past
            `max_dry_run_mock_text_characters`.
    """
    text = _site_text(facts=facts)
    spend_dry_run_mock_text_characters(count=len(text), slot="a dry run's mock text")
    return text


def mock_provider(*, annotation: Any, facts: Mapping[str, Any]) -> Callable[[], Any] | None:
    """A provider of values for a site holding `annotation` and declaring `facts`, or `None` when polyfactory honours them
    alone: a `Number` or `Text` content (or a refinement of one), and a text with a length, a `pattern` or a `format`.
    """
    if isinstance(annotation, type) and issubclass(annotation, NumberContent):
        number_class = annotation

        def number_content() -> Any:
            return number_class(number=mock_number(facts=facts))

        return number_content
    if isinstance(annotation, type) and issubclass(annotation, TextContent):
        text_class = annotation

        def text_content() -> Any:
            return text_class(text=mock_text(facts=facts))

        return text_content
    if annotation is str and any(key in facts for key in TEXT_CONSTRAINT_KEYS):

        def text() -> str:
            return mock_text(facts=facts)

        return text
    return None
