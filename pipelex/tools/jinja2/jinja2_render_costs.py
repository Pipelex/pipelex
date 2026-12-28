"""What each operation a template can perform costs: the tables and the estimates of the render budget.

Most operations are charged by their inputs and their result alone (`jinja2_render_budget.py`), which
is enough when the result is at most a small multiple of the inputs. The operations here can produce
much more than they are given, from a width, a count, a separator or a nesting, so each has an
estimate of its result that the render checks before running it. The tables are exhaustive on
purpose: a method of a plain value, a filter or a test that is not in them is refused, so one that a
later Python or Jinja adds cannot be reached before someone has decided what it costs, and the tests
check the tables against everything the running versions offer.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Mapping, Sequence, Sized
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, NamedTuple, Protocol, cast

import jinja2.filters
import jinja2.tests
from jinja2.exceptions import FilterArgumentError
from jinja2.runtime import Undefined
from markupsafe import Markup
from pydantic import BaseModel

from pipelex.tools.jinja2.jinja2_filters import escape_script_tag, markdown_to_formatted, markdown_to_html, tag, text_format
from pipelex.tools.jinja2.jinja2_render_budget import (
    CALL_UNITS,
    ELEMENT_UNITS,
    ESCAPE_FACTOR,
    READ_UNITS,
    RENDERED_DATA_HOOK,
    STEP_UNITS,
    WEIGHED_CONTAINER_UNITS,
    BudgetKind,
    charge_data_conversion,
    charge_text_conversion,
    compare_weight,
    data_text_bound,
    escaped_length,
    is_data_object,
    json_indentation_units,
    json_string_length,
    key_indentation_units,
    repr_size,
    text_size,
)
from pipelex.tools.jinja2.jinja2_with_images_filter import with_images

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator


class CostInputs(NamedTuple):
    """What an estimate reads: the operation's inputs and what is left of the budget.

    `value` is the value the operation applies to: a filter's input, or the value a method is bound
    to. `escaping` says whether the operation escapes what it inserts. `limit` is what is left of the
    budget, past which a walk may stop counting. `environment` is the render's, when the operation reads
    an attribute of its items the way a filter does (`sort(attribute=...)`).
    """

    value: Any
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    limit: int
    escaping: bool
    environment: Any = None

    def arg(self, *, index: int, name: str, default: Any = None) -> Any:
        """An argument passed either at `index` or by `name`."""
        if len(self.args) > index:
            return self.args[index]
        return self.kwargs.get(name, default)


class CostEstimate(Protocol):
    """The units an operation's result will take, estimated from its inputs before it runs."""

    def __call__(self, *, inputs: CostInputs) -> int: ...


class OperationCost(NamedTuple):
    """How the budget treats one method or filter beyond charging its inputs and its result.

    - `estimate`: the size of the result, checked before the operation runs. An operation that converts a
      value to text on its way to a result that may hold little of it charges that text itself, where the
      estimate measures it (`charge_text_conversion`).
    - `work`: what the operation spends beyond reading its inputs, such as the comparisons of a sort,
      charged before it runs.
    - `materializes`: a lazy input (a filter's value, a method's first argument) is drawn into a list
      first, so that the estimates can count it.
    - `reads_value`: whether the operation reads the whole of its value (a filter's input, the value a
      method is bound to), which is then charged by its size, like its result. One that does not, such
      as `len` or `dict.get`, reads a fixed part of its value and returns a reference into it or a small
      value, so it is charged a step and its arguments only.
    - `reads_arguments`: whether the operation may go through an argument that holds others, to convert it to
      text, hash it or compare it, which is then charged before the operation runs. One that hands its
      argument back as it is, such as `default`, does not.
    """

    estimate: CostEstimate | None = None
    work: CostEstimate | None = None
    materializes: bool = False
    reads_value: bool = True
    reads_arguments: bool = True


# Charged by its inputs and its result only.
LINEAR: Final = OperationCost()

# Charged a step and its arguments: it reads a fixed part of its value, whatever the value's size, and
# returns a reference into it or a small value.
CONSTANT: Final = OperationCost(reads_value=False)


def _length(*, value: Any) -> int:
    return len(value) if isinstance(value, Sized) else 0


def _digits_value(*, digits: str, limit: int) -> int:
    """The integer a run of digits in a format spec stands for, saturating past `limit`."""
    if len(digits) > len(str(limit)):
        return limit + 1
    return int(digits)


########################################################################################
# Format strings: `%`, the `format` filter and `str.format`
########################################################################################


class _PercentDirective(NamedTuple):
    key: str | None
    width: str | None
    precision: str | None
    conversion: str


def _digits_at(*, template: str, start: int) -> int:
    end = start
    while end < len(template) and template[end].isdigit():
        end += 1
    return end


def _percent_directives(*, template: str) -> Iterator[_PercentDirective]:
    """The directives of a `%` format string, read in one pass the way Python reads them.

    A mapping key ends at the parenthesis that closes the one opening it, so `%(a(b))5s` is one directive
    with the key `a(b)` and a width of 5. A directive left unfinished ends the scan, since formatting it
    raises.
    """
    length = len(template)
    position = template.find("%")
    while 0 <= position < length - 1:
        cursor = position + 1
        key: str | None = None
        if template[cursor] == "(":
            depth = 1
            key_start = cursor + 1
            cursor = key_start
            while cursor < length and depth:
                if template[cursor] == "(":
                    depth += 1
                elif template[cursor] == ")":
                    depth -= 1
                cursor += 1
            if depth:
                return
            key = template[key_start : cursor - 1]
        while cursor < length and template[cursor] in "#0- +":
            cursor += 1
        width: str | None = None
        if cursor < length and template[cursor] == "*":
            width = "*"
            cursor += 1
        else:
            end = _digits_at(template=template, start=cursor)
            width = template[cursor:end] or None
            cursor = end
        precision: str | None = None
        if cursor < length and template[cursor] == ".":
            cursor += 1
            if cursor < length and template[cursor] == "*":
                precision = "*"
                cursor += 1
            else:
                end = _digits_at(template=template, start=cursor)
                precision = template[cursor:end] or None
                cursor = end
        if cursor < length and template[cursor] in "hlL":
            cursor += 1
        if cursor >= length:
            return
        yield _PercentDirective(key=key, width=width, precision=precision, conversion=template[cursor])
        position = template.find("%", cursor + 1)


def percent_format_units(*, template: str, arguments: Any, limit: int, escaping: bool) -> int:
    """Estimate the result of `template % arguments`: its text, every width and precision, every argument.

    Every directive is charged for the time it takes and for the text it converts its argument to, since a precision
    may then cut that text to nothing (`'%.0s' % items`).
    """
    factor = ESCAPE_FACTOR if escaping else 1
    positional: list[Any] = list(cast("tuple[Any, ...]", arguments)) if isinstance(arguments, tuple) else [arguments]
    # Python reads a keyed directive from anything with items, a value of the run's data included.
    mapping: Any = None if isinstance(arguments, (tuple, str)) or not hasattr(type(cast("object", arguments)), "__getitem__") else arguments
    total = len(template)
    converted = 0
    position = 0
    memo: dict[int, int] = {}
    for spec in _percent_directives(template=template):
        if spec.conversion == "%":
            continue
        for part in (spec.width, spec.precision):
            if part == "*":
                star = positional[position] if position < len(positional) else 0
                position += 1
                total += abs(star) if isinstance(star, int) else 0
            elif part:
                total += _digits_value(digits=part, limit=limit)
        argument: Any
        if spec.key is not None:
            # A key the arguments do not hold fails here as it would fail the formatting.
            argument = mapping[spec.key] if mapping is not None else None
            converted += ELEMENT_UNITS if isinstance(arguments, dict) else READ_UNITS
        else:
            argument = positional[position] if position < len(positional) else None
            position += 1
            converted += ELEMENT_UNITS
        if spec.conversion in {"r", "a"}:
            text_units = repr_size(argument, limit=limit, is_ascii=spec.conversion == "a")
        else:
            text_units = text_size(argument, limit=limit, memo=memo)
        total += factor * text_units
        if escaping or spec.conversion != "s" or not isinstance(argument, str):
            converted += text_units
        if total > limit or converted > limit:
            return max(total, converted)
    charge_text_conversion(units=converted, kind=BudgetKind.PAD)
    return total


