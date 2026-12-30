"""Contract facts — what a field, an input slot or a concept states about its value beyond its type.

Single owner of the MTHDS contract-fact rules (spec: `mthds/docs/spec/mthds-format.md`, "Contract Facts", "Formats",
"Units", "Aggregates" and "Choice Options"): the closed set of keys, the value class each applies to, the formats, unit
identifiers, aggregates and tones, and the judgments every site shares, so that a structure field, an input slot and a
concept are refused by one set of rules. The blueprints call these judgments and raise what they find; the projection into
the generated classes and the form descriptors reads the same keys.

Two groups of facts, with different consequences:

- **Constraints**, the four numeric bounds, `min_length`, `max_length`, `pattern` and `format`: a value that breaks one is
  invalid, and the runtime enforces them wherever it validates the value's type.
- **Descriptions**, `unit`, `aggregate` and `examples`: they describe a value and never make it invalid.

Pure standard knowledge: the stdlib and the `regex` engine only, no pydantic and no other `pipelex` import but the hints
vocabulary and the work policy, which sits below every layer, so every layer may read it.

A `pattern` is an author's regular expression run against values a caller sends, so it is matched with a time limit
(`search_pattern`): Python's `re` backtracks without bound, and a pattern such as `^(a|aa)+$` would hold a run, or a
hosted validation, for minutes on a value of a few dozen characters. The `regex` engine reads the same dialect as `re`,
guards many catastrophic shapes itself, and stops a search that passes `PATTERN_SEARCH_TIMEOUT_SECONDS`, which the
judgments below read as a value they could not check. How long a text may be searched is not decided here: before it searches
a value, a judgment asks the work policy (`WorkPlace.PATTERN_SEARCH`), and a refusal breaks the `pattern` in the policy's words.
Nor is how much a pattern may write out once compiled: before the engine compiles one, the work policy is asked too
(`WorkPlace.PATTERN_COMPILE`).
"""

import importlib
import ipaddress
import math
import re
import string
import sys
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time
from enum import StrEnum
from time import monotonic, thread_time
from typing import Any, Generic, NamedTuple, NoReturn, TypeVar, cast
from uuid import UUID

import regex

from pipelex.language.intent_hints import HintSiteValueKind
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work


class ContractFactKey(StrEnum):
    """The keys a contract fact is written under, on a structure field, an input slot or (for `unit`) a concept."""

    MINIMUM = "minimum"
    MAXIMUM = "maximum"
    EXCLUSIVE_MINIMUM = "exclusive_minimum"
    EXCLUSIVE_MAXIMUM = "exclusive_maximum"
    MIN_LENGTH = "min_length"
    MAX_LENGTH = "max_length"
    PATTERN = "pattern"
    FORMAT = "format"
    UNIT = "unit"
    AGGREGATE = "aggregate"
    EXAMPLES = "examples"

    @property
    def applicable_classes(self) -> frozenset["ValueClass"]:
        """The value classes a site must hold for this key to apply there."""
        match self:
            case (
                ContractFactKey.MINIMUM
                | ContractFactKey.MAXIMUM
                | ContractFactKey.EXCLUSIVE_MINIMUM
                | ContractFactKey.EXCLUSIVE_MAXIMUM
                | ContractFactKey.UNIT
                | ContractFactKey.AGGREGATE
            ):
                return frozenset({ValueClass.NUMBER})
            case ContractFactKey.MIN_LENGTH | ContractFactKey.MAX_LENGTH | ContractFactKey.PATTERN | ContractFactKey.FORMAT:
                return frozenset({ValueClass.TEXT})
            case ContractFactKey.EXAMPLES:
                return frozenset(ValueClass)

    @property
    def is_constraint(self) -> bool:
        """Whether a value breaking this fact is invalid: the bounds, the lengths, `pattern` and `format`."""
        match self:
            case (
                ContractFactKey.MINIMUM
                | ContractFactKey.MAXIMUM
                | ContractFactKey.EXCLUSIVE_MINIMUM
                | ContractFactKey.EXCLUSIVE_MAXIMUM
                | ContractFactKey.MIN_LENGTH
                | ContractFactKey.MAX_LENGTH
                | ContractFactKey.PATTERN
                | ContractFactKey.FORMAT
            ):
                return True
            case ContractFactKey.UNIT | ContractFactKey.AGGREGATE | ContractFactKey.EXAMPLES:
                return False


CHOICES_KEY = "choices"
"""The key a site lists its choice options under, which `method.contract_fact_invalid` names as its `fact` too."""

NUMERIC_BOUND_KEYS: tuple[ContractFactKey, ...] = (
    ContractFactKey.MINIMUM,
    ContractFactKey.MAXIMUM,
    ContractFactKey.EXCLUSIVE_MINIMUM,
    ContractFactKey.EXCLUSIVE_MAXIMUM,
)
LENGTH_KEYS: tuple[ContractFactKey, ...] = (ContractFactKey.MIN_LENGTH, ContractFactKey.MAX_LENGTH)
TEXT_CONSTRAINT_KEYS: frozenset[ContractFactKey] = frozenset(
    {ContractFactKey.MIN_LENGTH, ContractFactKey.MAX_LENGTH, ContractFactKey.PATTERN, ContractFactKey.FORMAT}
)
CONTRACT_FACT_KEY_NAMES: tuple[str, ...] = tuple(ContractFactKey)
"""Every contract-fact key, in the order the standard's key table lists them, which is the order a site serializes them in."""


class ContractFactReason(StrEnum):
    """The reasons of `method.contract_fact_invalid`, as the standard's error registry lists them."""

    INAPPLICABLE = "inapplicable"
    NOT_VALUE_SLOT = "not_value_slot"
    MALFORMED = "malformed"
    CONTRADICTORY = "contradictory"
    VALUE_BREAKS_CONTRACT = "value_breaks_contract"
    DUPLICATE_OPTION = "duplicate_option"


class ValueClass(StrEnum):
    """The value classes a site holds, which decide the contract facts it takes. Every other site holds none."""

    TEXT = "text"
    NUMBER = "number"
    DATE = "date"
    TIME = "time"

    @classmethod
    def of_site_kind(cls, *, site_kind: HintSiteValueKind) -> "ValueClass | None":
        """The value class of a site classified for hints, or `None` for a site holding no plain value."""
        match site_kind:
            case HintSiteValueKind.TEXT_VALUED:
                return ValueClass.TEXT
            case HintSiteValueKind.NUMBER_VALUED:
                return ValueClass.NUMBER
            case HintSiteValueKind.DATE_VALUED:
                return ValueClass.DATE
            case HintSiteValueKind.TIME_VALUED:
                return ValueClass.TIME
            case HintSiteValueKind.IMAGE_VALUED | HintSiteValueKind.DOCUMENT_VALUED | HintSiteValueKind.AUDIO_VALUED | HintSiteValueKind.OTHER:
                return None


class FactSiteType(StrEnum):
    """The precise type of the value a site with a value class holds, which decides what an example or a bound may be.

    A field typed by a field type knows it exactly; a site typed by a concept knows only its value class, so a date-valued
    concept takes either a date or a date-time, and a number-valued one any number.
    """

    TEXT = "text"
    INTEGER = "integer"
    NUMBER = "number"
    DATE = "date"
    DATETIME = "datetime"
    DATE_OR_DATETIME = "date_or_datetime"
    TIME = "time"

    @property
    def value_class(self) -> ValueClass:
        match self:
            case FactSiteType.TEXT:
                return ValueClass.TEXT
            case FactSiteType.INTEGER | FactSiteType.NUMBER:
                return ValueClass.NUMBER
            case FactSiteType.DATE | FactSiteType.DATETIME | FactSiteType.DATE_OR_DATETIME:
                return ValueClass.DATE
            case FactSiteType.TIME:
                return ValueClass.TIME

    @property
    def is_integer(self) -> bool:
        match self:
            case FactSiteType.INTEGER:
                return True
            case (
                FactSiteType.TEXT
                | FactSiteType.NUMBER
                | FactSiteType.DATE
                | FactSiteType.DATETIME
                | FactSiteType.DATE_OR_DATETIME
                | FactSiteType.TIME
            ):
                return False

    @classmethod
    def of_concept_class(cls, *, value_class: ValueClass) -> "FactSiteType":
        """The type of a site typed by a concept of a value class, which states no finer type."""
        match value_class:
            case ValueClass.TEXT:
                return FactSiteType.TEXT
            case ValueClass.NUMBER:
                return FactSiteType.NUMBER
            case ValueClass.DATE:
                return FactSiteType.DATE_OR_DATETIME
            case ValueClass.TIME:
                return FactSiteType.TIME


class ValueFormat(StrEnum):
    """The closed set of `format` values, each the JSON Schema format of the same name."""

    EMAIL = "email"
    URI = "uri"
    DATE_TIME = "date-time"
    UUID = "uuid"
    HOSTNAME = "hostname"
    IPV4 = "ipv4"
    IPV6 = "ipv6"


class AggregateWord(StrEnum):
    """How the values of a number-valued field combine across the records that hold it."""

    SUM = "sum"
    AVERAGE = "average"


class Tone(StrEnum):
    """How a choice option or a condition's outcome reads to a person. Never a colour: each consumer maps it to its own palette."""

    POSITIVE = "positive"
    CAUTION = "caution"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"


PERCENT_UNIT = "percent"

UNITS_OF_MEASURE: frozenset[str] = frozenset(
    {
        # Length
        "mm",
        "cm",
        "m",
        "km",
        # Area
        "m2",
        # Volume
        "ml",
        "l",
        # Mass
        "g",
        "kg",
        "t",
        # Duration
        "ms",
        "s",
        "min",
        "h",
        "day",
        # Data size, in powers of 1000
        "byte",
        "kB",
        "MB",
        "GB",
    }
)
"""The units of measure the standard lists, compared exactly, letter case included."""

_CURRENCY_CODE_PATTERN = re.compile(r"[A-Z]{3}")


def is_unit_identifier(*, unit: str) -> bool:
    """Whether a string is a unit identifier: an ISO 4217-shaped currency code, `percent`, or a listed unit of measure.

    A currency is any three uppercase ASCII letters: the standard has a validator warn, never refuse, about a code its copy of
    ISO 4217 does not list, since the list changes over time.
    """
    return bool(_CURRENCY_CODE_PATTERN.fullmatch(unit)) or unit == PERCENT_UNIT or unit in UNITS_OF_MEASURE


# ---- Formats ------------------------------------------------------------------------------------------------------------

# RFC 5321's `Mailbox` with a dot-string local part and a domain of host-name labels: the shape every validator of the
# JSON Schema `email` format reads alike. A quoted local part and an address literal are left out, as they are by the
# common validators.
_EMAIL_PATTERN = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
    r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)
