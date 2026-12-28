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
`MAX_PATTERN_DRAW_LENGTH`, keeps within reach the texts a site's `min_length` asks for (`_pattern_draw_plans`). A
character class is drawn from by its character's place among its members, never by listing every character of its
ranges, so a wide class costs a draw no more than a narrow one (`_ClassDrawingRegexFactory`). The candidates stop at
the first one whose search against the pattern passes its time limit.

A site's draws are seeded from its text facts, so every text drawn for a site is the same one, whichever mock asks for it
and in whatever order.

The draws of all of a dry run's texts are bounded too, since a list holds a thousand texts of one site: a site's draws are
planned once, a site whose draws took `_SITE_DRAW_STEPS` in one dry run reuses the last text that honoured it for its later
mocks (`_site_text`), and the steps every draw takes count against the dry run's budget
(`spend_dry_run_mock_draw_steps`). The runtime searches a pattern with the `regex`
engine, which reads constructs polyfactory's generator cannot draw from, such as atomic groups `(?>…)`,
possessive repeats `a++` and conditionals `(?(1)…|…)`: the first two are drawn from in their plain form, `(?:…)` and
`a+`, whose matches are checked like any draw, and a pattern the generator still cannot read gives no draw, so the mock
falls back to the site's examples and plain candidates, never crashing the dry run.

A number mock is small, whole and positive unless the site's bounds or examples say otherwise, since a template may loop
up to it, index with it or divide by it (`mock_number`). It keeps an integer exact: an example is returned as it is
written, and the bounds are compared as integers, so a bound past a float's precision, such as `9007199254740993`, is
honoured.
"""

import importlib
import math
import re
from collections.abc import Callable, Hashable, Iterator, Mapping, Sequence
from functools import lru_cache
from string import printable
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from polyfactory.value_generators.regex import RegexFactory
from typing_extensions import override

from pipelex.cogt.content_generation.mock_draws import MOCK_RANDOM, MockRank, MockValueKind, seeded_random, take_mock_rank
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

_WINDOW_RANKS = 100
"""How many numbers of a mock follow one another before they start over from the window's start."""

_RANK_SPACING = 3
"""How far apart the numbers of consecutive ranks are, before the draw that makes them differ by one more or less."""

MOCK_NUMBER_WINDOW = range(2, 2 + _WINDOW_RANKS * _RANK_SPACING)
"""Where a mock number lies when its site's bounds allow it. It starts at 2, so a loop up to the number iterates more than
once, and ends low enough for a few nested loops to stay far below a template's render budget."""

_FRACTIONS = 9
"""How many numbers are told apart in a range that holds no whole one."""

_PATTERN_DRAWS = 25
"""How many regex draws a text mock tries at most."""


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
"""The most steps a site's draws may take together for one text, so a pattern that takes many steps is drawn from fewer times."""

_SITE_DRAW_STEPS = 50_000
"""The steps a site's draws take in one dry run before its later texts reuse one it already has: a thousand or so texts of
an ordinary pattern, such as a reference code's."""

_SITE_MISSED_TEXTS = 3
"""How many texts of a site must miss before one that misses is reused: a site draws the same text again, but a search
that its time limit stopped on a busy machine may pass the next time."""

_PATTERN_DRAW_CHARACTERS = 50_000
"""The most characters a site's draws may hold together, so a pattern whose texts are long is drawn from fewer times."""

_DRAW_PLANS_KEPT = 1024
"""How many sites' draw plans are kept, each planned from the site's pattern and longest text alone."""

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
        nb_draws: How many draws to make.
        draw_steps: The most steps one draw takes, reading the pattern included.
    """

    repeat_limit: int
    nb_draws: int
    draw_steps: int


class _ChosenText(NamedTuple):
    """The text chosen for a site, and whether it honours every one of the site's facts."""

    text: str
    is_honouring: bool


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

    def __init__(self, *, generator_random: "Random", limit: int) -> None:
        super().__init__(random=generator_random, limit=limit)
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