_SPEC_NUMBER: Final = re.compile(r"\d+")


def format_field_units(*, value: Any, spec: str, limit: int, escaping: bool, memo: dict[int, int]) -> int:
    """Estimate `format(value, spec)`, one replacement field of `str.format` with its spec already resolved.

    It counts the value's text, every number in the spec (a width or a precision), and a multiple of
    the spec's length, which a date's spec takes as a `strftime` format.
    """
    total = text_size(value, limit=limit, memo=memo)
    if spec:
        total += sum(_digits_value(digits=number, limit=limit) for number in _SPEC_NUMBER.findall(spec))
        total += 32 * len(spec)
    return total * (ESCAPE_FACTOR if escaping else 1)


########################################################################################
# Methods of plain values
########################################################################################

# The characters `str.split()` splits on, and those `str.splitlines()` ends a line at.
_ASCII_WHITESPACE: Final = " \t\n\r\x0b\x0c\x1c\x1d\x1e\x1f"
_WHITESPACE: Final = _ASCII_WHITESPACE + "\x85\xa0                　"
_ASCII_LINE_BREAKS: Final = "\n\r\x0b\x0c\x1c\x1d\x1e"
_LINE_BREAKS: Final = _ASCII_LINE_BREAKS + "\x85  "


def _count_any(*, text: str, characters: str) -> int:
    return sum(text.count(character) for character in characters)


def _line_count(*, text: str) -> int:
    """At most the lines `str.splitlines()` cuts `text` into."""
    return _count_any(text=text, characters=_ASCII_LINE_BREAKS if text.isascii() else _LINE_BREAKS) + 1


def _strip_scan_units(*, length: int, characters: Any) -> int:
    """What stripping `characters` off a text of `length` characters can cost: each one stripped is looked for among them."""
    if not isinstance(characters, str):
        return 0
    # Characters of one byte are searched dozens at a time, wider ones close to one at a time.
    return length * len(characters) // (32 if characters.isascii() else 1)


def _stripping_work(*, inputs: CostInputs) -> int:
    return _strip_scan_units(length=_length(value=inputs.value), characters=inputs.arg(index=0, name="chars"))


def _reverse_search_work(*, inputs: CostInputs) -> int:
    # Searching from the end compares the whole of what is looked for wherever its first character stands.
    needle = inputs.arg(index=0, name="sep")
    if not isinstance(inputs.value, str) or not isinstance(needle, str) or not needle:
        return 0
    # What is looked for fits in the text this many times at most, and never when it is the longer of the two.
    places = max(len(inputs.value) - len(needle) + 1, 0)
    return min(inputs.value.count(needle[0]), places) * len(needle) // 4


def _affix_work(*, inputs: CostInputs) -> int:
    # `startswith` and `endswith` compare the text with every one of a tuple of affixes.
    affixes = inputs.arg(index=0, name="prefix")
    if not isinstance(affixes, tuple):
        return 0
    text_length = _length(value=inputs.value)
    return sum(8 + min(_length(value=affix), text_length) for affix in cast("tuple[Any, ...]", affixes))


def _padded_width(*, inputs: CostInputs) -> int:
    # `center`, `ljust`, `rjust` and `zfill` pad to their width.
    width = inputs.arg(index=0, name="width", default=0)
    return max(_length(value=inputs.value), width if isinstance(width, int) else 0)


def _expanded_tabs(*, inputs: CostInputs) -> int:
    tab_size = inputs.arg(index=0, name="tabsize", default=8)
    if not isinstance(inputs.value, str) or not isinstance(tab_size, int):
        return _length(value=inputs.value)
    return len(inputs.value) + inputs.value.count("\t") * max(tab_size, 0)


def _replacement_units(*, text: str, old: str, new: str, count: Any, escaping: bool) -> int:
    """Estimate `text.replace(old, new, count)`, where escaping can grow the text and the replacement sixfold."""
    if escaping:
        text_length = escaped_length(text)
        # The escaped text can hold `old` where the text does not, so every place it could fit counts.
        occurrences = text_length // len(old) + 1 if old else text_length + 1
        new_length = ESCAPE_FACTOR * len(new)
    else:
        text_length = len(text)
        # An empty `old` matches between every two characters.
        occurrences = text.count(old) if old else text_length + 1
        new_length = len(new)
    if isinstance(count, int) and count >= 0:
        occurrences = min(occurrences, count)
    return text_length + occurrences * new_length


def _replaced(*, inputs: CostInputs) -> int:
    old = inputs.arg(index=0, name="old")
    new = inputs.arg(index=1, name="new")
    if not isinstance(inputs.value, str) or not isinstance(old, str) or not isinstance(new, str):
        # `str.replace` takes strings only, and fails on anything else before it allocates.
        return _length(value=inputs.value)
    return _replacement_units(
        text=inputs.value,
        old=old,
        new=new,
        count=inputs.arg(index=2, name="count", default=-1),
        escaping=isinstance(inputs.value, Markup),
    )


def _value_text(*, value: Any, limit: int) -> str | None:
    """The text a filter converts `value` to, or None when that text would be longer than `limit`.

    A filter that converts its value (`str(value)`) and then works on the text is estimated on the
    text: converting first costs what the filter's own conversion would, and is refused when a
    container's text would already be too long.
    """
    if isinstance(value, str):
        return value
    # An object of the run's data is estimated without converting it, so that one rendering to far more text than
    # `limit` is refused before it is converted, and the time its conversion takes is charged before it runs.
    if not is_data_object(value=value):
        if text_size(value, limit=limit) > limit:
            return None
    elif data_text_bound(value, limit=limit) > limit:
        return None
    else:
        charge_data_conversion(value=value)
    text = str(value)
    charge_text_conversion(units=len(text))
    return text


def _joined_units(*, items: Any, separator: str, limit: int, escaping: bool) -> int:
    if not isinstance(items, Collection):
        return len(separator)
    collection = cast("Collection[Any]", items)
    factor = ESCAPE_FACTOR if escaping else 1
    count = len(collection)
    # Joining draws the items into a sequence first, one reference and often one new object each.
    total = count * (len(separator) * factor + ELEMENT_UNITS)
    if isinstance(collection, str):
        return total + count * factor
    memo: dict[int, int] = {}
    for item in collection:
        total += factor * text_size(item, limit=limit, memo=memo)
        if total > limit:
            return total
    return total


def _joined(*, inputs: CostInputs) -> int:
    # `separator.join(items)`: the method is bound to the separator.
    separator = inputs.value if isinstance(inputs.value, str) else ""
    items = inputs.arg(index=0, name="iterable")
    return _joined_units(items=items, separator=separator, limit=inputs.limit, escaping=inputs.escaping or isinstance(inputs.value, Markup))


def _longest_replacement(*, table: Any, limit: int) -> int:
    if isinstance(table, str):
        return 1
    replacements: Iterable[Any]
    if isinstance(table, Mapping):
        replacements = cast("Mapping[Any, Any]", table).values()
    elif isinstance(table, (list, tuple)):
        replacements = cast("Sequence[Any]", table)
    else:
        return ELEMENT_UNITS
    longest = 1
    for replacement in replacements:
        longest = max(longest, text_size(replacement, limit=limit))
    return longest