# RFC 3986: a scheme, a colon, then characters a URI may hold, with no white space.
_URI_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`]*")
# RFC 3339 `date-time`: a full date, `T` (or `t`, or a space is NOT allowed), a time with optional fraction, and an offset.
_DATE_TIME_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})")
_UUID_PATTERN = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")
_HOSTNAME_LABEL_PATTERN = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_IPV4_PATTERN = re.compile(r"(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}")
_HOSTNAME_MAX_LENGTH = 253


def format_sample(*, text_format: ValueFormat) -> str:
    """A well-formed text of a format, for a mock value that has to satisfy the format and has no authored example."""
    match text_format:
        case ValueFormat.EMAIL:
            return "someone@example.com"
        case ValueFormat.URI:
            return "https://example.com/"
        case ValueFormat.DATE_TIME:
            return "2026-01-01T09:00:00Z"
        case ValueFormat.UUID:
            return "123e4567-e89b-42d3-a456-426614174000"
        case ValueFormat.HOSTNAME:
            return "example.com"
        case ValueFormat.IPV4:
            return "192.0.2.1"
        case ValueFormat.IPV6:
            return "2001:db8::1"


def format_short_sample(*, text_format: ValueFormat) -> str:
    """The shortest well-formed text of a format a mock tries when the site's `max_length` leaves no room for `format_sample`."""
    match text_format:
        case ValueFormat.EMAIL:
            return "a@b.co"
        case ValueFormat.URI:
            return "https://a.co"
        case ValueFormat.DATE_TIME:
            return "2026-01-01T09:00:00Z"
        case ValueFormat.UUID:
            return "123e4567-e89b-42d3-a456-426614174000"
        case ValueFormat.HOSTNAME:
            return "a.co"
        case ValueFormat.IPV4:
            return "1.1.1.1"
        case ValueFormat.IPV6:
            return "::1"


def text_matches_format(*, text: str, text_format: ValueFormat) -> bool:
    """Whether a text is well-formed in a format. The runtime asserts every format, whatever a schema validator does by default."""
    match text_format:
        case ValueFormat.EMAIL:
            return bool(_EMAIL_PATTERN.fullmatch(text))
        case ValueFormat.URI:
            return bool(_URI_PATTERN.fullmatch(text))
        case ValueFormat.DATE_TIME:
            if not _DATE_TIME_PATTERN.fullmatch(text):
                return False
            try:
                datetime.fromisoformat(text.replace("z", "Z").replace("t", "T"))
            except ValueError:
                return False
            return True
        case ValueFormat.UUID:
            if not _UUID_PATTERN.fullmatch(text):
                return False
            UUID(text)
            return True
        case ValueFormat.HOSTNAME:
            if not text or len(text) > _HOSTNAME_MAX_LENGTH:
                return False
            return all(_HOSTNAME_LABEL_PATTERN.fullmatch(label) for label in text.removesuffix(".").split("."))
        case ValueFormat.IPV4:
            return bool(_IPV4_PATTERN.fullmatch(text))
        case ValueFormat.IPV6:
            try:
                ipaddress.IPv6Address(text)
            except ValueError:
                return False
            return True


PATTERN_SEARCH_TIMEOUT_SECONDS = 0.1
"""The longest one search of a value against an authored `pattern` may take before it is stopped and the value counts as
not checked. A pattern an author means runs in microseconds on any value a form or a model writes; only a pattern that
backtracks catastrophically reaches it, and the value it was searched in is then refused, never let through unchecked.
"""

PATTERN_INPUT_SEARCH_BUDGET_SECONDS = 1.0
"""The longest the searches of all the values of one input, or of one generated output, may take together, each search
still stopped at `PATTERN_SEARCH_TIMEOUT_SECONDS`: a list of values that each fall just under the per-value limit would
otherwise spend it once per item. A value searched once the budget is spent counts as not checked, and is refused.
"""

_DECIDED_SEARCHES_KEPT = 10_000
"""How many decided searches one budget keeps, so the same text searched again for the same pattern is answered at once."""


class PatternSearchBudget:
    """The time the pattern searches of several values may take together, such as the values of one input, the inputs of
    one run or the examples and defaults of one method load.

    A budget counts the time its searches take, never the time between them, so the work a load or a run does between two
    searches, such as reading a stored value, spends none of it. A search that ends counts the processor time it took, so
    a process busy in other threads never makes ordinary values spend a budget. Each search is still stopped at
    `PATTERN_SEARCH_TIMEOUT_SECONDS` and at what is left of every budget it is charged to, and a value searched once one
    of them is spent counts as not checked. A budget also keeps the outcome of the searches it decided, up to
    `_DECIDED_SEARCHES_KEPT` of them, so a text searched again for the same pattern, such as an example a load judges both
    when it parses a structure and when it builds its concept, or a value repeated in a list, costs nothing more.

    Its charges are atomic across threads, since a load's or a run's worker threads may search under the same budget.

    Attributes:
        seconds: The time the searches may take together.
        holder: What shares the budget, as a refusal names it, such as "the values of one input".
        is_renewed_per_answer: Whether each answer a model is asked for again gets the whole time anew
            (`renew_answer_pattern_search_budgets`), as the budget of one generated output does.
        lets_work_refusals_out: Whether a value the work policy refuses to search ends the step with the policy's
            `WorkRefusedError`, as any other work it refuses there does, instead of being refused by its class like a
            value breaking any other constraint (`refuse_value`). It holds for what a step makes or types again, which no
            input names, and never for an input, an example, a default or a mock of a model's answer.
    """

    def __init__(self, *, seconds: float, holder: str, is_renewed_per_answer: bool = False, lets_work_refusals_out: bool = False) -> None:
        self.seconds = seconds
        self.holder = holder
        self.is_renewed_per_answer = is_renewed_per_answer
        self.lets_work_refusals_out = lets_work_refusals_out
        self._spent = 0.0
        self._decided: dict[tuple[str, str], bool] = {}
        self._lock = threading.Lock()

    @classmethod
    def for_input(cls) -> "PatternSearchBudget":
        """The budget the values of one input share, `PATTERN_INPUT_SEARCH_BUDGET_SECONDS`."""
        return cls(seconds=PATTERN_INPUT_SEARCH_BUDGET_SECONDS, holder="the values of one input")

    @classmethod
    def for_output(cls, *, lets_work_refusals_out: bool = False) -> "PatternSearchBudget":
        """The budget the values of one generated output share, such as the objects a model writes for one step or the
        structure one construct composes, `PATTERN_INPUT_SEARCH_BUDGET_SECONDS` as for an input.

        A model asked again for an answer its first one did not honour gives a new output, so each answer gets the whole
        time anew (`renew_answer_pattern_search_budgets`). `lets_work_refusals_out` is for a value the step made: the rows
        of a table it reads, the defaults of a schema and a dry run's mock of a model's answer leave it off.
        """
        return cls(
            seconds=PATTERN_INPUT_SEARCH_BUDGET_SECONDS,
            holder="the values of one output",
            is_renewed_per_answer=True,
            lets_work_refusals_out=lets_work_refusals_out,
        )

    @classmethod
    def for_memory(cls) -> "PatternSearchBudget":
        """The budget the values of one run's memory share while they are typed again from their transport form,
        `PATTERN_INPUT_SEARCH_BUDGET_SECONDS` as for an input.
        """
        return cls(seconds=PATTERN_INPUT_SEARCH_BUDGET_SECONDS, holder="the values of one run's memory", lets_work_refusals_out=True)

    @property
    def remaining(self) -> float:
        """The search time left, at most 0 once the budget is spent."""
        with self._lock:
            return self.seconds - self._spent

    @property
    def is_spent(self) -> bool:
        """Whether no search time is left."""
        return self.remaining <= 0

    def charge(self, *, seconds: float) -> None:
        """Count `seconds` of searching against the budget."""
        with self._lock:
            self._spent += seconds

    def renew(self) -> None:
        """Give the budget its whole time again, keeping the searches it decided."""
        with self._lock:
            self._spent = 0.0

    def decided(self, *, pattern: str, text: str) -> bool | None:
        """Whether a search of `text` for `pattern` this budget already decided matched, or `None` when it decided none."""
        with self._lock:
            return self._decided.get((pattern, text))

    def remember(self, *, pattern: str, text: str, matches: bool) -> None:
        """Keep a decided search, while the budget keeps fewer than `_DECIDED_SEARCHES_KEPT`."""
        with self._lock:
            if len(self._decided) < _DECIDED_SEARCHES_KEPT:
                self._decided[pattern, text] = matches


_scoped_pattern_search_budgets: ContextVar[tuple[PatternSearchBudget, ...]] = ContextVar("scoped_pattern_search_budgets", default=())


@contextmanager
def charging_pattern_searches_to(*, budget: PatternSearchBudget) -> Generator[PatternSearchBudget, None, None]:
    """Charge every pattern search made inside the block to `budget`, besides the budgets of the blocks around it.

    A search made inside is stopped at what is left of each budget it is charged to, so a block opened inside another
    never lets its searches take more than the outer block has left. The budgets live in the context: a worker thread
    started with a copy of the block's context, such as a method load's, charges the same budget.
    """
    token = _scoped_pattern_search_budgets.set((*_scoped_pattern_search_budgets.get(), budget))
    try:
        yield budget
    finally:
        _scoped_pattern_search_budgets.reset(token)


def is_charging_pattern_searches() -> bool:
    """Whether a block around the caller charges its pattern searches to a budget (`charging_pattern_searches_to`)."""
    return bool(_scoped_pattern_search_budgets.get())


def renew_answer_pattern_search_budgets() -> None:
    """Give their whole time again to the budgets of the blocks around that are renewed per answer, before a model's answer
    is checked: an answer asked for again is a new output, whose values a first answer's searches must not leave unchecked.
    """
    for budget in _scoped_pattern_search_budgets.get():
        if budget.is_renewed_per_answer:
            budget.renew()


def _budgets_in_effect(*, budget: PatternSearchBudget | None) -> tuple[PatternSearchBudget, ...]:
    scoped = _scoped_pattern_search_budgets.get()
    return (*scoped, budget) if budget is not None else scoped


def spent_pattern_search_budget(*, budget: PatternSearchBudget | None = None) -> PatternSearchBudget | None:
    """The first spent budget a search would be charged to, `budget` and those of the blocks around it, or `None`."""
    for candidate in _budgets_in_effect(budget=budget):
        if candidate.is_spent:
            return candidate
    return None


_SHOWN_TEXT_MAX_CHARACTERS = 60
"""How much of a text a refusal quotes: a caller's value may be a long stored text, or hold what they would not see logged."""


def shown_value(*, value: Any) -> str:
    """A value as a refusal quotes it: its `repr`, a text longer than `_SHOWN_TEXT_MAX_CHARACTERS` cut there and its length
    stated, any other value cut likewise, so a message never carries a whole stored text.
    """
    if isinstance(value, str) and len(value) > _SHOWN_TEXT_MAX_CHARACTERS:
        return f"{value[:_SHOWN_TEXT_MAX_CHARACTERS]!r}… ({len(value)} characters)"
    shown = repr(value)
    if len(shown) > 2 * _SHOWN_TEXT_MAX_CHARACTERS:
        return f"{shown[: 2 * _SHOWN_TEXT_MAX_CHARACTERS]}…"
    return shown


MAX_PATTERN_SOURCE_CHARACTERS = 4096
"""The most characters a `pattern` may be written with.

The engines that judge and search a pattern hold memory and take time in proportion to its source, and a compiled pattern
is kept for the next search. No pattern a form or a record means comes near this bound.
"""

MAX_PATTERN_EXPANDED_POSITIONS = 10_000
"""The most positions a `pattern` may hold once its counted repetitions are written out at their lower counts, a
character class counting the characters it is written with.

The `regex` engine that searches a pattern writes out a counted repetition when it compiles it, so `(ab){1000000}` holds
half a gigabyte for a second before any value is read, and each copy of a character class holds its members. No pattern a
form or a record means comes near this bound, which also keeps a pattern within the counts RE2-based validators accept.
"""

# The digits of a count are ASCII, as both engines read them: braces around any other digit are characters.
_QUANTIFIER_COUNT = re.compile(r"\{([0-9]+)(?:,([0-9]*))?\}")
_VERBOSE_QUANTIFIER_COUNT = re.compile(r"([0-9]+)(?:,([0-9]*))?")
_COUNT_CHARACTERS = frozenset("0123456789,")
"""The counts that repeat nothing, which the `regex` engine drops."""
_MAX_COUNT_DIGITS = 7

# What the braces of a fuzzy constraint hold as the `regex` engine reads one, such as `e<=0` or `0<=i<1,2i+1d<4`: bounds on
# the errors (`e`) of a match, or on its substitutions (`s`), insertions (`i`) or deletions (`d`), and equations.
_FUZZY_CHARACTERS = frozenset("0123456789deis<=+,")
_FUZZY_BOUND = re.compile(r"([deis])(?:(<=?)([0-9]+))?|([0-9]+)(<=?)([deis])(<=?)([0-9]+)")
_FUZZY_EQUATION = re.compile(r"[0-9]*[dis](?:\+[0-9]*[dis])*<=?[0-9]+")
_FUZZY_TEST = re.compile(r"\\(?:N\{[^}]*\}|.)[0-9A-Fa-f]*|[^\\\[]", re.DOTALL)

# A group's inline flags: those it turns on, those it turns off, and whether they hold for its contents (`:`) or for the
# rest of the pattern (`)`), as in `(?x)`, `(?i-x:…)`.
_INLINE_FLAGS = re.compile(r"\(\?([a-zA-Z]*)(?:-([a-zA-Z]*))?([:)])")
_VERBOSE_FLAG = "x"


def _class_end(*, pattern: str, start: int) -> int:
    """The index just past the character class opening at `start`, a `]` right after `[` or `[^` being a member."""
    index = start + 1
    if index < len(pattern) and pattern[index] == "^":
        index += 1
    if index < len(pattern) and pattern[index] == "]":
        index += 1
    while index < len(pattern) and pattern[index] != "]":
        if pattern[index] == "\\":
            index += 2
        else:
            index = _posix_class_end(pattern=pattern, start=index) or index + 1
    return index + 1


_POSIX_CLASS_NAME_CHARACTERS = frozenset(string.ascii_letters + string.digits + " &_-.")
"""What the `regex` engine reads as the name of a POSIX class `[:name:]` inside a character class."""

_POSIX_CLASS_VALUE_CHARACTERS = _POSIX_CLASS_NAME_CHARACTERS | frozenset("/")
"""What the `regex` engine reads as the value of a qualified POSIX class name, `[:property=value:]`."""


def _posix_class_end(*, pattern: str, start: int) -> int | None:
    """The index just past the POSIX class `[:…:]` opening at `start` inside a character class, read as the `regex` engine
    reads one, whose `]` does not end the enclosing class, or `None` when no POSIX class opens there.
    """
    if not pattern.startswith("[:", start):
        return None
    index = start + 2
    if index < len(pattern) and pattern[index] == "^":
        index += 1
    while index < len(pattern) and pattern[index] in _POSIX_CLASS_NAME_CHARACTERS:
        index += 1
    if index < len(pattern) and pattern[index] in ":=":
        value_end = index + 1
        while value_end < len(pattern) and pattern[value_end] in _POSIX_CLASS_VALUE_CHARACTERS:
            value_end += 1
        if pattern[index + 1 : value_end].strip():
            index = value_end
    if not pattern.startswith(":]", index):
        return None
    return index + 2


def _group_body_start(*, pattern: str, start: int) -> int:
    """The index of the first character of the contents of the group opening at `start`, past a special group's prefix:
    `?:`, `?=`, `?!`, `?<=`, `?<!`, a name (`?P<name>`, `?<name>`), inline flags (`?i:`, while `?i)` stops at its `)`) or
    a conditional's condition (`?(1)`, `?(name)`), whose `)` does not close the group.
    """
    index = start + 1
    if index >= len(pattern) or pattern[index] != "?":
        return index
    if pattern.startswith("(?(", start):
        # As the engine reads it, the condition is a group number or name, which holds no `)`.
        condition_end = pattern.find(")", start + 3)
        return len(pattern) if condition_end < 0 else condition_end + 1
    index += 1
    while index < len(pattern) and pattern[index] not in ":=!>)":
        index += 1
    if index < len(pattern) and pattern[index] != ")":
        index += 1
    return index


def _is_count_of_one(*, count_match: re.Match[str]) -> bool:
    """Whether the counts of a counted repetition ask for one repeat exactly, an upper count left out being the lower one
    and an empty one, as in `{1,}`, no bound.
    """
    least, most = count_match.group(1), count_match.group(2)
    return least.lstrip("0") == "1" and (most is None or most.lstrip("0") == "1")


def _count_at(*, pattern: str, start: int, is_verbose: bool) -> tuple[str, bool, int] | None:
    """The digits of the lower count of the counted repetition whose `{` is at `start`, whether its counts ask for the part
    once and no more, as `{1}` and `{01,1}` do, and the index just past its `}`, or `None` when the braces hold no count.

    In verbose mode the `regex` engine ignores whitespace and `#` comments inside the braces, so `{ 1 000 }` counts a
    thousand there, and so do the same braces with a comment line before or after the digits. The braces are read no
    further than the first character a count cannot hold, a comment skipped to the end of its line, so each part of a
    pattern is read once.
    """
    if not is_verbose:
        count_match = _QUANTIFIER_COUNT.match(pattern, start)
        return None if count_match is None else (count_match.group(1), _is_count_of_one(count_match=count_match), count_match.end())
    count_characters: list[str] = []
    index = start + 1
    while index < len(pattern):
        character = pattern[index]
        if character == "}":
            count_match = _VERBOSE_QUANTIFIER_COUNT.fullmatch("".join(count_characters))
            return None if count_match is None else (count_match.group(1), _is_count_of_one(count_match=count_match), index + 1)
        if character == "#":
            line_end = pattern.find("\n", index)
            if line_end < 0:
                return None
            index = line_end + 1
        elif character.isspace():
            index += 1
        elif character in _COUNT_CHARACTERS:
            count_characters.append(character)
            index += 1
        else:
            return None
    return None


def _next_character(*, pattern: str, start: int, is_verbose: bool) -> int:
    """The index of the first character at or after `start` that is part of the pattern, which in verbose mode whitespace
    and `#` comments are not, or the pattern's length when there is none.
    """
    index = start
    while is_verbose and index < len(pattern):
        if pattern[index].isspace():
            index += 1
        elif pattern[index] == "#":
            line_end = pattern.find("\n", index)
            index = len(pattern) if line_end < 0 else line_end + 1
        else:
            break
    return index


def _allows_no_error(*, constraint: str) -> bool:
    """Whether what a fuzzy constraint's braces hold is one allowing no error at all, such as `e<=0` or `s<1,i<1,d<1`."""
    is_zero_by_kind: dict[str, bool] = {}
    for item in constraint.split(","):
        bound = _FUZZY_BOUND.fullmatch(item)
        kind = (bound.group(1) or bound.group(6)) if bound is not None else None
        if bound is not None and kind is not None and kind not in is_zero_by_kind:
            comparison, most = (bound.group(2), bound.group(3)) if bound.group(1) else (bound.group(7), bound.group(8))
            least = bound.group(4) or ""
            is_most_zero = most is not None and most.lstrip("0") == ("" if comparison == "<=" else "1")
            is_zero_by_kind[kind] = is_most_zero and not least.lstrip("0")
        elif _FUZZY_EQUATION.fullmatch(item) is None:
            return False
    return is_zero_by_kind.get("e", False) or all(is_zero_by_kind.get(kind, False) for kind in "sid")