def _fractional_number(*, facts: Mapping[str, Any], rank: MockRank) -> float:
    """A number inside bounds that hold no whole one, further along the range for each next rank."""
    lower = float(max(facts[key] for key in (ContractFactKey.MINIMUM, ContractFactKey.EXCLUSIVE_MINIMUM) if key in facts))
    upper = float(min(facts[key] for key in (ContractFactKey.MAXIMUM, ContractFactKey.EXCLUSIVE_MAXIMUM) if key in facts))
    number = lower + (upper - lower) * (rank.place % _FRACTIONS + 1) / (_FRACTIONS + 1)
    if _honours(value=number, facts=facts):
        return number
    # Rounding put the number on an exclusive end: the middle of the range is inside it whenever a float is.
    return (lower + upper) / 2


def mock_number(*, facts: Mapping[str, Any], kind: MockValueKind = MockValueKind.NUMBER) -> int | float:
    """A number a template can count, loop up to and divide by, inside the site's bounds.

    An honouring example is returned as it is written when there is one. Otherwise the number is whole, inside
    `MOCK_NUMBER_WINDOW`, and greater than the numbers of the mock before it (`mock_draws`). Bounds that exclude the
    window's start move the window to the nearest number they allow, and when they hold fewer numbers than the window, the
    numbers are taken one after the other, starting over past the last one. Bounds holding no whole number give a
    fractional one.
    """
    examples = [example for example in _honouring_examples(facts=facts) if is_plain_number(value=example)]
    if examples:
        return cast("int | float", MOCK_RANDOM.choice(examples))
    rank = take_mock_rank(kind=kind)
    lowest, highest = _whole_bounds(facts=facts)
    if lowest is not None and highest is not None and lowest > highest:
        return _fractional_number(facts=facts, rank=rank)
    start = MOCK_NUMBER_WINDOW.start if lowest is None else max(MOCK_NUMBER_WINDOW.start, lowest)
    if highest is None or highest - start + 1 >= len(MOCK_NUMBER_WINDOW):
        return start + (rank.place % _WINDOW_RANKS) * _RANK_SPACING + MOCK_RANDOM.randrange(_RANK_SPACING)
    if highest < start:
        # Every whole number the bounds allow lies below the window.
        return highest
    nb_allowed = highest - start + 1
    # The first rank counts for half of the range at most, so the numbers after it seldom start over.
    return start + (rank.first % max(1, nb_allowed // 2) + rank.nb_before) % nb_allowed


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
        nb_draws = min(
            _PATTERN_DRAWS,
            max(1, _PATTERN_DRAW_CHARACTERS // max(longest_draw, 1)),
            max(1, _PATTERN_DRAWS_STEPS // max(steps, 1)),
        )
        # The generator reads the whole pattern again for each draw.
        return _DrawPlan(repeat_limit=repeat_limit, nb_draws=nb_draws, draw_steps=steps + pattern_length)
    return None


@lru_cache(maxsize=_DRAW_PLANS_KEPT)
def _pattern_draw_plans(*, pattern: str, longest: int) -> tuple[_DrawPlan, ...]:
    """How to draw from a pattern for a site whose texts are at most `longest` long: first draws that all fit the site,
    then, with a higher repeat limit, draws that may not. Planned once for the texts of a site.

    Fitting every draw to the site lowers the repeat limit for every repeat at once, which can leave out the texts that
    reach a `min_length`, as `b{2,3}c{2,3}` drawn no longer than five never draws five characters. The second plan draws
    with the highest repeat limit whose draws fit `MAX_PATTERN_DRAW_LENGTH`, its draws too long for the site left out.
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


def _text_candidates(*, facts: Mapping[str, Any]) -> Iterator[str]:
    """Texts worth trying, most natural first: examples, the format's samples, regex draws and their padded forms, then a
    plain run of letters as long as the lengths allow. None is longer than `MAX_MOCK_TEXT_LENGTH`.
    """
    shortest, longest = _length_bounds(facts=facts)
    for example in _honouring_examples(facts=facts):
        if isinstance(example, str):
            yield example
    text_format = facts.get(ContractFactKey.FORMAT)
    known_format = ValueFormat(text_format) if isinstance(text_format, str) and text_format in set(ValueFormat) else None
    if known_format is not None:
        yield format_sample(text_format=known_format)
        yield format_short_sample(text_format=known_format)
    pattern = facts.get(ContractFactKey.PATTERN)
    if isinstance(pattern, str):
        site = _draw_site(facts=facts)
        for plan in _pattern_draw_plans(pattern=pattern, longest=longest):
            # A generator per text: it keeps a draw's groups while it draws, so one shared between threads would mix them. Its
            # draws are seeded from the site, never from the mock: a dry run reuses a site's text in the mocks built after it
            # (`_site_text`), and which come after varies with the order the mocks are built in.
            generator = _ClassDrawingRegexFactory(generator_random=seeded_random(place=(site, plan.repeat_limit)), limit=plan.repeat_limit)
            for _ in range(plan.nb_draws):
                spend_dry_run_mock_draw_steps(site=site, count=plan.draw_steps)
                drawn = _pattern_draw(pattern=pattern, generator=generator)
                if drawn is None:
                    break
                if len(drawn) > longest:
                    continue
                # A pattern is searched, not matched whole: a draw for `@corp\.com$` reads `@corp.com`, which a format may
                # refuse alone, so each draw is also tried after the format's own sample and after a single letter, and
                # lengthened to the site's `min_length`.
                yield drawn
                yield f"a{drawn}"
                if known_format is ValueFormat.EMAIL and drawn.startswith("@"):
                    yield f"someone{drawn}"
                yield from _padded(text=drawn, shortest=shortest)
    plain_length = shortest or _PLAIN_MOCK_LENGTH
    yield "a" * min(plain_length, longest)


def _draw_site(*, facts: Mapping[str, Any]) -> Hashable:
    """What the draws of a site depend on, the same for every field stating the same text constraints."""
    return tuple(facts.get(key) for key in (ContractFactKey.PATTERN, ContractFactKey.MIN_LENGTH, ContractFactKey.MAX_LENGTH, ContractFactKey.FORMAT))


def _chosen_text(*, facts: Mapping[str, Any]) -> _ChosenText:
    """The first candidate honouring every one of the site's facts, or the most natural candidate when none does."""
    first_candidate: str | None = None
    for candidate in _text_candidates(facts=facts):
        if first_candidate is None:
            first_candidate = candidate
        if pattern_search_overruns(value=candidate, facts=facts):
            break
        if _honours(value=candidate, facts=facts):
            return _ChosenText(text=candidate, is_honouring=True)
    return _ChosenText(text=first_candidate or "", is_honouring=False)


def _site_text(*, facts: Mapping[str, Any]) -> str:
    """The text chosen for a site, the one the dry run kept for it once the site's draws took `_SITE_DRAW_STEPS`.

    A list of a thousand objects asks a thousand times for a text of the same site, and a pattern whose draws take many
    steps, or are all refused, would take them for each. So past that many steps the site's last text is reused: one that
    honours the site, or, when `_SITE_MISSED_TEXTS` texts gave none, one that does not. A site with an honouring example
    is never drawn for, and its example is not kept, as the other fields stating the same constraints would take it.
    """
    example = next((example for example in _honouring_examples(facts=facts) if isinstance(example, str)), None)
    if example is not None:
        return example
    tally = get_scoped_dry_run_mock_tally()
    if tally is None or not isinstance(facts.get(ContractFactKey.PATTERN), str):
        return _chosen_text(facts=facts).text
    site = _draw_site(facts=facts)
    kept = tally.kept_text(site=site)
    is_reusable = kept is not None and (kept.is_honouring or kept.nb_misses >= _SITE_MISSED_TEXTS)
    if kept is not None and is_reusable and tally.draw_steps_of(site=site) >= _SITE_DRAW_STEPS:
        return kept.text
    chosen = _chosen_text(facts=facts)
    tally.keep_text(site=site, text=chosen.text, is_honouring=chosen.is_honouring)
    return chosen.text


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