def _translated(*, inputs: CostInputs) -> int:
    table = inputs.arg(index=0, name="table")
    return _length(value=inputs.value) * _longest_replacement(table=table, limit=inputs.limit)


def _split_pieces(*, inputs: CostInputs) -> int:
    # `split` and `rsplit`: every piece is a new string.
    if not isinstance(inputs.value, str):
        return _length(value=inputs.value)
    separator = inputs.arg(index=0, name="sep")
    max_split = inputs.arg(index=1, name="maxsplit", default=-1)
    if isinstance(separator, str) and separator:
        pieces = inputs.value.count(separator) + 1
    else:
        pieces = _count_any(text=inputs.value, characters=_ASCII_WHITESPACE if inputs.value.isascii() else _WHITESPACE) + 1
    if isinstance(max_split, int) and max_split >= 0:
        pieces = min(pieces, max_split + 1)
    return len(inputs.value) + ELEMENT_UNITS * pieces


def _split_lines(*, inputs: CostInputs) -> int:
    if not isinstance(inputs.value, str):
        return _length(value=inputs.value)
    return len(inputs.value) + ELEMENT_UNITS * _line_count(text=inputs.value)


def _stripping_tags_work(*, inputs: CostInputs) -> int:
    # markupsafe's `striptags` rebuilds the whole string for every comment and every tag it removes, so
    # this is spent at every call rather than only checked. A value that is not text is converted first,
    # as the filter converts it.
    text = _value_text(value=inputs.value, limit=inputs.limit)
    if text is None:
        return inputs.limit + 1
    return len(text) * (1 + text.count("<"))


def _formatted_time(*, inputs: CostInputs) -> int:
    # A `strftime` directive of two characters prints at most a few dozen: `%c` is a whole date.
    time_format = inputs.arg(index=0, name="format", default="")
    return STEP_UNITS + 32 * _length(value=time_format)


def _set_operands(*, inputs: CostInputs) -> int:
    # A set operation builds a set from each operand first: a string becomes a set of its characters.
    return _length(value=inputs.value) * ELEMENT_UNITS + sum(ELEMENT_UNITS * _length(value=operand) for operand in inputs.args)


def hash_units(value: Any, *, limit: int) -> int:
    """What hashing `value` costs, stopping past `limit`: a tuple hashes every element again each time, nested ones
    included, while any other value a template holds keeps its hash or takes a step.
    """
    return compare_weight(value, limit=limit) if isinstance(value, tuple) else 0


def elements_hash_units(*, elements: Any, limit: int) -> int:
    """What putting `elements` in a set costs in hashing, stopping past `limit`."""
    if not isinstance(elements, Collection) or isinstance(elements, str):
        return 0
    total = 0
    for element in cast("Collection[Any]", elements):
        total += hash_units(element, limit=limit)
        if total > limit:
            break
    return total


def _set_hashing_work(*, inputs: CostInputs) -> int:
    total = 0
    for operand in inputs.args:
        total += elements_hash_units(elements=operand, limit=inputs.limit)
        if total > inputs.limit:
            break
    return total


def _key_hashing_work(*, inputs: CostInputs) -> int:
    return hash_units(inputs.arg(index=0, name="key"), limit=inputs.limit)


_STR_METHOD_COSTS: Final[dict[str, OperationCost]] = {
    "capitalize": LINEAR,
    "casefold": LINEAR,
    "center": OperationCost(estimate=_padded_width),
    "count": LINEAR,
    "endswith": OperationCost(work=_affix_work, reads_value=False),
    "expandtabs": OperationCost(estimate=_expanded_tabs),
    "find": LINEAR,
    "index": LINEAR,
    "isalnum": LINEAR,
    "isalpha": LINEAR,
    "isascii": CONSTANT,
    "isdecimal": LINEAR,
    "isdigit": LINEAR,
    "isidentifier": LINEAR,
    "islower": LINEAR,
    "isnumeric": LINEAR,
    "isprintable": LINEAR,
    "isspace": LINEAR,
    "istitle": LINEAR,
    "isupper": LINEAR,
    "join": OperationCost(estimate=_joined, materializes=True),
    "ljust": OperationCost(estimate=_padded_width),
    "lower": LINEAR,
    "lstrip": OperationCost(work=_stripping_work),
    "partition": LINEAR,
    "removeprefix": LINEAR,
    "removesuffix": LINEAR,
    "replace": OperationCost(estimate=_replaced),
    "rfind": OperationCost(work=_reverse_search_work),
    "rindex": OperationCost(work=_reverse_search_work),
    "rjust": OperationCost(estimate=_padded_width),
    "rpartition": OperationCost(work=_reverse_search_work),
    "rsplit": OperationCost(estimate=_split_pieces, work=_reverse_search_work),
    "rstrip": OperationCost(work=_stripping_work),
    "split": OperationCost(estimate=_split_pieces),
    "splitlines": OperationCost(estimate=_split_lines),
    "startswith": OperationCost(work=_affix_work, reads_value=False),
    "strip": OperationCost(work=_stripping_work),
    "swapcase": LINEAR,
    "title": LINEAR,
    "translate": OperationCost(estimate=_translated),
    "upper": LINEAR,
    "zfill": OperationCost(estimate=_padded_width),
}

_REFUSED_STR_METHODS: Final[dict[str, str]] = {
    "encode": "it produces bytes, which a template has no use for, and some codecs cost the square of their input",
    "format": "a string formats through the sandbox's own formatter, never the raw method",
    "format_map": "a string formats through the sandbox's own formatter, never the raw method",
}

_INT_METHOD_COSTS: Final[dict[str, OperationCost]] = dict.fromkeys(("as_integer_ratio", "bit_count", "bit_length", "conjugate", "is_integer"), LINEAR)

_DATE_METHOD_COSTS: Final[dict[str, OperationCost]] = {
    **dict.fromkeys(("ctime", "isocalendar", "isoformat", "isoweekday", "replace", "timetuple", "toordinal", "weekday"), LINEAR),
    "strftime": OperationCost(estimate=_formatted_time),
}

_TIME_METHOD_COSTS: Final[dict[str, OperationCost]] = {
    **dict.fromkeys(("dst", "isoformat", "replace", "tzname", "utcoffset"), LINEAR),
    "strftime": OperationCost(estimate=_formatted_time),
}

_SET_OPERATION_COST: Final = OperationCost(estimate=_set_operands, work=_set_hashing_work)

_FROZENSET_METHOD_COSTS: Final[dict[str, OperationCost]] = {
    "copy": LINEAR,
    **dict.fromkeys(("difference", "intersection", "isdisjoint", "issubset", "issuperset", "symmetric_difference", "union"), _SET_OPERATION_COST),
}


def _search_work(*, inputs: CostInputs) -> int:
    # `count` and `index` compare their argument with every element, as `in` does.
    needle = inputs.arg(index=0, name="value")
    return comparison_units(operator="in", left=needle, right=inputs.value, limit=inputs.limit)


_SEARCH_COST: Final = OperationCost(work=_search_work)

_MUTATES: Final = "it changes the value in place"