def _dropped_fuzzy_constraint_end(*, pattern: str, start: int, is_verbose: bool) -> int | None:
    """The index just past the fuzzy constraint whose `{` is at `start` when it allows no error, or `None` for any other braces.

    Python's `re` reads `(ab){e<=0}` as a group followed by characters, while the `regex` engine reads a constraint on the
    errors of the group's match and drops one allowing none, so a count after it repeats the group. A constraint allowing
    errors needs no reading: the engine refuses a count after it.
    """
    constraint: list[str] = []
    index = _next_character(pattern=pattern, start=start + 1, is_verbose=is_verbose)
    while index < len(pattern) and pattern[index] in _FUZZY_CHARACTERS:
        constraint.append(pattern[index])
        index = _next_character(pattern=pattern, start=index + 1, is_verbose=is_verbose)
    if not _allows_no_error(constraint="".join(constraint)):
        return None
    if pattern.startswith(":", index):
        # The characters an error may be made of: one character, one escape or one class.
        index = _next_character(pattern=pattern, start=index + 1, is_verbose=is_verbose)
        if pattern.startswith("[", index):
            index = _class_end(pattern=pattern, start=index)
        else:
            tested = _FUZZY_TEST.match(pattern, index)
            if tested is None:
                return None
            index = tested.end()
        index = _next_character(pattern=pattern, start=index, is_verbose=is_verbose)
    return index + 1 if pattern.startswith("}", index) else None


def _verbose_inside_group(*, pattern: str, start: int, is_verbose: bool) -> tuple[bool, bool]:
    """Whether verbose mode holds inside the group opening at `start`, and whether the group sets it for the whole pattern.

    A group of flags alone, `(?x)`, sets verbose mode for the whole pattern, Python reading such a group only at the
    pattern's start; a scoped group, `(?x:…)` or `(?-x:…)`, turns it on or off for its contents; any other group keeps
    the mode around it.
    """
    flags_match = _INLINE_FLAGS.match(pattern, start)
    if flags_match is None:
        return is_verbose, False
    turned_on, turned_off, ending = flags_match.group(1), flags_match.group(2) or "", flags_match.group(3)
    if ending == ")":
        is_set_for_the_pattern = _VERBOSE_FLAG in turned_on
        return is_verbose or is_set_for_the_pattern, is_set_for_the_pattern
    return (is_verbose or _VERBOSE_FLAG in turned_on) and _VERBOSE_FLAG not in turned_off, False