# The methods a template may call on an instance of each plain value type, with their cost. A method
# absent from its type's table is refused. Class methods and static methods are refused before this
# table is read, since they are bound to no instance.
PLAIN_VALUE_METHOD_COSTS: Final[dict[type, dict[str, OperationCost]]] = {
    str: _STR_METHOD_COSTS,
    Markup: {**_STR_METHOD_COSTS, "striptags": OperationCost(work=_stripping_tags_work), "unescape": LINEAR},
    int: _INT_METHOD_COSTS,
    bool: _INT_METHOD_COSTS,
    float: dict.fromkeys(("as_integer_ratio", "conjugate", "hex", "is_integer"), LINEAR),
    # Every `Decimal` operation is bounded by the context's precision.
    Decimal: dict.fromkeys(
        (
            "adjusted",
            "as_integer_ratio",
            "as_tuple",
            "canonical",
            "compare",
            "compare_signal",
            "compare_total",
            "compare_total_mag",
            "conjugate",
            "copy_abs",
            "copy_negate",
            "copy_sign",
            "exp",
            "fma",
            "is_canonical",
            "is_finite",
            "is_infinite",
            "is_nan",
            "is_normal",
            "is_qnan",
            "is_signed",
            "is_snan",
            "is_subnormal",
            "is_zero",
            "ln",
            "log10",
            "logb",
            "logical_and",
            "logical_invert",
            "logical_or",
            "logical_xor",
            "max",
            "max_mag",
            "min",
            "min_mag",
            "next_minus",
            "next_plus",
            "next_toward",
            "normalize",
            "number_class",
            "quantize",
            "radix",
            "remainder_near",
            "rotate",
            "same_quantum",
            "scaleb",
            "shift",
            "sqrt",
            "to_eng_string",
            "to_integral",
            "to_integral_exact",
            "to_integral_value",
        ),
        LINEAR,
    ),
    date: _DATE_METHOD_COSTS,
    datetime: {
        **_DATE_METHOD_COSTS,
        **dict.fromkeys(("astimezone", "date", "dst", "time", "timestamp", "timetz", "tzname", "utcoffset", "utctimetuple"), LINEAR),
    },
    time: _TIME_METHOD_COSTS,
    timedelta: {"total_seconds": LINEAR},
    list: {"copy": LINEAR, **dict.fromkeys(("count", "index"), _SEARCH_COST)},
    tuple: dict.fromkeys(("count", "index"), _SEARCH_COST),
    dict: {
        "copy": LINEAR,
        "get": OperationCost(work=_key_hashing_work, reads_value=False, reads_arguments=False),
        **dict.fromkeys(("items", "keys", "values"), CONSTANT),
    },
    set: _FROZENSET_METHOD_COSTS,
    frozenset: _FROZENSET_METHOD_COSTS,
}

# The public instance methods of each plain value type a template may not call, and why. With
# `PLAIN_VALUE_METHOD_COSTS` they classify every public instance method each type has, which the tests
# check, so a method a later Python adds is refused until someone decides what it costs.
REFUSED_PLAIN_VALUE_METHODS: Final[dict[type, dict[str, str]]] = {
    str: _REFUSED_STR_METHODS,
    Markup: _REFUSED_STR_METHODS,
    int: {"to_bytes": "it produces bytes of any length it is asked for"},
    bool: {"to_bytes": "it produces bytes of any length it is asked for"},
    list: dict.fromkeys(("append", "clear", "extend", "insert", "pop", "remove", "reverse", "sort"), _MUTATES),
    dict: dict.fromkeys(("clear", "pop", "popitem", "setdefault", "update"), _MUTATES),
    set: dict.fromkeys(
        ("add", "clear", "difference_update", "discard", "intersection_update", "pop", "remove", "symmetric_difference_update", "update"), _MUTATES
    ),
}


########################################################################################
# Comparisons
########################################################################################


def comparison_units(*, operator: str, left: Any, right: Any, limit: int) -> int:
    """Estimate what comparing `left` with `right` costs, for `in`, `not in` and the ordering operators.

    `x in text` scans the text. `x in mapping` hashes `x`. `x in sequence` compares `x` with every
    element, each comparison costing at most the lighter of the two, and so does `x in` any other value
    Python looks through one element at a time, such as a range or a dict's values. An ordering operator
    or an equality stops at the end of the lighter operand.
    """
    if operator in {"in", "notin"}:
        if isinstance(right, (str, bytes, bytearray)):
            return len(right) + (len(left) if isinstance(left, (str, bytes, bytearray)) else 0)
        if isinstance(right, _HASHED_CONTAINER_TYPES):
            return compare_weight(left, limit=limit)
        if isinstance(right, range):
            # Python computes whether a range holds an integer, and looks for any other value in it, making each.
            return STEP_UNITS if type(left) in {int, bool} else 16 * len(right)
        if isinstance(right, (list, tuple, _DICT_VALUES_TYPE)):
            return _scan_units(elements=cast("Collection[Any]", right), left=left, element_units=8, limit=limit)
        return _data_scan_units(left=left, right=right, limit=limit)
    if operator in {"eq", "ne"} and _is_told_apart_at_once(left=left, right=right):
        return 8
    # The weight of the first operand bounds the walk through the second, so one that holds nothing goes first.
    first, second = (right, left) if _holds_nothing(value=right) else (left, right)
    first_weight = compare_weight(first, limit=limit)
    return min(first_weight, compare_weight(second, limit=first_weight))


_SCALAR_TYPES: Final[frozenset[type]] = frozenset({str, int, float, bool, type(None)})
_PLAIN_CONTAINER_TYPES: Final[frozenset[type]] = frozenset({list, tuple, dict})


def _holds_nothing(*, value: Any) -> bool:
    """Whether `value` is text, a number, nothing or an empty container, which weighs the same without going through it."""
    return type(value) in _SCALAR_TYPES or (type(value) in _PLAIN_CONTAINER_TYPES and not value)


def _is_told_apart_at_once(*, left: Any, right: Any) -> bool:
    """Whether Python finds two containers unequal without comparing an element: their types or their lengths differ."""
    return (
        type(left) in _PLAIN_CONTAINER_TYPES and type(right) in _PLAIN_CONTAINER_TYPES and (type(left) is not type(right) or len(left) != len(right))
    )


_EMPTY_DICT: Final[dict[object, object]] = {}
_DICT_VALUES_TYPE: Final[type] = type(_EMPTY_DICT.values())
_HASHED_CONTAINER_TYPES: Final[tuple[type, ...]] = (dict, set, frozenset, type(_EMPTY_DICT.keys()), type(_EMPTY_DICT.items()))


def _scan_units(*, elements: Collection[Any], left: Any, element_units: int, limit: int) -> int:
    """What comparing `left` with every one of `elements` costs, at `element_units` a comparison besides their weights."""
    total = element_units * len(elements)
    if total > limit:
        return total
    if not isinstance(left, (str, bytes, bytearray, int, float)) and all(_holds_nothing(value=element) for element in elements):
        # A value that holds others is told apart from each of these at once, whatever it holds.
        return total + 8 * len(elements)
    left_weight = compare_weight(left, limit=limit)
    if left_weight <= 8:
        # No element makes comparing it with a number or a short text cost more than a step.
        return total + left_weight * len(elements)
    # Weighing a container costs more than comparing it with a light value, which then stands for its weight.
    is_light = left_weight <= WEIGHED_CONTAINER_UNITS
    weights: dict[int, int] = {}
    for element in elements:
        if total > limit:
            break
        weight = weights.get(id(element))
        if weight is None:
            weight = (
                left_weight
                if is_light and element is not None and not isinstance(element, (str, bytes, bytearray, int, float))
                else min(compare_weight(element, limit=left_weight), left_weight)
            )
            weights[id(element)] = weight
        total += weight
    return total


def _data_scan_units(*, left: Any, right: Any, limit: int) -> int:
    """What `left in right` costs when `right` is a value of the run's data, looked through as its class iterates it.

    A wrapper answers for the names of the data it wraps (`RENDERED_DATA_HOOK`), and a model for its elements, a list
    content's items or its fields.
    """
    rendered_data = getattr(type(cast("object", right)), RENDERED_DATA_HOOK, None)
    if rendered_data is not None:
        data = rendered_data(right)
        name_count = len(vars(data)) + len(data.model_extra or ()) if isinstance(data, BaseModel) else 0
        return STEP_UNITS + ELEMENT_UNITS * name_count + compare_weight(left, limit=limit)
    if isinstance(right, BaseModel):
        # Comparing two models costs several steps of its own.
        return STEP_UNITS + _scan_units(elements=list(cast("Iterable[Any]", iter(right))), left=left, element_units=ELEMENT_UNITS, limit=limit)
    if is_data_object(value=right) and isinstance(right, Sized):
        return STEP_UNITS + len(right) * (ELEMENT_UNITS + compare_weight(left, limit=limit))
    return STEP_UNITS


########################################################################################
# Filters
########################################################################################


def _text(*, inputs: CostInputs) -> int:
    return text_size(inputs.value, limit=inputs.limit)


def _converted_text(*, inputs: CostInputs) -> int:
    """The text a filter converts its value to before working on it, charged as it is measured unless the value is text."""
    text = text_size(inputs.value, limit=inputs.limit)
    if text <= inputs.limit and not isinstance(inputs.value, str):
        charge_text_conversion(units=text)
    return text


def _trimmed(*, inputs: CostInputs) -> int:
    text = _converted_text(inputs=inputs)
    # The search for each stripped character is work the trimmed text does not show, so it is charged here.
    charge_text_conversion(units=_strip_scan_units(length=text, characters=inputs.arg(index=0, name="chars")))
    return text


def escaped_text_size(value: Any, *, limit: int) -> int:
    """Estimate the length of `markupsafe.escape(value)`: exact for a string, which is already safe when it is markup."""
    if isinstance(value, Markup) or hasattr(value, "__html__"):
        return text_size(value, limit=limit)
    if isinstance(value, str):
        return escaped_length(value)
    return ESCAPE_FACTOR * text_size(value, limit=limit)


def _escaped_text(*, inputs: CostInputs) -> int:
    return escaped_text_size(inputs.value, limit=inputs.limit)


def _script_tag_escaped(*, inputs: CostInputs) -> int:
    # Every `<` becomes `\u003c`; any other value passes through unchanged.
    return len(inputs.value) + 5 * inputs.value.count("<") if isinstance(inputs.value, str) else 0


def _url_encoded_text(*, inputs: CostInputs) -> int:
    # A character outside ASCII is up to four UTF-8 bytes, each quoted as `%XX`.
    return 12 * text_size(inputs.value, limit=inputs.limit)


def _nesting_depth(*, value: Any) -> int:
    """How deep containers nest under `value`: the longest path, a container held at several depths counting at each.

    Walked without recursion, each container once; one that holds itself counts once on its path.
    """
    if not isinstance(value, _NESTING_TYPES):
        return 0
    depths: dict[int, int] = {}
    in_progress: set[int] = {id(cast("object", value))}
    # Each frame is the container, its elements left to visit, and the depth of the deepest one visited.
    frames: list[list[Any]] = [[value, _nested_containers(container=value), 0]]
    while True:
        frame = frames[-1]
        child = next(frame[1], None)
        if child is None:
            frames.pop()
            depth: int = frame[2] + 1
            if not frames:
                return depth
            identity = id(frame[0])
            in_progress.discard(identity)
            depths[identity] = depth
            frames[-1][2] = max(frames[-1][2], depth)
        elif id(child) in depths:
            frame[2] = max(frame[2], depths[id(child)])
        elif id(child) not in in_progress:
            in_progress.add(id(child))
            frames.append([child, _nested_containers(container=child), 0])


_NESTING_TYPES: Final[tuple[type, ...]] = (list, tuple, dict, set, frozenset)


def _nested_containers(*, container: Any) -> Iterator[Any]:
    elements = cast("dict[object, object]", container).values() if isinstance(container, dict) else cast("Collection[object]", container)
    for element in elements:
        if isinstance(element, _NESTING_TYPES):
            yield cast("object", element)


def _tojson(*, inputs: CostInputs) -> int:
    if isinstance(inputs.value, str):
        return json_string_length(inputs.value)
    indent = inputs.arg(index=0, name="indent")
    # The indentation is a number of spaces, or the text itself, escaped like the rest of the dump but for its quotes.
    width = json_string_length(indent) - 2 if isinstance(indent, str) else indent if isinstance(indent, int) else 0
    # A character outside ASCII can take twelve.
    serialisation = 12 * text_size(inputs.value, limit=inputs.limit)
    if width <= 0 or serialisation > inputs.limit:
        return serialisation
    return serialisation + json_indentation_units(inputs.value, indent=width, limit=inputs.limit)


def _pprint(*, inputs: CostInputs) -> int:
    # An item of a dict is printed on lines indented past its key, besides one space for each level. Each level converts
    # what it holds again to tell whether it fits on a line, so the time grows with the elements and the depth, and is
    # spent at every call.
    text = text_size(inputs.value, limit=inputs.limit)
    if 12 * text > inputs.limit:
        return 12 * text
    serialisation = 12 * text + (text + compare_weight(inputs.value, limit=inputs.limit)) * _nesting_depth(value=inputs.value)
    if serialisation > inputs.limit:
        return serialisation
    return serialisation + key_indentation_units(inputs.value, limit=inputs.limit)


def _materialized(*, inputs: CostInputs) -> int:
    # A new list with an element per item: a string becomes a list of its characters. A lazy input is
    # charged element by element as it is drawn.
    return ELEMENT_UNITS * _length(value=inputs.value)


def _reversed(*, inputs: CostInputs) -> int:
    return _length(value=inputs.value) if isinstance(inputs.value, str) else ELEMENT_UNITS * _length(value=inputs.value)


def _centered(*, inputs: CostInputs) -> int:
    width = inputs.arg(index=0, name="width", default=80)
    return max(text_size(inputs.value, limit=inputs.limit), width if isinstance(width, int) else 0)


def _indented(*, inputs: CostInputs) -> int:
    width = inputs.arg(index=0, name="width", default=4)
    indentation = len(width) if isinstance(width, str) else width if isinstance(width, int) else 0
    text = text_size(inputs.value, limit=inputs.limit)
    lines = _line_count(text=inputs.value) if isinstance(inputs.value, str) else text + 1
    return text + lines * max(indentation, 0)


def _wrap_width(*, inputs: CostInputs) -> int:
    width = inputs.arg(index=0, name="width", default=79)
    return max(width, 1) if isinstance(width, int) else 79


def _wrapped(*, inputs: CostInputs) -> int:
    if not isinstance(inputs.value, str):
        return text_size(inputs.value, limit=inputs.limit)
    width = _wrap_width(inputs=inputs)
    wrap_string = inputs.arg(index=2, name="wrapstring")
    separator_length = len(wrap_string) if isinstance(wrap_string, str) else 1
    # Two lines following each other hold more than one width between them.
    lines = 2 * len(inputs.value) // width + _line_count(text=inputs.value)
    return len(inputs.value) + lines * separator_length


# What `textwrap` never breaks a line inside of, unless it is longer than the width: a run of the spaces it
# knows, which are ASCII's, or of anything else.
_WRAPPED_CHUNK: Final = re.compile(r"[\t\n\x0b\x0c\r ]+|[^\t\n\x0b\x0c\r ]+")