def _expanded_size(
    *,
    pattern: str,
    limit: int,
    position_weight: int,
    class_position_weight: int,
    class_character_weight: int,
    group_weight: int = 0,
    is_written_as_compiled: bool = False,
) -> int:
    """The size a pattern holds once each counted repetition is written out at its lower count, or `limit + 1` as soon as it
    passes `limit`.

    One character or one escape weighs `position_weight`, and one character class `class_position_weight` plus
    `class_character_weight` for each character it is written with, its brackets included; a group weighs its contents,
    one position at least, since the engine writes out the copies of a group matching nothing, such as `()`, too;
    a count `{n}`, `{n,}` or `{n,m}` repeats the position or group before it `n` times. Read lexically, of a pattern that
    compiles, with a special group's prefix, such as `?:`, skipped, an inline comment `(?#…)` read as no part of it, and
    read as the `regex` engine reads it in verbose mode (the `x` flag), where whitespace and `#` comments are no part of
    the pattern and a count may hold whitespace and comments. The few shapes a lexical reading takes for more, such as a
    backreference's digits, only ever overestimate.

    `is_written_as_compiled` reads the copies the `regex` engine makes instead: it writes a repeated part out once for each
    repeat its lower count asks for and once more for the further ones, so `a+` holds two copies of `a`, `a{3}` four, and
    `a*`, `a?` and `a{1}` one. Each repeat then weighs one position more, and each group `group_weight` more than its contents.
    """
    over_limit = limit + 1
    group_totals: list[int] = [0]
    group_verbose_modes: list[bool] = [False]
    last_atom = 0
    index = 0
    while index < len(pattern):
        character = pattern[index]
        is_verbose = group_verbose_modes[-1]
        count = _count_at(pattern=pattern, start=index, is_verbose=is_verbose) if character == "{" and last_atom else None
        if count is not None:
            digits, is_count_of_one, index = count
            if len(digits) > _MAX_COUNT_DIGITS:
                return over_limit
            if not is_written_as_compiled:
                group_totals[-1] += last_atom * max(int(digits) - 1, 0)
            elif not is_count_of_one:
                group_totals[-1] += last_atom * int(digits) + position_weight
            last_atom = 0
        elif is_written_as_compiled and character == "+" and last_atom:
            group_totals[-1] += last_atom + position_weight
            last_atom = 0
            index += 1
        elif pattern.startswith("(?#", index):
            # An inline comment is no part of the pattern: a count after it repeats the atom before it.
            index = _inline_comment_end(pattern=pattern, start=index)
            continue
        elif character == "{" and (constraint_end := _dropped_fuzzy_constraint_end(pattern=pattern, start=index, is_verbose=is_verbose)):
            # A constraint the engine drops: a count after it repeats the atom before it.
            index = constraint_end
            continue
        elif character == "(":
            is_verbose_inside, is_set_for_the_pattern = _verbose_inside_group(pattern=pattern, start=index, is_verbose=is_verbose)
            if is_set_for_the_pattern:
                group_verbose_modes = [True] * len(group_verbose_modes)
            flags_match = _INLINE_FLAGS.match(pattern, index)
            if flags_match is not None and flags_match.group(3) == ")":
                # A group of flags alone holds no position: a count after it repeats the atom before it.
                index = flags_match.end()
                continue
            group_totals.append(0)
            group_verbose_modes.append(is_verbose_inside)
            last_atom = 0
            index = _group_body_start(pattern=pattern, start=index)
            continue
        elif character == ")" and len(group_totals) > 1:
            last_atom = max(group_totals.pop(), position_weight) + group_weight
            group_verbose_modes.pop()
            group_totals[-1] += last_atom
            index += 1
        elif is_verbose and character.isspace():
            # Whitespace is no part of a verbose pattern: a count after it repeats the atom before it.
            index += 1
            continue
        elif is_verbose and character == "#":
            # A comment runs to the end of its line.
            line_end = pattern.find("\n", index)
            index = len(pattern) if line_end < 0 else line_end + 1
            continue
        else:
            atom = position_weight
            if character == "\\":
                index += 2
            elif character == "[":
                class_end = _class_end(pattern=pattern, start=index)
                atom = class_position_weight + class_character_weight * (class_end - index)
                index = class_end
            else:
                index += 1
            last_atom = atom
            group_totals[-1] += atom
        if group_totals[-1] > limit:
            return over_limit
    return min(sum(group_totals), over_limit)


def _inline_comment_end(*, pattern: str, start: int) -> int:
    """The index just past the inline comment `(?#…)` opening at `start`, whose `)` ends it unless escaped, as the engines
    read it, or the pattern's length when nothing ends it.
    """
    index = start + 3
    while index < len(pattern):
        character = pattern[index]
        if character == "\\":
            index += 2
        elif character == ")":
            return index + 1
        else:
            index += 1
    return len(pattern)


def pattern_expanded_positions(*, pattern: str) -> int:
    """The positions a pattern holds once each counted repetition is written out at its lower count, or one past
    `MAX_PATTERN_EXPANDED_POSITIONS` as soon as it passes it.

    A position is one character or one escape, and a character class holds as many positions as the characters it is
    written with, its brackets included, so `[a-z]` holds five; a group holds the positions of its contents, one at least; a count
    `{n}`, `{n,}` or `{n,m}` repeats the position or group before it `n` times. Read lexically, of a pattern that compiles,
    with a special group's prefix, such as `?:`, skipped, and in verbose mode (the `x` flag) as the `regex` engine reads
    it: whitespace and comments hold no position, and whitespace or a comment inside a count's braces is ignored, so
    `(?x)(ab){ 100}` holds two hundred. The few shapes a lexical reading takes for more positions, such as a
    backreference's digits, only ever overestimate.
    """
    return _expanded_size(pattern=pattern, limit=MAX_PATTERN_EXPANDED_POSITIONS, position_weight=1, class_position_weight=0, class_character_weight=1)


_COMPILED_SIZE_COUNTED = 10_000_000
"""How far the written-out size of a pattern is counted. A larger one is stated as one more than this."""

_SQUARED_GROUPS_PER_CHARACTER = 150
"""How much of the square of a pattern's written-out groups counts as one character: the engine goes through the groups that
follow one another once for each of them. The groups of an ordinary pattern add a few characters at most."""


def pattern_compile_characters(*, pattern: str) -> int:
    """The characters a pattern that compiles holds once the `regex` engine wrote it out, at least in proportion to the time it
    takes to compile it. Read in time proportional to the pattern's length, whatever it writes out.

    A character, an escape, a group or a repeat counts one, a character class the characters it is written with, and a repeated
    part counts once for each copy the engine makes of it (`_expanded_size`), the copies of nested repeats multiplied. A pattern
    counts its own length at least, and more for groups written out by the thousand (`_SQUARED_GROUPS_PER_CHARACTER`).
    """
    written_out = _expanded_size(
        pattern=pattern,
        limit=_COMPILED_SIZE_COUNTED,
        position_weight=1,
        class_position_weight=0,
        class_character_weight=1,
        group_weight=1,
        is_written_as_compiled=True,
    )
    groups = _expanded_size(
        pattern=pattern,
        limit=_COMPILED_SIZE_COUNTED,
        position_weight=0,
        class_position_weight=0,
        class_character_weight=0,
        group_weight=1,
        is_written_as_compiled=True,
    )
    return max(len(pattern), written_out) + groups * groups // _SQUARED_GROUPS_PER_CHARACTER


class _MemberComparisons(NamedTuple):
    """What testing a character against each kind of member of a class takes, in comparisons with one listed character."""

    character: int
    range: int
    named_class: int
    """An escape naming many characters, such as `\\d`, or a POSIX class."""


# As measured with the `regex` engine, which ignores case by testing each case form of the text's character: up to four.
_MEMBER_COMPARISONS = _MemberComparisons(character=1, range=6, named_class=14)
_MEMBER_COMPARISONS_IGNORING_CASE = _MemberComparisons(character=4, range=8, named_class=30)
_IGNORE_CASE_FLAG = "i"

_CLASS_ESCAPE = re.compile(r"\\[dDsSwW]")
_POSITION_ESCAPE = re.compile(r"\\[AbBZz]")
"""An escape that matches a position of the text and no character."""
# One escape with the digits or the name it is written with, so that `\u4e00` reads as one character.
_ESCAPE = re.compile(r"\\(?:x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|N\{[^}]*\}|[0-7]{1,3}|.)", re.DOTALL)
_COUNT_FROM_NONE = re.compile(r"\{\s*,\s*[0-9]*\s*\}")
"""A count with no lower bound, such as `{,3}`."""
_LOOK_AROUND = re.compile(r"\(\?<?[=!]")


def _character_end(*, pattern: str, start: int) -> int:
    """The index just past the character or the escape written at `start`."""
    escape = _ESCAPE.match(pattern, start)
    return start + 1 if escape is None else escape.end()


def _class_comparisons(*, pattern: str, start: int, end: int, member: _MemberComparisons) -> int:
    """The comparisons that testing one character against the class written from `start` to `end` takes: the engine goes
    through its members in turn, a repeated one again. A negated class counts one more.
    """
    is_negated = pattern.startswith("^", start + 1)
    comparisons = member.character if is_negated else 0
    index = start + (2 if is_negated else 1)
    last = end - 1
    while index < last:
        posix_class_end = _posix_class_end(pattern=pattern, start=index)
        if posix_class_end is not None:
            comparisons += member.named_class
            index = posix_class_end
            continue
        member_end = _character_end(pattern=pattern, start=index)
        if _CLASS_ESCAPE.match(pattern, index):
            comparisons += member.named_class
        elif pattern.startswith("-", member_end) and member_end + 1 < last:
            comparisons += member.range
            member_end = _character_end(pattern=pattern, start=member_end + 1)
        else:
            comparisons += member.character
        index = member_end
    return comparisons


_ESCAPED_CONTROL_CHARACTERS = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def _character_named(*, written: str) -> str:
    r"""The character that a character or an escape written in a pattern stands for, so that `a` and `\x61` read as one."""
    if len(written) == 1:
        return written
    kind = written[1]
    if kind in "xuU" and len(written) > 2:
        return chr(int(written.lstrip("\\xuU"), 16))
    if kind == "N" and len(written) > 2:
        return unicodedata.lookup(written[3:-1])
    if kind in string.octdigits:
        return chr(int(written[1:], 8))
    return _ESCAPED_CONTROL_CHARACTERS.get(kind, kind)


def _only_member(*, pattern: str, start: int, end: int) -> str | None:
    """The one character of the class written from `start` to `end`, as `[a]` and `[a-a]` hold, which the engine reads as that
    character, or `None` for any other class.
    """
    last = end - 1
    if pattern.startswith("^", start + 1) or _CLASS_ESCAPE.match(pattern, start + 1):
        return None
    member_end = _character_end(pattern=pattern, start=start + 1)
    member = pattern[start + 1 : member_end]
    if member_end == last:
        return _character_named(written=member)
    if pattern.startswith("-", member_end) and _character_end(pattern=pattern, start=member_end + 1) == last:
        named = _character_named(written=member)
        return named if named == _character_named(written=pattern[member_end + 1 : last]) else None
    return None


_SEARCH_ENGINE: Any = importlib.import_module("regex._regex")
"""The compiled part of the `regex` engine, which holds the case forms it searches with: those of its own Unicode version, more
than Python's `str` methods tell, such as `İ` beside `i`."""


def _key_ignoring_case(*, character: str) -> str:
    """The same key for all the characters the engine may take for one another where a pattern ignores case.

    The engine takes `i` for `I` and for `İ`, but not `I` for `İ`: characters it relates through another share a key too, since
    a text holding that other matches them all.
    """
    forms = {character}
    pending = [character]
    while pending:
        for code_point in _SEARCH_ENGINE.get_all_cases(regex.IGNORECASE | regex.UNICODE, ord(pending.pop())):
            form = chr(code_point)
            if form not in forms:
                forms.add(form)
                pending.append(form)
    return min(forms)


_RUN_PREPARATIONS_PER_COMPARISON = 50
"""How much of a run's squared length, times how often the run repeats itself, takes the time of one comparison: what the engine
works out once about a run before it searches for it. A run that hardly repeats itself adds next to nothing."""