def _wrapping_work(*, inputs: CostInputs) -> int:
    # textwrap cuts a word or a run of spaces longer than the width one piece at a time, copying the rest each
    # time, so this is spent at every call rather than only checked.
    text = inputs.value
    width = _wrap_width(inputs=inputs)
    if not isinstance(text, str) or not inputs.arg(index=1, name="break_long_words", default=True) or width >= len(text):
        return 0
    total = 0
    for chunk in _WRAPPED_CHUNK.finditer(text):
        chunk_length = chunk.end() - chunk.start()
        if chunk_length > width:
            total += chunk_length * (chunk_length // width)
            if total > inputs.limit:
                return total
    return total


def _replaced_filter(*, inputs: CostInputs) -> int:
    # The filter converts its value, `old` and `new` to text before it replaces.
    text = _value_text(value=inputs.value, limit=inputs.limit)
    old = _value_text(value=inputs.arg(index=0, name="old"), limit=inputs.limit)
    new = _value_text(value=inputs.arg(index=1, name="new"), limit=inputs.limit)
    if text is None or old is None or new is None:
        return inputs.limit + 1
    count = inputs.arg(index=2, name="count")
    return len(text) + _replacement_units(text=text, old=old, new=new, count=count, escaping=inputs.escaping or isinstance(inputs.value, Markup))


def _joined_filter(*, inputs: CostInputs) -> int:
    # The filter converts its separator to text.
    separator = _value_text(value=inputs.arg(index=0, name="d", default=""), limit=inputs.limit)
    if separator is None:
        return inputs.limit + 1
    return _joined_units(items=inputs.value, separator=separator, limit=inputs.limit, escaping=inputs.escaping)


def _formatted_filter(*, inputs: CostInputs) -> int:
    # The filter converts its value to text, which is the format string.
    template = _value_text(value=inputs.value, limit=inputs.limit)
    if template is None:
        return inputs.limit + 1
    return percent_format_units(template=template, arguments=inputs.kwargs or inputs.args, limit=inputs.limit, escaping=inputs.escaping)


def _batched(*, inputs: CostInputs) -> int:
    # The last batch is padded up to the batch size when a filler is given.
    line_count = inputs.arg(index=0, name="linecount", default=0)
    padding = line_count if isinstance(line_count, int) and inputs.arg(index=1, name="fill_with") is not None else 0
    return ELEMENT_UNITS * (2 * _length(value=inputs.value) + max(padding, 0))


def _sliced(*, inputs: CostInputs) -> int:
    # One list per slice, each padded by one filler when a filler is given.
    slices = inputs.arg(index=0, name="slices", default=0)
    return ELEMENT_UNITS * (_length(value=inputs.value) + 2 * max(slices if isinstance(slices, int) else 0, 0))


class _SummedSequences(NamedTuple):
    """What summing sequences makes: the elements it ends with, and those it copies on the way."""

    elements: int
    copied: int


def _summed_sequences(*, inputs: CostInputs) -> _SummedSequences | None:
    """What `sum(attribute, start)` adds up when it adds sequences, or None when the sum is of numbers."""
    start = inputs.arg(index=1, name="start", default=0)
    value = inputs.value
    if isinstance(start, (int, float)) or not isinstance(value, Collection):
        return None
    attribute = inputs.arg(index=0, name="attribute")
    path = _attribute_path(attribute=attribute)
    elements = _length(value=start)
    copied = 0
    for item in cast("Collection[Any]", value):
        elements += _length(value=_attribute_of(value=item, path=path, environment=inputs.environment))
        # Adding a sequence copies the running total.
        copied += elements
    return _SummedSequences(elements=elements, copied=copied)


def _summed(*, inputs: CostInputs) -> int:
    summed = _summed_sequences(inputs=inputs)
    if summed is None:
        return ELEMENT_UNITS * _length(value=inputs.value)
    return (8 + ELEMENT_UNITS) * summed.elements


def _summing_work(*, inputs: CostInputs) -> int:
    summed = _summed_sequences(inputs=inputs)
    if summed is None:
        return 0
    return 8 * (summed.copied + summed.elements)


def _url_linked(*, inputs: CostInputs) -> int:
    # Every word may become a link, which repeats the URL and carries the `target` and `rel` attributes.
    text = text_size(inputs.value, limit=inputs.limit)
    target = inputs.arg(index=2, name="target")
    rel = inputs.arg(index=3, name="rel")
    per_link = ELEMENT_UNITS + ESCAPE_FACTOR * (text_size(target, limit=inputs.limit) + text_size(rel, limit=inputs.limit))
    return 2 * ESCAPE_FACTOR * text + (text // 2 + 1) * per_link


# The characters `urlize` moves out of a link when they end a piece of its text, a word or the spaces between two, a `>`
# being escaped by then, and the shortest piece whose scan for them can cost more than the piece itself.
_LINK_TAIL: Final = re.compile(r"(?:[)>.,\n]|&gt;)+")
_SCANNED_PIECE: Final = re.compile(r"\S{16,}|\s{16,}")
_LINK_TAIL_ENDS: Final = (")", ">", ".", ",", "\n", "&gt;")
_LINK_BRACKETS: Final = (("(", ")"), ("<", ">"), ("&lt;", "&gt;"))


def _linking_work(*, inputs: CostInputs) -> int:
    """What `urlize` spends on the words of its text besides writing them.

    It looks for the punctuation ending a word, or the newline ending the spaces between two, from every character of
    the runs of them inside the piece, moves the
    brackets that balance those of the link out of that ending one at a time, copying it each time, and compares every
    piece of the text no other rule links, spaces included, with each of the extra schemes, which it first reads whole.
    """
    text = _value_text(value=inputs.value, limit=inputs.limit)
    if text is None:
        return inputs.limit + 1
    schemes = inputs.arg(index=4, name="extra_schemes")
    pieces = 2 * _count_any(text=text, characters=_ASCII_WHITESPACE if text.isascii() else _WHITESPACE) + 1
    total = 16 * pieces * _length(value=schemes)
    if isinstance(schemes, Collection) and not isinstance(schemes, str):
        for scheme in cast("Collection[object]", schemes):
            if total > inputs.limit:
                return total
            if isinstance(scheme, str):
                # A piece shorter than the scheme is told apart at once, so comparing it reads the text once at most.
                total += len(scheme) + min(pieces * len(scheme), len(text)) // 32
    for piece_match in _SCANNED_PIECE.finditer(text):
        word = piece_match.group()
        if not word.endswith(_LINK_TAIL_ENDS):
            continue
        tail_length = 0
        for tail in _LINK_TAIL.finditer(word):
            tail_length = tail.end() - tail.start()
            if tail.end() < len(word):
                # The search starts over at each character of the run, an escaped `>` counting as one.
                starts = tail_length - 3 * tail.group().count("&gt;")
                total += 16 * starts * starts
        ending = word[len(word) - tail_length :]
        for opening, closing in _LINK_BRACKETS:
            total += min(word.count(opening), ending.count(closing)) * tail_length // 16
        if total > inputs.limit:
            break
    return total


def _counted_words(*, inputs: CostInputs) -> int:
    # The words are found as a list before they are counted.
    text = _converted_text(inputs=inputs)
    return text + ELEMENT_UNITS * (text // 2 + 1)


def _attribute_path(*, attribute: Any) -> list[Any]:
    """The steps a filter's `attribute` argument takes from an item, as Jinja splits it: a text at its dots, a run of
    digits standing for a number, and any other value as one step.
    """
    if attribute is None:
        return []
    if isinstance(attribute, str):
        return [int(part) if part.isdigit() else part for part in attribute.split(".")]
    return [attribute]


def _attribute_of(*, value: Any, path: list[Any], environment: Any, default: Any = None) -> Any:
    """What a filter reads at `path` from `value`: a dict's item, a list's element or a pydantic model's field, read
    without running any code, and anything else read the way the filter itself reads it, through the environment's
    `getitem`, which applies the sandbox's checks and charges the read. Where nothing is found, `default` takes its
    place, and the path goes on from there as Jinja has it, or the value found last stands for the rest without one.
    """
    current: object = value
    for part in path:
        found: object = _MISSING
        if isinstance(current, dict) and isinstance(part, (str, int)):
            found = cast("dict[object, object]", current).get(part, _MISSING)
        elif isinstance(current, (list, tuple)) and isinstance(part, int):
            sequence = cast("Sequence[object]", current)
            found = sequence[part] if -len(sequence) <= part < len(sequence) else _MISSING
        elif isinstance(current, BaseModel) and isinstance(part, str) and vars(current).get(part) is not None:
            found = vars(current)[part]
        elif environment is not None:
            found = environment.getitem(current, part)
            if isinstance(found, Undefined):
                found = _MISSING
        if default is not None and isinstance(found, Undefined):
            # An undefined value the item holds is replaced as a missing one is.
            found = _MISSING
        if found is _MISSING:
            if default is None:
                return cast("object", current)
            found = default
        current = found
    return current


_MISSING: Final = object()


def _ordering_units(
    *,
    items: Any,
    attribute: Any,
    case_sensitive: Any,
    comparisons: Callable[..., int],
    limit: int,
    environment: Any = None,
    default: Any = None,
    splits_on_commas: bool = False,
) -> int:
    """What ordering `items` costs: `comparisons(n)` comparisons, each weighing the heaviest key.

    Keys that are not compared case-sensitively are lowered first, one copy each. `default` stands for the key of an
    item that lacks the attribute. With `splits_on_commas`, a text attribute names several, separated by commas: an
    item's key is then the list of them, compared one after the other.
    """
    if not isinstance(items, Collection):
        return STEP_UNITS
    collection = cast("Collection[Any]", items)
    count = len(collection)
    names: list[Any] = [attribute]
    path_units = 0
    if isinstance(attribute, str):
        # Splitting the attribute and reading each of its steps from every item is counted before either is done.
        name_count = attribute.count(",") + 1 if splits_on_commas else 1
        step_count = attribute.count(".") + name_count
        path_units = 2 * ELEMENT_UNITS * (step_count - 1) + ELEMENT_UNITS * count * (name_count - 1)
        if path_units + count * step_count * READ_UNITS > limit:
            return limit + 1
        names = attribute.split(",") if splits_on_commas else [attribute]
    paths = [_attribute_path(attribute=name) for name in names]
    heaviest = 0
    lowered = 0
    # Each key weighed is kept beside its weight, since one read by running code may live no longer than its read.
    weights: dict[int, tuple[Any, int]] = {}
    for item in collection:
        item_weight = 8 * (len(paths) - 1)
        for path in paths:
            key = _attribute_of(value=item, path=path, environment=environment, default=default)
            known = weights.get(id(key))
            if known is None:
                known = (key, compare_weight(key, limit=limit))
                weights[id(key)] = known
            item_weight += known[1]
            if not case_sensitive and isinstance(key, str):
                lowered += len(key)
        heaviest = max(heaviest, item_weight)
        if heaviest > limit or lowered > limit:
            return limit + 1
    return path_units + ELEMENT_UNITS * count + comparisons(count=count) * heaviest + lowered


def _sorting_comparisons(*, count: int) -> int:
    return count * math.ceil(math.log2(count)) if count > 1 else 0


def _scanning_comparisons(*, count: int) -> int:
    return count


def _grouping_comparisons(*, count: int) -> int:
    # A sort by the key, then one comparison per item to find where each group ends.
    return _sorting_comparisons(count=count) + count


def _sorting_work(*, inputs: CostInputs) -> int:
    # `sort(reverse, case_sensitive, attribute)`, the only ordering that takes several attributes.
    return _ordering_units(
        items=inputs.value,
        attribute=inputs.arg(index=2, name="attribute"),
        case_sensitive=inputs.arg(index=1, name="case_sensitive", default=False),
        comparisons=_sorting_comparisons,
        limit=inputs.limit,
        environment=inputs.environment,
        splits_on_commas=True,
    )


def _dict_sorting_work(*, inputs: CostInputs) -> int:
    # `dictsort(case_sensitive, by, reverse)`: the items are sorted by their key or by their value.
    value = inputs.value
    if not isinstance(value, Mapping):
        return STEP_UNITS
    mapping = cast("Mapping[Any, Any]", value)
    by = inputs.arg(index=1, name="by", default="key")
    return _ordering_units(
        items=list(mapping.values()) if by == "value" else list(mapping.keys()),
        attribute=None,
        case_sensitive=inputs.arg(index=0, name="case_sensitive", default=False),
        comparisons=_sorting_comparisons,
        limit=inputs.limit,
        environment=inputs.environment,
    )


def _grouping_work(*, inputs: CostInputs) -> int:
    # `groupby(attribute, default, case_sensitive)`: a sort by the attribute, then one comparison per item.
    return _ordering_units(
        items=inputs.value,
        attribute=inputs.arg(index=0, name="attribute"),
        case_sensitive=inputs.arg(index=2, name="case_sensitive", default=False),
        comparisons=_grouping_comparisons,
        limit=inputs.limit,
        environment=inputs.environment,
        default=inputs.arg(index=1, name="default"),
    )


def _extremum_work(*, inputs: CostInputs) -> int:
    # `min(case_sensitive, attribute)` and `max`: one comparison per item.
    return _ordering_units(
        items=inputs.value,
        attribute=inputs.arg(index=1, name="attribute"),
        case_sensitive=inputs.arg(index=0, name="case_sensitive", default=False),
        comparisons=_scanning_comparisons,
        limit=inputs.limit,
        environment=inputs.environment,
    )


def _deduplicating_work(*, inputs: CostInputs) -> int:
    # `unique(case_sensitive, attribute)`: every key is lowered unless the case counts, then hashed and
    # compared with the keys already seen, once each.
    return _ordering_units(
        items=inputs.value,
        attribute=inputs.arg(index=1, name="attribute"),
        case_sensitive=inputs.arg(index=0, name="case_sensitive", default=False),
        comparisons=_scanning_comparisons,
        limit=inputs.limit,
        environment=inputs.environment,
    )


def _rendered_text(*, inputs: CostInputs) -> int:
    """The text a filter renders its value to in a format of its own: an object of the run's data estimated without
    converting it (`data_text_bound`), since the filter converts it anyway, and charged for the time its conversion takes
    where the filter converts it (`jinja2_filters.py`); any other value as `str` would print it.
    """
    if is_data_object(value=inputs.value):
        return data_text_bound(inputs.value, limit=inputs.limit)
    return text_size(inputs.value, limit=inputs.limit)


def _formatted_text(*, inputs: CostInputs) -> int:
    """What the `format` filter renders: an object of the run's data, estimated before it is converted; any other
    value it returns as it is, or as the text of an enum member, so its result is charged once it is printed.
    """
    if is_data_object(value=inputs.value):
        return data_text_bound(inputs.value, limit=inputs.limit)
    return 0


def _rendered_with_images(*, inputs: CostInputs) -> int:
    # A list renders each of its items and joins them, so an item repeated a thousand times renders a
    # thousand times; a single value renders its own data once, estimated before it renders.
    value = inputs.value
    if not isinstance(value, (list, tuple)):
        return _rendered_text(inputs=inputs)
    memo: dict[int, int] = {}
    total = 0
    for item in cast("Sequence[Any]", value):
        total += ELEMENT_UNITS + text_size(item, limit=inputs.limit, memo=memo)
        if total > inputs.limit:
            return total
    return total


def _rounding_work(*, inputs: CostInputs) -> int:
    """What `round(precision, method)` spends on the power of ten it computes in full: `10 ** precision` to round up or
    down, and `10 ** -precision` to round an integer to a negative precision. Rounding up or down multiplies the value
    by that power, which repeats a sequence, so a value that is no number is refused before it.
    """
    method = inputs.arg(index=1, name="method", default="common")
    value_type = type(cast("object", inputs.value))
    if method != "common" and issubclass(value_type, Sequence):
        msg = f"The filter 'round' takes a number, not a value of type '{value_type.__name__}'."
        raise FilterArgumentError(msg)
    precision = inputs.arg(index=0, name="precision", default=0)
    if not isinstance(precision, int):
        return 0
    if method == "common":
        digits = -precision if precision < 0 and isinstance(inputs.value, int) else 0
    else:
        digits = abs(precision)
    # Measured: the time grows a little faster than the number of digits to the power of one and a half.
    return digits * math.isqrt(digits) // 4


_FILTERS: Final = cast("dict[str, Callable[..., Any]]", jinja2.filters.FILTERS)

# A filter that converts its value to text (`str(value)`) before working on it, estimated on that text so
# that a container is refused before it is converted, and charged for it whatever the result holds of it.
_CONVERTS_TO_TEXT: Final = OperationCost(estimate=_converted_text)

# The cost of every filter the environment can register, keyed by the filter function itself: Pipelex
# registers its own `format` under the name Jinja's has.
FILTER_COSTS: Final[dict[Callable[..., Any], OperationCost]] = {
    _FILTERS["abs"]: LINEAR,
    _FILTERS["attr"]: CONSTANT,
    _FILTERS["batch"]: OperationCost(estimate=_batched),
    _FILTERS["capitalize"]: _CONVERTS_TO_TEXT,
    _FILTERS["center"]: OperationCost(estimate=_centered),
    # `count` is `length`, and `len` reads no element.
    _FILTERS["count"]: CONSTANT,
    _FILTERS["default"]: OperationCost(reads_value=False, reads_arguments=False),
    _FILTERS["dictsort"]: OperationCost(estimate=_materialized, work=_dict_sorting_work),
    _FILTERS["escape"]: OperationCost(estimate=_escaped_text),
    _FILTERS["filesizeformat"]: LINEAR,
    _FILTERS["first"]: CONSTANT,
    _FILTERS["float"]: LINEAR,
    _FILTERS["forceescape"]: OperationCost(estimate=_escaped_text),
    _FILTERS["format"]: OperationCost(estimate=_formatted_filter),
    _FILTERS["groupby"]: OperationCost(estimate=_materialized, work=_grouping_work, materializes=True),
    _FILTERS["indent"]: OperationCost(estimate=_indented),
    _FILTERS["int"]: LINEAR,
    _FILTERS["items"]: LINEAR,
    _FILTERS["join"]: OperationCost(estimate=_joined_filter, materializes=True),
    _FILTERS["last"]: CONSTANT,
    _FILTERS["list"]: OperationCost(estimate=_materialized),
    _FILTERS["lower"]: _CONVERTS_TO_TEXT,
    _FILTERS["map"]: LINEAR,
    _FILTERS["max"]: OperationCost(work=_extremum_work, materializes=True),
    _FILTERS["min"]: OperationCost(work=_extremum_work, materializes=True),
    _FILTERS["pprint"]: OperationCost(work=_pprint),
    _FILTERS["random"]: CONSTANT,
    _FILTERS["reject"]: LINEAR,
    _FILTERS["rejectattr"]: LINEAR,
    _FILTERS["replace"]: OperationCost(estimate=_replaced_filter),
    _FILTERS["reverse"]: OperationCost(estimate=_reversed),
    _FILTERS["round"]: OperationCost(work=_rounding_work),
    _FILTERS["safe"]: OperationCost(estimate=_text),
    _FILTERS["select"]: LINEAR,
    _FILTERS["selectattr"]: LINEAR,
    _FILTERS["slice"]: OperationCost(estimate=_sliced),
    _FILTERS["sort"]: OperationCost(estimate=_materialized, work=_sorting_work, materializes=True),
    _FILTERS["string"]: OperationCost(estimate=_text),
    _FILTERS["striptags"]: OperationCost(estimate=_text, work=_stripping_tags_work),
    _FILTERS["sum"]: OperationCost(estimate=_summed, work=_summing_work, materializes=True),
    _FILTERS["title"]: _CONVERTS_TO_TEXT,
    _FILTERS["tojson"]: OperationCost(estimate=_tojson),
    _FILTERS["trim"]: OperationCost(estimate=_trimmed),
    _FILTERS["truncate"]: LINEAR,
    _FILTERS["unique"]: OperationCost(estimate=_materialized, work=_deduplicating_work, materializes=True),
    _FILTERS["upper"]: _CONVERTS_TO_TEXT,
    _FILTERS["urlencode"]: OperationCost(estimate=_url_encoded_text),
    _FILTERS["urlize"]: OperationCost(estimate=_url_linked, work=_linking_work),
    _FILTERS["wordcount"]: OperationCost(estimate=_counted_words),
    _FILTERS["wordwrap"]: OperationCost(estimate=_wrapped, work=_wrapping_work),
    _FILTERS["xmlattr"]: OperationCost(estimate=_escaped_text),
    # Each renders its value in a format of its own, a run's data object estimated before it is converted.
    text_format: OperationCost(estimate=_formatted_text),
    tag: OperationCost(estimate=_rendered_text),
    # Each conversion charges itself, by its source and its output (`markdown_parser.py` for HTML,
    # `markdown_formatting.py` for a document engine), once the value is converted to the text it reads.
    markdown_to_html: _CONVERTS_TO_TEXT,
    markdown_to_formatted: _CONVERTS_TO_TEXT,
    escape_script_tag: OperationCost(estimate=_script_tag_escaped),
    with_images: OperationCost(estimate=_rendered_with_images),
}

# The filters whose result is template arithmetic, capped like an operator's.
INTEGER_FILTERS: Final[frozenset[Callable[..., Any]]] = frozenset({_FILTERS["int"], _FILTERS["sum"]})


########################################################################################
# Tests
########################################################################################


class TestCost(NamedTuple):
    """How the budget treats a test: a comparison is charged like the operator it spells, and a test that looks its value
    up by name for hashing it.
    """

    comparison: str | None = None
    scans_text: bool = False
    hashes_value: bool = False


_TESTS: Final = cast("dict[str, Callable[..., Any]]", jinja2.tests.TESTS)
_EQUALITY: Final = TestCost(comparison="eq")
_ORDERING: Final = TestCost(comparison="lt")

TEST_COSTS: Final[dict[Callable[..., Any], TestCost]] = {
    **{
        _TESTS[name]: TestCost()
        for name in (
            "boolean",
            "callable",
            "defined",
            "divisibleby",
            "escaped",
            "even",
            "false",
            "float",
            "integer",
            "iterable",
            "mapping",
            "none",
            "number",
            "odd",
            "sameas",
            "sequence",
            "string",
            "true",
            "undefined",
        )
    },
    **{_TESTS[name]: TestCost(hashes_value=True) for name in ("filter", "test")},
    **{_TESTS[name]: _EQUALITY for name in ("==", "!=")},
    **{_TESTS[name]: _ORDERING for name in ("<", "<=", ">", ">=")},
    _TESTS["in"]: TestCost(comparison="in"),
    _TESTS["lower"]: TestCost(scans_text=True),
    _TESTS["upper"]: TestCost(scans_text=True),
}


########################################################################################
# Globals
########################################################################################


def lipsum_units(*, inputs: CostInputs) -> int:
    """Estimate `lipsum(n, html, min, max)`: `n` paragraphs of up to `max` words, each drawn at random and punctuated by
    two more draws, which takes about as long as a call.

    Every paragraph costs a step even when its bounds leave it no word, and the call spends the estimate
    rather than only checking it, since generating the text is work as well as an allocation.
    """
    paragraphs = inputs.arg(index=0, name="n", default=5)
    fewest = inputs.arg(index=2, name="min", default=20)
    most = inputs.arg(index=3, name="max", default=100)
    words = max(fewest if isinstance(fewest, int) else 0, most if isinstance(most, int) else 0, 0)
    return max(paragraphs if isinstance(paragraphs, int) else 0, 0) * (CALL_UNITS * words + ELEMENT_UNITS)