def _most_repeats(*, characters: Sequence[str]) -> int:
    """How many times over a run of characters repeats one part of it without a break, at most: `aaaa` does four times, `xababab`
    three and `abcd` once.

    A part repeated twice or more covers two characters as far apart as it is long, both at multiples of that length, so only
    those are compared before a repetition is followed both ways. No length is tried that could not beat the most found, so
    the time stays far below the square of the run's length.
    """
    nb_characters = len(characters)
    most = 1
    length = 1
    while nb_characters // length > most:
        index = 0
        while index + length < nb_characters:
            start = index
            while start > 0 and characters[start - 1] == characters[start - 1 + length]:
                start -= 1
            end = index
            while end + length < nb_characters and characters[end] == characters[end + length]:
                end += 1
            most = max(most, (end - start) // length + 1)
            index = max(index, end - end % length) + length
        length += 1
    return most


class _LiteralRun:
    """The characters of a pattern that follow one another, which the engine joins into one text and searches for as such.

    Where a run repeats itself, as `aaaa` does, a text holding the same repetition matches a part of it from each of its
    characters, so the engine compares that many characters there, in one step.
    """

    def __init__(self, *, member: _MemberComparisons) -> None:
        self._member = member
        self._is_case_ignored = member is _MEMBER_COMPARISONS_IGNORING_CASE
        self._characters: list[str] = []
        self.preparation_comparisons = 0
        """What the engine works out about the runs ended so far before it searches for them, once for a pattern."""

    def add(self, *, character: str) -> None:
        self._characters.append(_key_ignoring_case(character=character) if self._is_case_ignored else character)

    def end(self) -> int:
        """End the run: the comparisons one character of a text may take where the run repeats itself, or 0 when it does not."""
        characters, self._characters = self._characters, []
        repeats = _most_repeats(characters=characters)
        if repeats == 1:
            return 0
        comparisons = repeats * self._member.character
        self.preparation_comparisons += len(characters) ** 2 * comparisons // _RUN_PREPARATIONS_PER_COMPARISON
        return comparisons


class _Opening:
    """What a match of a part of a pattern may start with, which the engine gathers into one class: the different characters,
    and the comparisons of the classes.
    """

    def __init__(self) -> None:
        self.characters: set[str] = set()
        self.class_comparisons = 0

    def add(self, *, other: "_Opening") -> None:
        # The larger set is the one kept, so that nested groups do not copy it at each level.
        smaller, larger = sorted((self.characters, other.characters), key=len)
        larger.update(smaller)
        self.characters = larger
        self.class_comparisons += other.class_comparisons


class _OpenGroup:
    """What the group being read holds so far, in comparisons: its ended branches that the engine may join into one class,
    together, the widest of its other branches, the two widest places of the branch being read, and what a match of the
    group may start with, all its branches together.
    """

    def __init__(self, *, is_verbose: bool, is_look_around: bool = False) -> None:
        self.is_verbose = is_verbose
        self.opening = _Opening()
        self.may_be_empty = is_look_around
        self._joined_branches = 0
        self._widest_apart = 0
        self._start_branch()

    def _start_branch(self) -> None:
        self._widest_place = 0
        self._next_widest_place = 0
        self._nb_places = 0
        self._holds_count = False
        self._is_at_opening = True
        self._was_at_opening = False

    def _add_widest(self, *, comparisons: int) -> None:
        _, self._next_widest_place, self._widest_place = sorted((self._widest_place, self._next_widest_place, comparisons))

    def add_position(self, *, comparisons: int) -> None:
        """Read an anchor or an escape that matches no character, so that what follows it may still start a match."""
        self._nb_places += 1
        self._add_widest(comparisons=comparisons)
        self._was_at_opening = False

    def add_character(self, *, character: str, comparisons: int) -> None:
        """Read one character of the branch, as the pattern writes it."""
        self._nb_places += 1
        self._add_widest(comparisons=comparisons)
        if self._is_at_opening:
            self.opening.characters.add(character)
        self._was_at_opening, self._is_at_opening = self._is_at_opening, False

    def add_run(self, *, run: _LiteralRun) -> None:
        """Read the end of a run of characters, each of them read as a place of its own already."""
        self._add_widest(comparisons=run.end())

    def add_class(self, *, comparisons: int) -> None:
        """Read one class of the branch, or an escape naming one."""
        self._nb_places += 1
        self._add_widest(comparisons=comparisons)
        if self._is_at_opening:
            self.opening.class_comparisons += comparisons
        self._was_at_opening, self._is_at_opening = self._is_at_opening, False

    def add_group(self, *, group: "_OpenGroup") -> None:
        """Read a group of the branch, which may hold nothing, so it is no sign that the branch holds more than one place."""
        self._add_widest(comparisons=group.end())
        if self._is_at_opening:
            self.opening.add(other=group.opening)
        self._was_at_opening = self._is_at_opening
        self._is_at_opening = self._is_at_opening and group.may_be_empty

    def add_repeat(self, *, may_be_none: bool, is_count: bool = False) -> None:
        """Read a repeat, which may leave out what it repeats: what follows may then start a match too, and the engine drops
        what a count of none repeats, which may leave one place in the branch.
        """
        if may_be_none:
            self._holds_count = self._holds_count or is_count
            self._is_at_opening = self._is_at_opening or self._was_at_opening
        self._was_at_opening = False

    def end_branch(self) -> None:
        comparisons = self._widest_place + self._next_widest_place
        if self._nb_places > 1 and not self._holds_count:
            self._widest_apart = max(self._widest_apart, comparisons)
        else:
            self._joined_branches += comparisons
        self.may_be_empty = self.may_be_empty or self._is_at_opening
        self._start_branch()

    def end(self) -> int:
        """End the group: the comparisons one character may take in it."""
        self.end_branch()
        return max(self._joined_branches, self._widest_apart)


class PatternComparisons(NamedTuple):
    """The comparisons of one character with another that the `regex` engine makes to search a text for a pattern."""

    per_character: int
    """About how many one character of the text may take between two looks at the clock."""
    preparation: int
    """About how many the engine makes before it looks at the clock, whatever the text: what it works out once about the runs
    of characters it searches for."""

    def for_text(self, *, text: str) -> int:
        return len(text) * self.per_character + self.preparation


def _read_test_comparisons(*, pattern: str, member: _MemberComparisons) -> tuple[PatternComparisons, bool]:
    """The comparisons `pattern_test_comparisons` counts, each kind of member taking what `member` says, and whether a group
    of the pattern turns the `i` flag on.

    A run of characters goes on into a group, out of its last branch and past a comment or a repeat, since the engine may join
    what is on either side of them, as it does around `(?:){2}`, and ends at a class, an anchor or the end of any other branch.
    """
    is_case_ignored = False
    run = _LiteralRun(member=member)
    groups = [_OpenGroup(is_verbose=False)]
    index = 0
    while index < len(pattern):
        character = pattern[index]
        group = groups[-1]
        if pattern.startswith("(?#", index):
            index = _inline_comment_end(pattern=pattern, start=index)
        elif character == "(":
            is_verbose_inside, is_set_for_the_pattern = _verbose_inside_group(pattern=pattern, start=index, is_verbose=group.is_verbose)
            if is_set_for_the_pattern:
                for open_group in groups:
                    open_group.is_verbose = True
            flags_match = _INLINE_FLAGS.match(pattern, index)
            is_case_ignored = is_case_ignored or (flags_match is not None and _IGNORE_CASE_FLAG in flags_match.group(1))
            if flags_match is not None and flags_match.group(3) == ")":
                index = flags_match.end()
                continue
            is_look_around = _LOOK_AROUND.match(pattern, index) is not None
            groups.append(_OpenGroup(is_verbose=is_verbose_inside, is_look_around=is_look_around))
            index = _group_body_start(pattern=pattern, start=index)
        elif character == ")" and len(groups) > 1:
            groups.pop()
            groups[-1].add_group(group=group)
            index += 1
        elif character == "|":
            group.add_run(run=run)
            group.end_branch()
            index += 1
        elif group.is_verbose and (character == "#" or character.isspace()):
            index = _next_character(pattern=pattern, start=index, is_verbose=True)
        elif character == "[":
            class_end = _class_end(pattern=pattern, start=index)
            only_member = _only_member(pattern=pattern, start=index, end=class_end)
            if only_member is None:
                group.add_run(run=run)
            else:
                run.add(character=only_member)
            group.add_class(comparisons=_class_comparisons(pattern=pattern, start=index, end=class_end, member=member))
            index = class_end
        elif _CLASS_ESCAPE.match(pattern, index):
            group.add_run(run=run)
            group.add_class(comparisons=member.named_class)
            index += 2
        elif character in "^$" or _POSITION_ESCAPE.match(pattern, index):
            group.add_run(run=run)
            group.add_position(comparisons=member.character)
            index = _character_end(pattern=pattern, start=index)
        elif character in "*+?":
            group.add_repeat(may_be_none=character != "+")
            index += 1
        elif character == "{" and (count := _count_at(pattern=pattern, start=index, is_verbose=group.is_verbose)) is not None:
            digits, _, index = count
            group.add_repeat(may_be_none=not digits.strip("0"), is_count=True)
        elif character == "{" and (count_from_none := _COUNT_FROM_NONE.match(pattern, index)) is not None:
            group.add_repeat(may_be_none=True, is_count=True)
            index = count_from_none.end()
        elif character == "{" and (constraint_end := _dropped_fuzzy_constraint_end(pattern=pattern, start=index, is_verbose=group.is_verbose)):
            # A constraint the engine drops, no part of the pattern.
            index = constraint_end
        else:
            character_end = _character_end(pattern=pattern, start=index)
            written = pattern[index:character_end]
            if character == ".":
                group.add_run(run=run)
            else:
                run.add(character=_character_named(written=written))
            group.add_character(character=written, comparisons=member.character)
            index = character_end
    groups[0].add_run(run=run)
    comparisons = groups[0].end()
    opening = groups[0].opening
    per_character = max(comparisons, len(opening.characters) * member.character + opening.class_comparisons, 1)
    return PatternComparisons(per_character=per_character, preparation=run.preparation_comparisons), is_case_ignored


def pattern_test_comparisons(*, pattern: str) -> PatternComparisons:
    """About how many comparisons one character of a text may take between two looks at the clock when it is searched for a
    pattern that compiles, a comparison with one listed character being the unit, and how many the engine makes beforehand.

    The `regex` engine tests a character against the members of a class one by one, and one step of a search may scan the
    whole text, once for what a repeat holds and once for what follows it. So the time a search takes past its limit follows
    this number and the length of the text. A class counts its members, and any other place one character. The two widest
    places of a sequence count together, and so do the branches of an alternation that may hold one place, which the engine
    joins into one class; of its other branches, the widest counts, even where the engine joins what follows a start they
    share, since it then tests one character at a step. The engine also looks for the next place where a match may start by
    scanning the text for all that the pattern may start with, joined into one class, so this counts too when it is wider.

    A run of characters is searched for as one text, compared from its start or its end at each character of the text, so a
    run that repeats itself, such as `aaaa`, counts as a place as wide as it repeats (`_LiteralRun`). Before its first search
    the engine also works out how far it may move past such a run, in a time that follows the run and not the text.

    A pattern ignoring case anywhere counts the case forms tested. Read lexically, as `_expanded_size` reads a pattern.
    """
    comparisons, is_case_ignored = _read_test_comparisons(pattern=pattern, member=_MEMBER_COMPARISONS)
    if is_case_ignored:
        comparisons, _ = _read_test_comparisons(pattern=pattern, member=_MEMBER_COMPARISONS_IGNORING_CASE)
    return comparisons


class PatternCompileTally:
    """The different patterns one piece of work compiled, such as one method load, and what they hold written out together, stated
    to the work policy before each new one is compiled. Shared by the threads of the work.
    """

    def __init__(self) -> None:
        self._patterns: set[str] = set()
        self._characters = 0
        self._lock = threading.Lock()

    def before_compile(self, *, pattern: str, characters: int) -> None:
        """Ask whether a pattern may be compiled beside those the work compiled. One it already compiled asks nothing more.

        Raises:
            WorkRefusedError: The work policy refuses it, which is then not counted.
        """
        with self._lock:
            if pattern in self._patterns:
                return
            total = self._characters + characters
            check_work(place=WorkPlace.PATTERN_COMPILE, amounts={WorkMeasure.ITEMS: len(self._patterns) + 1, WorkMeasure.CHARACTERS: total})
            self._patterns.add(pattern)
            self._characters = total


_scoped_pattern_compile_tally: ContextVar[PatternCompileTally | None] = ContextVar("scoped_pattern_compile_tally", default=None)


@contextmanager
def adding_up_pattern_compiles() -> Generator[None, None, None]:
    """State the patterns compiled inside the block to the work policy as one total. A block inside another adds to its total."""
    if _scoped_pattern_compile_tally.get() is not None:
        yield
        return
    token = _scoped_pattern_compile_tally.set(PatternCompileTally())
    try:
        yield
    finally:
        _scoped_pattern_compile_tally.reset(token)


def _ask_to_compile(*, pattern: str, characters: int) -> None:
    """Ask the work policy whether the `regex` engine may compile a pattern: beside the others of the block that adds them up
    (`adding_up_pattern_compiles`), or alone where none does.

    Raises:
        WorkRefusedError: The work policy refuses it.
    """
    tally = _scoped_pattern_compile_tally.get() or PatternCompileTally()
    tally.before_compile(pattern=pattern, characters=characters)


# ---- Compile caches -----------------------------------------------------------------------------------------------------
#
# A pattern is compiled once to judge it and once more to search values with it, and both are kept for the next method
# that states the same pattern. Each cache is bounded by the size of what it keeps, not only by how many entries: a
# compiled pattern holds memory in proportion to its length and to its counted repetitions, so a cache bounded by its
# entries alone would keep as much as its largest patterns hold for the life of the process. Neither compile goes through
# the engines' own caches (`re`'s and `regex`'s), which are bounded by entries alone.

_COMPILED_PATTERN_CACHE_ENTRIES = 1024
_COMPILED_PATTERN_CACHE_BYTES = 64 * 1024 * 1024
"""The most the compiled patterns kept for searches hold together, each charged the size the `regex` engine states for it and
the size of its source text, which the cache keeps as its key."""

_COMPILE_VERDICT_CACHE_ENTRIES = 1024
_COMPILE_VERDICT_CACHE_CHARACTERS = 1024 * 1024
"""The most characters the patterns whose compile verdicts are kept hold together."""

_STANDARD_LIBRARY_COMPILER: Any = importlib.import_module("re._compiler")
"""The compiler `re.compile` calls, called directly so a pattern judged here never enters the `re` module's cache."""

_STANDARD_LIBRARY_PARSER: Any = importlib.import_module("re._parser")
"""The parser `re.compile` calls, whose syntax tree the compiler takes in place of a pattern."""

_STANDARD_LIBRARY_CLASS: Any = importlib.import_module("re._constants").IN
"""What marks a character class in the syntax tree."""

_STANDARD_LIBRARY_ANY_CHARACTER: Any = (importlib.import_module("re._constants").ANY, None)
"""The syntax tree's node for `.`, which matches one character as a character class does."""


class _CacheMiss:
    """What a `_SizedCache` lookup returns for a key it does not hold, which a cached `None` cannot be confused with."""


_CACHE_MISS = _CacheMiss()

_CachedValue = TypeVar("_CachedValue")


class _SizedCache(Generic[_CachedValue]):
    """A least-recently-used cache bounded by the number of its entries and by their total size, each entry's size stated
    when it is stored. An entry larger than the whole bound is not kept. Safe to share between threads, as the method-load
    pool's threads share these caches.
    """

    def __init__(self, *, max_entries: int, max_size: int) -> None:
        self._entries: OrderedDict[str, tuple[_CachedValue, int]] = OrderedDict()
        self._max_entries = max_entries
        self._max_size = max_size
        self._size = 0
        self._lock = threading.Lock()

    def get(self, *, key: str) -> _CachedValue | _CacheMiss:
        """The value kept for `key`, marked as the most recently used, or `_CACHE_MISS`."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return _CACHE_MISS
            self._entries.move_to_end(key)
            return entry[0]

    def put(self, *, key: str, value: _CachedValue, size: int) -> None:
        """Keep `value` for `key`, dropping the least recently used entries until both bounds hold, unless it alone passes them."""
        if size > self._max_size:
            return
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._size -= previous[1]
            self._entries[key] = (value, size)
            self._size += size
            while len(self._entries) > self._max_entries or self._size > self._max_size:
                _, (_, dropped_size) = self._entries.popitem(last=False)
                self._size -= dropped_size

    @property
    def size(self) -> int:
        """The total size of the entries kept."""
        return self._size

    def __len__(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        """Drop every entry."""
        with self._lock:
            self._entries.clear()
            self._size = 0


class _CompileVerdict(NamedTuple):
    """Why a pattern does not compile, or `None` when it does, with what the work policy is asked about it."""

    error: str | None
    compile_characters: int | None
    """The pattern's `pattern_compile_characters`, or `None` when it is refused before the `regex` engine compiles it."""
    test_comparisons: PatternComparisons | None
    """The pattern's `pattern_test_comparisons`, or `None` when the pattern does not compile."""


_COMPILE_VERDICTS: _SizedCache[_CompileVerdict] = _SizedCache(max_entries=_COMPILE_VERDICT_CACHE_ENTRIES, max_size=_COMPILE_VERDICT_CACHE_CHARACTERS)
_COMPILED_PATTERNS: "_SizedCache[regex.Pattern[str]]" = _SizedCache(
    max_entries=_COMPILED_PATTERN_CACHE_ENTRIES, max_size=_COMPILED_PATTERN_CACHE_BYTES
)


def _standard_library_compile(*, pattern: str) -> None:
    """Compile a pattern with Python's `re` to judge it alone, its character classes parsed but not compiled.

    Compiling a class that ignores case walks every character of its ranges, so a pattern of many wide ranges takes seconds
    where parsing it takes under a millisecond. The parser alone judges what a class holds, and the compiler refuses only
    what surrounds one, such as a look-behind of no fixed width, so each parsed class gives way to a `.`, of the same width.

    Raises:
        re.error: The pattern does not compile.
    """
    syntax_tree = _STANDARD_LIBRARY_PARSER.parse(pattern, 0)
    pending: list[Any] = [syntax_tree]
    while pending:
        parsed: Any = pending.pop()
        if isinstance(parsed, _STANDARD_LIBRARY_PARSER.SubPattern):
            parsed.data = [_STANDARD_LIBRARY_ANY_CHARACTER if node[0] is _STANDARD_LIBRARY_CLASS else node for node in parsed.data]
            pending.extend(node[1] for node in parsed.data)
        elif isinstance(parsed, (list, tuple)):
            pending.extend(cast("Sequence[Any]", parsed))
    _STANDARD_LIBRARY_COMPILER.compile(syntax_tree, 0)


def _error_before_compile(*, pattern: str) -> str | None:
    """Why a pattern is refused before the `regex` engine compiles it, or `None` when that engine is the one left to judge it."""
    try:
        _standard_library_compile(pattern=pattern)
    except re.error as exc:
        return str(exc)
    if pattern_expanded_positions(pattern=pattern) > MAX_PATTERN_EXPANDED_POSITIONS:
        return (
            f"its counted repetitions write out past {MAX_PATTERN_EXPANDED_POSITIONS} positions, each character class counting "
            "the characters it is written with, which no pattern a value is checked against needs: lower the counts"
        )
    return None


def _engine_compile_error(*, pattern: str) -> str | None:
    """Why the `regex` engine does not compile a pattern the work policy let through, or `None` when it does."""
    try:
        regex.compile(pattern, cache_pattern=False)
    except regex.error as exc:
        return str(exc)
    return None


def pattern_compile_error(*, pattern: str) -> str | None:
    """Why a `pattern` does not compile, or `None` when it does.

    The pattern is compiled with Python's `re`, which reads the interoperable subset of ECMA-262 the standard has authors
    keep to alike, then with the `regex` engine that searches it (`search_pattern`), and a pattern either refuses is
    refused. A pattern written with more than `MAX_PATTERN_SOURCE_CHARACTERS` characters is refused before either engine
    reads it, and is not kept, and one whose counted repetitions write out past `MAX_PATTERN_EXPANDED_POSITIONS` is refused
    before the `regex` engine compiles it. The verdict is kept for the next site stating the same pattern, within a bound
    on the characters the kept patterns hold.

    The work policy is asked before that engine compiles the pattern, about what it writes out (`pattern_compile_characters`),
    and asked the same when the verdict is kept, so that its answer never depends on what the process compiled before. Every
    judgment that searches a pattern calls this first, so none is compiled for a search (`_compiled_pattern`) without it.

    Raises:
        WorkRefusedError: The work policy refuses to compile the pattern, whose verdict is then not known.
    """
    if len(pattern) > MAX_PATTERN_SOURCE_CHARACTERS:
        return f"it is written with {len(pattern)} characters, past the {MAX_PATTERN_SOURCE_CHARACTERS} a pattern may hold: shorten it"
    cached = _COMPILE_VERDICTS.get(key=pattern)
    if not isinstance(cached, _CacheMiss):
        if cached.compile_characters is not None:
            _ask_to_compile(pattern=pattern, characters=cached.compile_characters)
        return cached.error
    error = _error_before_compile(pattern=pattern)
    compile_characters: int | None = None
    if error is None:
        compile_characters = pattern_compile_characters(pattern=pattern)
        _ask_to_compile(pattern=pattern, characters=compile_characters)
        error = _engine_compile_error(pattern=pattern)
    test_comparisons = pattern_test_comparisons(pattern=pattern) if error is None else None
    verdict = _CompileVerdict(error=error, compile_characters=compile_characters, test_comparisons=test_comparisons)
    _COMPILE_VERDICTS.put(key=pattern, value=verdict, size=len(pattern))
    return error


def _kept_test_comparisons(*, pattern: str) -> PatternComparisons:
    """The `pattern_test_comparisons` of a pattern judged to compile (`pattern_compile_error`), kept with that verdict, so it is
    worked out for the pattern and not for each text searched.
    """
    cached = _COMPILE_VERDICTS.get(key=pattern)
    if isinstance(cached, _CacheMiss) or cached.test_comparisons is None:
        return pattern_test_comparisons(pattern=pattern)
    return cached.test_comparisons


def _compiled_pattern(*, pattern: str) -> "regex.Pattern[str]":
    """A pattern judged to compile (`pattern_compile_error`) compiled by the `regex` engine, kept for the next search within a
    bound on the bytes the kept patterns hold, so a pattern searched in many values is compiled once.
    """
    cached = _COMPILED_PATTERNS.get(key=pattern)
    if not isinstance(cached, _CacheMiss):
        return cached
    compiled = regex.compile(pattern, cache_pattern=False)
    _COMPILED_PATTERNS.put(key=pattern, value=compiled, size=sys.getsizeof(compiled) + sys.getsizeof(pattern))
    return compiled


def search_pattern(*, text: str, pattern: str, budget: PatternSearchBudget | None = None) -> bool | None:
    """Whether a text matches a compiling pattern anywhere, as JSON Schema's `pattern` does (an anchored pattern matches the
    whole text), or `None` when the search was stopped undecided.

    The search is charged to `budget` and to every budget of the blocks it runs in (`charging_pattern_searches_to`), and
    stopped at `PATTERN_SEARCH_TIMEOUT_SECONDS` or at what is left of any of them, whichever comes first; it is not made
    at all once one of them is spent. A search one of them already decided is answered without searching again.

    A search that ends is charged the processor time of its thread: the engine lets other threads run while it searches,
    and the wait to go on after it is no part of the search. A search that was stopped is charged all the time it had.
    """
    budgets = _budgets_in_effect(budget=budget)
    for charged in budgets:
        decided = charged.decided(pattern=pattern, text=text)
        if decided is not None:
            return decided
    timeout = PATTERN_SEARCH_TIMEOUT_SECONDS
    for charged in budgets:
        remaining = charged.remaining
        if remaining <= 0:
            return None
        timeout = min(timeout, remaining)
    compiled = _compiled_pattern(pattern=pattern)
    started = monotonic()
    started_processor_time = thread_time()
    matches: bool | None = None
    try:
        # The engine's timeout counts the whole process's processor time, so work in other threads can stop a search
        # before its own time has passed. A search stopped early is made again for the time left, so a value is refused
        # only once its search has had the time its limit gives, and a budget that capped the search is then spent.
        time_left = timeout
        while True:
            try:
                # The stubs type `timeout` with a `_typeshed` alias newer than the one pyright bundles, read as unknown.
                matches = compiled.search(text, timeout=time_left) is not None  # pyright: ignore[reportUnknownMemberType]
                break
            except TimeoutError:
                time_left = timeout - (monotonic() - started)
                if time_left <= 0:
                    break
    finally:
        elapsed = monotonic() - started if matches is None else thread_time() - started_processor_time
        for charged in budgets:
            charged.charge(seconds=elapsed)
    if matches is not None:
        for charged in budgets:
            charged.remember(pattern=pattern, text=text, matches=matches)
    return matches


def pattern_search_overruns(*, value: Any, facts: Mapping[str, Any]) -> bool:
    """Whether searching a text for the site's compiling `pattern` passes the time limit, which only a pattern that
    backtracks catastrophically does. A text the work policy refuses to search is not searched, so it passes no limit.
    """
    pattern = facts.get(ContractFactKey.PATTERN)
    return (
        isinstance(value, str)
        and isinstance(pattern, str)
        and pattern_compile_error(pattern=pattern) is None
        and _search_refusal(text=value, pattern=pattern, budget=None) is None
        and search_pattern(text=value, pattern=pattern) is None
    )


# ---- Shapes -------------------------------------------------------------------------------------------------------------


def is_plain_number(*, value: Any) -> bool:
    """Whether a value is a number as a bound or an example holds one: an int or a float, never a boolean."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def malformed_fact_message(*, key: ContractFactKey, value: Any) -> str | None:
    """Why a fact's own value breaks the rules for its key, whatever site carries it, or `None` when it does not.

    Raises:
        WorkRefusedError: The work policy refuses to compile a `pattern`. It is no `ValueError`, so a blueprint's validator lets it
            through and the method is refused with it, in the policy's words.
    """
    match key:
        case ContractFactKey.MINIMUM | ContractFactKey.MAXIMUM | ContractFactKey.EXCLUSIVE_MINIMUM | ContractFactKey.EXCLUSIVE_MAXIMUM:
            if not is_plain_number(value=value) or not math.isfinite(value):
                return f"'{key}' must be a finite number, got {shown_value(value=value)}"
        case ContractFactKey.MIN_LENGTH | ContractFactKey.MAX_LENGTH:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                return f"'{key}' must be an integer of at least 0, got {shown_value(value=value)}"
        case ContractFactKey.PATTERN:
            if not isinstance(value, str):
                return f"'pattern' must be a string, got {shown_value(value=value)}"
            compile_error = pattern_compile_error(pattern=value)
            if compile_error is not None:
                return f"'pattern' does not compile as a regular expression: {compile_error}"
        case ContractFactKey.FORMAT:
            if not isinstance(value, str) or value not in set(ValueFormat):
                return f"'format' must be one of {', '.join(ValueFormat)}, got {shown_value(value=value)}"
        case ContractFactKey.UNIT:
            if not isinstance(value, str) or not is_unit_identifier(unit=value):
                return (
                    f"'unit' must be a unit identifier: three uppercase letters naming a currency, 'percent', or one of "
                    f"{', '.join(sorted(UNITS_OF_MEASURE))}; got {shown_value(value=value)}"
                )
        case ContractFactKey.AGGREGATE:
            if not isinstance(value, str) or value not in set(AggregateWord):
                return f"'aggregate' must be one of {', '.join(AggregateWord)}, got {shown_value(value=value)}"
        case ContractFactKey.EXAMPLES:
            if not isinstance(value, list) or not value:
                return f"'examples' must be a non-empty array, got {shown_value(value=value)}"
    return None


# ---- Judgments ----------------------------------------------------------------------------------------------------------


class ContractFactFinding(NamedTuple):
    """One fault of a site's contract facts: the key at fault, why, and a sentence naming it."""

    fact: str
    reason: ContractFactReason
    message: str


def contradiction_findings(*, facts: Mapping[str, Any], is_integer: bool) -> list[ContractFactFinding]:
    """The facts of one site that contradict each other, judged without its value class: two lower or two upper bounds,
    a range that holds no value of the site, and a minimum length above the maximum one.

    `is_integer` is whether the site holds integers, for which an exclusive range between two neighbours is empty.
    """
    findings: list[ContractFactFinding] = []
    minimum = facts.get(ContractFactKey.MINIMUM)
    exclusive_minimum = facts.get(ContractFactKey.EXCLUSIVE_MINIMUM)
    maximum = facts.get(ContractFactKey.MAXIMUM)
    exclusive_maximum = facts.get(ContractFactKey.EXCLUSIVE_MAXIMUM)
    if minimum is not None and exclusive_minimum is not None:
        findings.append(
            ContractFactFinding(
                ContractFactKey.EXCLUSIVE_MINIMUM, ContractFactReason.CONTRADICTORY, "'minimum' and 'exclusive_minimum' cannot both be set"
            )
        )
    if maximum is not None and exclusive_maximum is not None:
        findings.append(
            ContractFactFinding(
                ContractFactKey.EXCLUSIVE_MAXIMUM, ContractFactReason.CONTRADICTORY, "'maximum' and 'exclusive_maximum' cannot both be set"
            )
        )
    if not findings and _range_is_empty(
        minimum=minimum, exclusive_minimum=exclusive_minimum, maximum=maximum, exclusive_maximum=exclusive_maximum, is_integer=is_integer
    ):
        upper_key = ContractFactKey.MAXIMUM if maximum is not None else ContractFactKey.EXCLUSIVE_MAXIMUM
        findings.append(
            ContractFactFinding(upper_key, ContractFactReason.CONTRADICTORY, "the bounds leave no value the site may hold: the range is empty")
        )
    min_length = facts.get(ContractFactKey.MIN_LENGTH)
    max_length = facts.get(ContractFactKey.MAX_LENGTH)
    if min_length is not None and max_length is not None and min_length > max_length:
        findings.append(
            ContractFactFinding(
                ContractFactKey.MIN_LENGTH,
                ContractFactReason.CONTRADICTORY,
                f"'min_length' ({min_length}) exceeds 'max_length' ({max_length})",
            )
        )
    return findings


def _range_is_empty(
    *,
    minimum: float | None,
    exclusive_minimum: float | None,
    maximum: float | None,
    exclusive_maximum: float | None,
    is_integer: bool,
) -> bool:
    lower = minimum if minimum is not None else exclusive_minimum
    upper = maximum if maximum is not None else exclusive_maximum
    if lower is None or upper is None:
        return False
    if is_integer:
        lowest = math.floor(exclusive_minimum) + 1 if minimum is None and exclusive_minimum is not None else math.ceil(lower)
        highest = math.ceil(exclusive_maximum) - 1 if maximum is None and exclusive_maximum is not None else math.floor(upper)
        return lowest > highest
    if lower > upper:
        return True
    return lower == upper and (minimum is None or maximum is None)


def applicability_findings(
    *,
    facts: Mapping[str, Any],
    value_class: ValueClass | None,
    is_slot: bool,
    has_choices: bool,
) -> list[ContractFactFinding]:
    """The facts of a site that do not apply to its value class, and the choices a slot may not carry.

    On an input slot whose concept holds no plain value, every fact and `choices` are refused as `not_value_slot`; on any
    other site, a key whose value classes exclude the site's as `inapplicable`. `aggregate` never applies to a slot, and
    `choices` only to a text-valued slot.
    """
    findings: list[ContractFactFinding] = []
    if is_slot and value_class is None:
        for key in [*facts, *([CHOICES_KEY] if has_choices else [])]:
            findings.append(
                ContractFactFinding(
                    key,
                    ContractFactReason.NOT_VALUE_SLOT,
                    f"'{key}' is not allowed on an input slot whose concept holds no plain value (text, number, date or time): "
                    "the fields of a structure carry such facts themselves",
                )
            )
        return findings
    for key_name in facts:
        key = ContractFactKey(key_name)
        if is_slot and key is ContractFactKey.AGGREGATE:
            findings.append(
                ContractFactFinding(
                    key,
                    ContractFactReason.INAPPLICABLE,
                    "'aggregate' is not allowed on an input slot, which holds one value, never a column of records",
                )
            )
            continue
        if value_class is None or value_class not in key.applicable_classes:
            applicable = " or ".join(f"{applicable_class}-valued" for applicable_class in sorted(key.applicable_classes))
            held = f"{value_class}-valued" if value_class is not None else "of no value class"
            findings.append(
                ContractFactFinding(key, ContractFactReason.INAPPLICABLE, f"'{key}' applies to a {applicable} site, and this site is {held}")
            )
    if is_slot and has_choices:
        if value_class is not ValueClass.TEXT:
            findings.append(
                ContractFactFinding(CHOICES_KEY, ContractFactReason.INAPPLICABLE, "'choices' is allowed on a text-valued input slot only")
            )
        else:
            # The options already decide every value the slot holds, so a text constraint beside them says nothing a value
            # could break, or contradicts an option.
            for key_name in facts:
                key = ContractFactKey(key_name)
                if key in TEXT_CONSTRAINT_KEYS or key is ContractFactKey.EXAMPLES:
                    findings.append(
                        ContractFactFinding(
                            key, ContractFactReason.INAPPLICABLE, f"'{key}' is not allowed beside 'choices': the options list every value"
                        )
                    )
    return findings


def value_type_message(*, value: Any, site_type: FactSiteType) -> str | None:
    """Why a value (an example, a default) is not a value of the site's type, or `None` when it is."""
    match site_type:
        case FactSiteType.TEXT:
            valid = isinstance(value, str)
        case FactSiteType.INTEGER:
            valid = isinstance(value, int) and not isinstance(value, bool)
        case FactSiteType.NUMBER:
            valid = is_plain_number(value=value)
        case FactSiteType.DATE:
            valid = isinstance(value, date) and not isinstance(value, datetime)
        case FactSiteType.DATETIME:
            valid = isinstance(value, datetime)
        case FactSiteType.DATE_OR_DATETIME:
            valid = isinstance(value, date)
        case FactSiteType.TIME:
            valid = isinstance(value, time)
    if valid:
        return None
    return f"{shown_value(value=value)} is not a value of a {str(site_type).replace('_', ' ')} site"


class ConstraintBreak(NamedTuple):
    """The first constraint of a site a value breaks: its key, the sentence naming the break, whether the value broke its
    `pattern` only because the search was stopped undecided, and the work policy's refusal when it refused that search.
    """

    key: str
    message: str
    is_unchecked: bool = False
    work_refusal: WorkRefusedError | None = None


def find_constraint_break(*, value: Any, facts: Mapping[str, Any], pattern_budget: PatternSearchBudget | None) -> ConstraintBreak | None:
    """The first constraint of a site a value breaks, in the standard's order, or `None` when it breaks none.

    Each check reads its own key alone, so the first break found is also the first constraint the value breaks on its
    own, the one a refusal names. The `pattern` is searched once. A caller wanting the sentence alone asks
    `constraint_break_message`.
    """
    shown = shown_value(value=value)
    if is_plain_number(value=value):
        minimum = facts.get(ContractFactKey.MINIMUM)
        if minimum is not None and value < minimum:
            return ConstraintBreak(ContractFactKey.MINIMUM, f"{shown} is below the minimum {minimum!r}")
        maximum = facts.get(ContractFactKey.MAXIMUM)
        if maximum is not None and value > maximum:
            return ConstraintBreak(ContractFactKey.MAXIMUM, f"{shown} is above the maximum {maximum!r}")
        exclusive_minimum = facts.get(ContractFactKey.EXCLUSIVE_MINIMUM)
        if exclusive_minimum is not None and value <= exclusive_minimum:
            return ConstraintBreak(ContractFactKey.EXCLUSIVE_MINIMUM, f"{shown} is not above the exclusive minimum {exclusive_minimum!r}")
        exclusive_maximum = facts.get(ContractFactKey.EXCLUSIVE_MAXIMUM)
        if exclusive_maximum is not None and value >= exclusive_maximum:
            return ConstraintBreak(ContractFactKey.EXCLUSIVE_MAXIMUM, f"{shown} is not below the exclusive maximum {exclusive_maximum!r}")
    if isinstance(value, str):
        min_length = facts.get(ContractFactKey.MIN_LENGTH)
        if min_length is not None and len(value) < min_length:
            return ConstraintBreak(ContractFactKey.MIN_LENGTH, f"{shown} holds fewer than {min_length} characters")
        max_length = facts.get(ContractFactKey.MAX_LENGTH)
        if max_length is not None and len(value) > max_length:
            return ConstraintBreak(ContractFactKey.MAX_LENGTH, f"{shown} holds more than {max_length} characters")
        pattern = facts.get(ContractFactKey.PATTERN)
        if isinstance(pattern, str) and pattern_compile_error(pattern=pattern) is None:
            work_refusal = _search_refusal(text=value, pattern=pattern, budget=pattern_budget)
            if work_refusal is not None:
                return ConstraintBreak(
                    ContractFactKey.PATTERN,
                    f"{shown} could not be checked against the pattern {pattern!r}: {work_refusal.reason} {work_refusal.advice}",
                    work_refusal=work_refusal,
                )
            matches = search_pattern(text=value, pattern=pattern, budget=pattern_budget)
            if matches is None:
                return ConstraintBreak(
                    ContractFactKey.PATTERN,
                    f"{shown} could not be checked against the pattern {pattern!r}: {_unchecked_search_words(budget=pattern_budget)}",
                    is_unchecked=True,
                )
            if not matches:
                return ConstraintBreak(ContractFactKey.PATTERN, f"{shown} does not match the pattern {pattern!r}")
        text_format = facts.get(ContractFactKey.FORMAT)
        if (
            isinstance(text_format, str)
            and text_format in set(ValueFormat)
            and not text_matches_format(text=value, text_format=ValueFormat(text_format))
        ):
            return ConstraintBreak(ContractFactKey.FORMAT, f"{shown} is not well-formed as {text_format}")
    return None


def _search_refusal(*, text: str, pattern: str, budget: PatternSearchBudget | None) -> WorkRefusedError | None:
    """The work policy's refusal to search a text as long for a pattern as wide, or `None` when the search may go on.

    Nothing is asked once a budget the search would be charged to is spent: no search is made then, and the refusal names
    the budget.
    """
    if spent_pattern_search_budget(budget=budget) is not None:
        return None
    try:
        check_work(
            place=WorkPlace.PATTERN_SEARCH,
            amounts={WorkMeasure.CHARACTERS: len(text), WorkMeasure.COMPARISONS: _kept_test_comparisons(pattern=pattern).for_text(text=text)},
        )
    except WorkRefusedError as exc:
        return exc
    return None


def refuse_value(*, found: ConstraintBreak) -> NoReturn:
    """Refuse, in a pydantic validator, a value that breaks a constraint of its site.

    A `ValueError` raised from the work policy's refusal, when that is the break, so that pydantic names the field and a
    reader of the validation error finds the policy's words. Inside a budget that lets work refusals out, the innermost
    one deciding, that refusal is raised itself: pydantic lets it through, being no `ValueError`, and so does what
    refuses a step's output on a validation error, so the step ends with it.

    Raises:
        ValueError: The value breaks the constraint.
        WorkRefusedError: The work policy refused to search the value, which a step made or typed again.
    """
    scoped = _scoped_pattern_search_budgets.get()
    if found.work_refusal is not None and scoped and scoped[-1].lets_work_refusals_out:
        raise found.work_refusal
    raise ValueError(found.message) from found.work_refusal


def _unchecked_search_words(*, budget: PatternSearchBudget | None) -> str:
    """Why a search was stopped undecided: a budget it was charged to is spent, or the search passed the per-value limit."""
    spent = spent_pattern_search_budget(budget=budget)
    if spent is not None:
        return (
            f"the {spent.seconds:g} s of pattern searching {spent.holder} share were spent, as a pattern that backtracks catastrophically spends them"
        )
    return f"the search passed its time limit of {PATTERN_SEARCH_TIMEOUT_SECONDS} s, as a pattern that backtracks catastrophically does"


def constraint_break_message(*, value: Any, facts: Mapping[str, Any], pattern_budget: PatternSearchBudget | None = None) -> str | None:
    """The first constraint of a site a value of the site's type breaks, as a sentence, or `None` when it breaks none.

    The value is quoted cut short (`shown_value`). A text whose search for the site's `pattern` passes the time limit, or
    what is left of the `pattern_budget` it shares with other values or of a budget of the block it runs in
    (`charging_pattern_searches_to`), breaks it: a value the runtime could not check is refused, never let through. So does
    a text the work policy refuses to search, whose refusal is this sentence rather than a `WorkRefusedError`, so that each
    caller names the input or the field as for any other constraint.
    """
    found = find_constraint_break(value=value, facts=facts, pattern_budget=pattern_budget)
    return found.message if found is not None else None


def value_findings(*, facts: Mapping[str, Any], site_type: FactSiteType, default_value: Any = None) -> list[ContractFactFinding]:
    """The examples and the default of a site that are not valid values of it.

    Judged once the site's type is known: an example must be a value of the site's type that satisfies every constraint the
    site declares, and so must a default. (`examples` beside `choices` never reaches here: an enumeration field holds no value
    class, and a slot's options refuse it as `inapplicable`.) Each value is searched once for the site's `pattern`, charged
    to the budgets of the block the judgment runs in, such as the one a method load shares (`charging_pattern_searches_to`).
    """
    findings: list[ContractFactFinding] = []
    examples = facts.get(ContractFactKey.EXAMPLES)
    if isinstance(examples, list):
        for example in cast("list[Any]", examples):
            type_message = value_type_message(value=example, site_type=site_type)
            if type_message is not None:
                findings.append(
                    ContractFactFinding(ContractFactKey.EXAMPLES, ContractFactReason.VALUE_BREAKS_CONTRACT, f"the example {type_message}")
                )
                break
            found = find_constraint_break(value=example, facts=facts, pattern_budget=None)
            if found is None:
                continue
            if found.is_unchecked:
                findings.append(_overrunning_pattern_finding(value_name="an example"))
            else:
                findings.append(
                    ContractFactFinding(ContractFactKey.EXAMPLES, ContractFactReason.VALUE_BREAKS_CONTRACT, f"the example {found.message}")
                )
            break
    if default_value is not None:
        found = find_constraint_break(value=default_value, facts=facts, pattern_budget=None)
        if found is not None and found.is_unchecked:
            findings.append(_overrunning_pattern_finding(value_name="the default_value"))
        elif found is not None:
            findings.append(ContractFactFinding(found.key, ContractFactReason.VALUE_BREAKS_CONTRACT, f"the default_value {found.message}"))
    return findings


def _overrunning_pattern_finding(*, value_name: str) -> ContractFactFinding:
    """The refusal of a `pattern` that could not be searched in the site's own example or default: it backtracks
    catastrophically, and it would hold every run whose input it checks, or the searches of the block it was judged in,
    such as a method load's, were spent on it.
    """
    spent = spent_pattern_search_budget()
    if spent is not None:
        reason = (
            f"'pattern' could not be searched in {value_name}: the {spent.seconds:g} s of pattern searching {spent.holder} "
            "share were spent, as a pattern that backtracks catastrophically (a quantified group whose branches overlap, such "
            "as '(a|aa)+') spends them over many values"
        )
    else:
        reason = (
            f"'pattern' could not be searched in {value_name} within {PATTERN_SEARCH_TIMEOUT_SECONDS} s: it backtracks "
            "catastrophically (a quantified group whose branches overlap, such as '(a|aa)+')"
        )
    return ContractFactFinding(ContractFactKey.PATTERN, ContractFactReason.MALFORMED, f"{reason}; rewrite it so each character can match one way")


def broken_constraint_key(*, value: Any, facts: Mapping[str, Any]) -> str:
    """The first constraint of a site, in the standard's order, that a value breaks on its own: the fact a refusal names.

    Each constraint is judged alone, so `{minimum: 0, maximum: 10}` refusing 20 names `maximum`, not the first key declared.
    `default_value` stands in when no constraint is broken.
    """
    found = find_constraint_break(value=value, facts=facts, pattern_budget=None)
    return found.key if found is not None else "default_value"


def authored_facts(*, values: Mapping[str, Any]) -> dict[str, Any]:
    """The contract facts a site authors, by key in the standard's order, the keys it leaves out absent."""
    return {key: values[key] for key in CONTRACT_FACT_KEY_NAMES if values.get(key) is not None}


def json_example(*, value: Any) -> Any:
    """An example as JSON holds it: a date, a date-time or a time as its ISO 8601 string, any other value as itself."""
    if isinstance(value, (date, time)):
        return value.isoformat()
    return value


def duplicate_option_message(*, values: Sequence[str], labels: Sequence[str | None]) -> str | None:
    """Why options of one list collide, sharing a value or a label, or `None` when none do."""
    seen_values: set[str] = set()
    for value in values:
        if value in seen_values:
            return f"two options share the value {value!r}"
        seen_values.add(value)
    seen_labels: set[str] = set()
    for label in labels:
        if label is None:
            continue
        if label in seen_labels:
            return f"two options share the label {label!r}"
        seen_labels.add(label)
    return None
