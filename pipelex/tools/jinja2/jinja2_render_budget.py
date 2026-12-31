"""The budget a template render spends from, and the sizes it is charged in.

A sandbox limits what a template can reach, not what it can spend, and a template renders inside the
shared runner and worker processes, on their event loop, where no timeout can interrupt it: a render
never yields. So every render spends from one budget of **work units**, where a unit stands for roughly
one byte read or allocated, and the render stops with `RenderBudgetExceededError` the moment an
operation would overdraw it. One number bounds the CPU a render takes, since every step of work is
charged, the memory it takes, since every allocation is charged, and its output, which is allocated
like anything else.

An operation is charged for its inputs before it runs, for its result after it runs, and, when its
result can be much larger than its inputs, for an estimate of that result before it runs:

- Charging the inputs first means an operation never starts on inputs larger than what is left, so an
  operation whose result is a small multiple of its inputs overshoots by at most that multiple of what
  was left.
- Charging the result afterwards makes repeated steps add up: a string doubled in a loop is charged at
  every doubling.
- Estimating the result first stops a single step from allocating a gigabyte: `'x' * 10**9` is refused
  before it runs.

Where the charges are made, and the estimates, are in `jinja2_render_charging.py` and
`jinja2_render_costs.py`; the environment that applies them is `PipelexTemplateEnvironment`.

A render's budget is also its **active** budget while the render runs (`active_render_budget`), for the
work a template sets off in code that no hook reaches and that costs far more than the bytes it
produces: converting a Markdown value to HTML, which markupsafe does through `__html__` wherever a
value is escaped, is charged where it happens (`markdown_parser.py`), and converting an object of the run's data
to text is charged for its time before it runs, wherever a template sets it off (`charge_data_conversion`).
"""

from __future__ import annotations

import itertools
import re
import sys
from collections.abc import AsyncIterator, Iterator, Sized
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final, Generic, NamedTuple, TypeVar, cast

from jinja2.exceptions import TemplateError
from jinja2.runtime import LoopContext, Undefined
from jinja2.utils import Namespace
from markupsafe import Markup
from mthds.protocol.problem.registry import PipeTemplateBudgetExceededOperation
from pydantic import BaseModel
from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Callable, Collection, Generator, Iterable

# A render's budget unless the environment is given another: a few hundred megabytes allocated in
# total at the very worst, and well under a second of CPU.
DEFAULT_RENDER_BUDGET_UNITS: Final[int] = 128 * 1024 * 1024

# The flat cost of one step: a call, an operator, a filter, a test, a comparison, a printed value. It
# is what an empty loop body or a macro that renders nothing still costs, and it is set so that a step
# costs about as many units as the nanoseconds it takes, like the bytes the other charges count.
STEP_UNITS: Final[int] = 256

# The flat cost of a call a template makes, a method's or a macro's, which takes several steps' time.
CALL_UNITS: Final[int] = 1024

# The flat cost of one attribute or item a template reads (`value.name`, `value[key]`): the sandbox checks the name,
# whether the value reads that field from storage, and Jinja's own lookup, which together take about as long as a call.
READ_UNITS: Final[int] = 1024

# The cost of one element a template draws from an iterable or finds in a container it produced: a
# reference, plus the small object behind it when the element is new, and the time a loop takes to
# draw it.
ELEMENT_UNITS: Final[int] = 64

# The cost of converting one object of the run's data to text wherever it is referenced, and of each of its fields:
# the conversion dumps the object, walks its fields and writes their names and separators, which takes about four
# microseconds an object and under a microsecond a field, many times what the characters it writes count. Charged
# at the rate the Markdown conversion is (`MARKDOWN_UNITS_PER_CHARACTER`), so converting a value takes about as
# long, for the units it is charged, as converting Markdown does.
DATA_OBJECT_UNITS: Final[int] = 2048
DATA_FIELD_UNITS: Final[int] = 128

# The cost of weighing one container before a comparison and each element it holds (`compare_weight`), charged once for
# each container a walk enters: the walk takes about a microsecond a container and a tenth of one an element, however
# little comparing them weighs.
WEIGHED_CONTAINER_UNITS: Final[int] = 512
WEIGHED_ELEMENT_UNITS: Final[int] = 32

# The cost of the equality of an object of the run's data, a method of its own, besides what comparing its parts weighs.
_OBJECT_EQUALITY_UNITS: Final[int] = 64

# The cost, at every element a loop draws, of each node of the loop's body: what no hook charges in it, a test on a
# name, `and`, `or`, `not`, a conditional, still takes some time at every turn, so a loop's turn costs more the longer
# its body is (`loop_body_units`).
NODE_UNITS: Final[int] = 8

# The cost of converting one character of Markdown to HTML, or one cell of a table, which a render pays
# wherever a template sets the conversion off (`markdown_parser.py`): the `markdown` filter, or printing,
# joining or formatting a Markdown value in an HTML template. markdown-it-py takes up to about ten
# microseconds and five hundred bytes of tokens a character, and five microseconds and a kilobyte a table
# cell, so the charge stops a render at about 65,000 characters of Markdown under the default budget,
# which the slowest text measured converts in about six tenths of a second.
MARKDOWN_UNITS_PER_CHARACTER: Final[int] = 2048

# The factor by which escaping can grow a text: `'` becomes `&#39;` in HTML and `'` in JSON.
ESCAPE_FACTOR: Final[int] = 6

# The widest integer template arithmetic may produce. Multiplying huge integers costs more than their
# size suggests, and integers past 2**61 can be chosen to share a hash, which makes a set or a dict of
# them quadratic to build; 64 bits allows neither.
MAX_INT_BITS: Final[int] = 64

# The types whose storage `sys.getsizeof` measures in constant time; every other object counts a step.
_SIZED_TYPES: Final[tuple[type, ...]] = (str, bytes, bytearray, int, float, list, tuple, dict, set, frozenset)

# The types whose own storage is a few bytes whatever their length: a range, and the key, value and item
# views of a dict. A filter iterating one does as much work as on the list it stands for, so it is
# sized like that list, a pointer per element.
_EMPTY_DICT: Final[dict[object, object]] = {}
_VIEW_TYPES: Final[tuple[type, ...]] = (range, type(_EMPTY_DICT.keys()), type(_EMPTY_DICT.values()), type(_EMPTY_DICT.items()))
_POINTER_UNITS: Final = 8

# The exact types that are never lazy and never awaitable, checked first on the hot paths.
EAGER_TYPES: Final[frozenset[type]] = frozenset({str, Markup, int, float, bool, type(None), list, tuple, dict, set, frozenset, range})

# The values that hold no other, whatever a walk is measuring.
PLAIN_TYPES: Final[frozenset[type]] = frozenset({str, int, float, bool, type(None)})

# The key, value and item views of a dict, which print every element they show.
_DICT_VIEW_TYPES: Final[tuple[type, ...]] = (type(_EMPTY_DICT.keys()), type(_EMPTY_DICT.values()), type(_EMPTY_DICT.items()))

# The containers a template can build, fill or read a view of, whose elements a walk visits.
_CONTAINER_TYPES: Final[tuple[type, ...]] = (list, tuple, dict, set, frozenset, Namespace, *_DICT_VIEW_TYPES)

_ElementT = TypeVar("_ElementT")

# The family of an operation the budget refuses, which a refusal reports as its problem's `operation`: a sequence
# repeated (`*`), text padded or formatted to a width, text or items joined, work repeated step by step (a loop's
# draws, the reads, calls, comparisons and literals inside it), recursion, and what a render prints or converts to text.
BudgetKind = PipeTemplateBudgetExceededOperation


class RenderBudgetExceededError(TemplateError):
    """A template render tried to spend more than its budget allows.

    Raised from the hook that caught the overdraft, and turned into `Jinja2TemplateBudgetError` by the
    render functions. It derives from nothing a filter or Jinja's runtime catches on the way.

    `kind` is the family of the refused operation and `limit` the bound it passed, the budget's total in work units
    or, for an integer too wide, `MAX_INT_BITS`: the render functions give both as the problem's `operation` and
    `limit` parameters. Every refusal Pipelex raises sets them; a refusal built elsewhere may leave them unset.

    Its message names the refused operation, and a call by the method it called, which a template reaching it by
    `obj[key]` or `obj | attr(key)` names by a value of the run's data: `named` holds the names the message quotes and
    `anonymous_message` words it without them, and the render reporting the overdraft keeps the message only when the
    template's own source spells every name, as it does for the sandbox's `SandboxRefusalError`.
    """

    def __init__(
        self,
        message: str,
        *,
        named: tuple[str, ...] = (),
        anonymous_message: str | None = None,
        kind: PipeTemplateBudgetExceededOperation | None = None,
        limit: int | None = None,
    ) -> None:
        super().__init__(message)
        self.named = named
        self.anonymous_message = anonymous_message or message
        self.kind = kind
        self.limit = limit


class DescribedOperation(NamedTuple):
    """An operation the budget may refuse, described with the names it quotes, `text`, and without them, `anonymous_text`.

    A call is described by the callable it calls, whose name is the template's own when it reads it with a dot, but a
    value of the run's data when it reads it by `obj[key]` or `obj | attr(key)`: `named` holds the names `text` quotes.
    """

    text: str
    anonymous_text: str
    named: tuple[str, ...]


def describe_operation(*, operation: str | Callable[[], str | DescribedOperation]) -> DescribedOperation:
    """The operation a hook charges, its description built only now if the hook gave a function building it.

    A fixed description, such as `the operator '*'` or `the filter 'join'`, quotes no name a value supplied, so it reads
    the same with and without its names.
    """
    described = operation() if callable(operation) else operation
    if isinstance(described, DescribedOperation):
        return described
    return DescribedOperation(text=described, anonymous_text=described, named=())


class RenderBudget:
    """What is left of one render's budget. Every render gets its own, created with its context."""

    __slots__ = ("remaining", "total")

    def __init__(self, *, total: int) -> None:
        self.total = total
        self.remaining = total

    def charge(self, *, units: int, operation: str | Callable[[], str | DescribedOperation], kind: BudgetKind) -> None:
        """Spend `units`, or refuse the operation, of the family `kind`, if they are more than what is left."""
        if units > self.remaining:
            self._refuse(units=units, operation=operation, kind=kind)
        self.remaining -= units

    def afford(self, *, units: int, operation: str | Callable[[], str | DescribedOperation], kind: BudgetKind) -> None:
        """Refuse the operation, of the family `kind`, if its estimate is more than what is left, without spending anything."""
        if units > self.remaining:
            self._refuse(units=units, operation=operation, kind=kind)

    def _refuse(self, *, units: int, operation: str | Callable[[], str | DescribedOperation], kind: BudgetKind) -> None:
        described = describe_operation(operation=operation)
        preamble = f"Rendering the template would spend more than its budget of {self.total:,} work units"
        overdraft = f"needs about {units:,}, and {self.remaining:,} are left."
        msg = f"{preamble}: {described.text} {overdraft}"
        anonymous_msg = f"{preamble}: {described.anonymous_text} {overdraft}"
        raise RenderBudgetExceededError(msg, named=described.named, anonymous_message=anonymous_msg, kind=kind, limit=self.total)


_ACTIVE_RENDER_BUDGET: Final[ContextVar[RenderBudget | None]] = ContextVar("pipelex_active_render_budget", default=None)


def active_render_budget() -> RenderBudget | None:
    """The budget of the template render running now, or None outside any render."""
    return _ACTIVE_RENDER_BUDGET.get()


@contextmanager
def spending_from(*, budget: RenderBudget) -> Generator[None, None, None]:
    """Make `budget` the active one for the duration of a render, and the previous one again after it."""
    token = _ACTIVE_RENDER_BUDGET.set(budget)
    try:
        yield
    finally:
        _ACTIVE_RENDER_BUDGET.reset(token)


def refuse_int_result(*, bits: int, operation: str, kind: BudgetKind) -> None:
    """Refuse an integer result wider than `MAX_INT_BITS`, produced by an operation of the family `kind`."""
    if bits > MAX_INT_BITS:
        msg = (
            f"Rendering the template would produce an integer of about {bits:,} bits by {operation}; "
            f"template arithmetic stops at {MAX_INT_BITS} bits."
        )
        raise RenderBudgetExceededError(msg, kind=kind, limit=MAX_INT_BITS)


def check_int_result(*, value: object, operation: str, kind: BudgetKind) -> None:
    """Refuse `value` if it is an integer wider than `MAX_INT_BITS`."""
    if isinstance(value, int):
        refuse_int_result(bits=value.bit_length(), operation=operation, kind=kind)


def size_of(value: Any) -> int:
    """The bytes `value`'s own storage takes, taken in constant time; a flat cost for any other object."""
    if isinstance(value, _SIZED_TYPES):
        return sys.getsizeof(cast("object", value))
    if isinstance(value, _VIEW_TYPES):
        return _view_size(value=cast("Sized", value))
    return ELEMENT_UNITS


def _view_size(*, value: Sized) -> int:
    try:
        length = len(value)
    except OverflowError:
        # A range longer than a machine integer can count.
        return sys.maxsize
    return sys.getsizeof(value) + _POINTER_UNITS * length


def produced_size(value: Any) -> int:
    """What producing `value` cost: its own storage, plus a flat cost per element of a container."""
    size = size_of(value)
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        size += ELEMENT_UNITS * len(cast("Sized", value))
    return size


def is_lazy(value: object) -> bool:
    """Whether `value` produces its elements as it is iterated: an iterator, a generator, an async one.

    An undefined value and a loop's `loop` are neither, though Jinja gives the first an `__aiter__` and
    the second a `__next__`: wrapped, they would stop behaving as what they are.
    """
    if type(value) in EAGER_TYPES or isinstance(value, (Undefined, LoopContext)):
        return False
    return hasattr(value, "__aiter__") or (hasattr(value, "__next__") and hasattr(value, "__iter__"))


class ChargedIterator(Generic[_ElementT]):
    """An iterable that charges the render's budget for every element drawn from it.

    An element that already existed costs `ELEMENT_UNITS`; an element a lazy iterable produced on the
    way also costs its size.
    """

    __slots__ = ("_budget", "_charges_elements", "_element_units", "_iterator")

    def __init__(self, *, iterable: Iterable[_ElementT], budget: RenderBudget, element_units: int = ELEMENT_UNITS) -> None:
        self._budget = budget
        self._charges_elements = is_lazy(iterable)
        self._element_units = element_units
        self._iterator = iter(iterable)

    @property
    def element_units(self) -> int:
        """The units each element drawn costs, besides what a lazy iterable produced: a recursive loop's
        `loop(children)` charges its turns the same.
        """
        return self._element_units

    def __iter__(self) -> ChargedIterator[_ElementT]:
        return self

    def __next__(self) -> _ElementT:
        element = next(self._iterator)
        budget = self._budget
        units = self._element_units + produced_size(element) if self._charges_elements else self._element_units
        if units > budget.remaining:
            budget.charge(units=units, operation=_DRAWING, kind=BudgetKind.LOOP)
        budget.remaining -= units
        return element


class ChargedSizedIterator(ChargedIterator[_ElementT]):
    """A `ChargedIterator` over a sized iterable, whose length stays readable, so `loop.length` on a
    list does not have to exhaust it.
    """

    __slots__ = ("_length",)

    def __init__(self, *, iterable: Iterable[_ElementT], budget: RenderBudget, element_units: int = ELEMENT_UNITS) -> None:
        super().__init__(iterable=iterable, budget=budget, element_units=element_units)
        self._length = len(cast("Sized", iterable))

    def __len__(self) -> int:
        return self._length


class ChargedAsyncIterator(Generic[_ElementT]):
    """The async counterpart of `ChargedIterator`, for the async iterables Jinja's async filters return."""

    __slots__ = ("_budget", "_element_units", "_iterator")

    def __init__(self, *, iterable: AsyncIterable[_ElementT], budget: RenderBudget, element_units: int = ELEMENT_UNITS) -> None:
        self._budget = budget
        self._element_units = element_units
        self._iterator: AsyncIterator[_ElementT] = aiter(iterable)

    @property
    def element_units(self) -> int:
        """The units each element drawn costs, as `ChargedIterator.element_units`."""
        return self._element_units

    def __aiter__(self) -> ChargedAsyncIterator[_ElementT]:
        return self

    async def __anext__(self) -> _ElementT:
        element = await anext(self._iterator)
        self._budget.charge(units=self._element_units + produced_size(element), operation=_DRAWING, kind=BudgetKind.LOOP)
        return element


_DRAWING: Final = "drawing the next element of an iteration"


def charged_iterable(
    *, iterable: Any, budget: RenderBudget, element_units: int = ELEMENT_UNITS
) -> ChargedIterator[Any] | ChargedAsyncIterator[Any] | Undefined:
    """Wrap `iterable` so that drawing from it is charged, keeping it async when it is async.

    Each element drawn costs `element_units`, which a loop raises by what its body costs at every turn
    (`loop_body_units`). An undefined value is handed back as it is: it iterates as empty, or fails as Jinja would
    have it fail.
    """
    if isinstance(iterable, Undefined):
        return iterable
    if hasattr(iterable, "__aiter__"):
        return ChargedAsyncIterator(iterable=iterable, budget=budget, element_units=element_units)
    if isinstance(iterable, Sized):
        return ChargedSizedIterator(iterable=cast("Iterable[Any]", iterable), budget=budget, element_units=element_units)
    return ChargedIterator(iterable=iterable, budget=budget, element_units=element_units)


def loop_body_units(*, body_nodes: int) -> int:
    """What a loop's turn costs when its body holds `body_nodes` nodes: the element drawn, and a little per node."""
    return ELEMENT_UNITS + NODE_UNITS * body_nodes


_CHARGED_TYPES: Final = frozenset({ChargedIterator, ChargedSizedIterator, ChargedAsyncIterator})


def charged_if_lazy(*, value: Any, budget: RenderBudget) -> Any:
    """Wrap `value` in a charged iterable when it is lazy; hand anything else back as it is."""
    if type(value) in EAGER_TYPES or type(value) in _CHARGED_TYPES or not is_lazy(value):
        return value
    return charged_iterable(iterable=value, budget=budget)


# What `in` looks for when the template does not name it: `None` is a value a template can look for.
_UNKNOWN: Final = object()


class ComparedIterator(ChargedIterator[_ElementT]):
    """A `ChargedIterator` whose elements `in` compares one after the other with `left`, each comparison charged as its
    element is drawn: at most the lighter of the two, or the element's own weight when `left` is not known.

    It equals the iterable it wraps, which the next link of a chained comparison may compare it with.
    """

    __slots__ = ("_iterable", "_left_weight")

    def __init__(self, *, iterable: Iterable[_ElementT], budget: RenderBudget, left: object = _UNKNOWN) -> None:
        super().__init__(iterable=iterable, budget=budget)
        self._iterable = iterable
        self._left_weight = budget.total if left is _UNKNOWN else compare_weight(left, limit=budget.total)

    @override
    def __eq__(self, other: object) -> bool:
        compared: object = other._iterable if isinstance(other, ComparedIterator) else other  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return self._iterable is compared

    @override
    def __hash__(self) -> int:
        return hash(self._iterable)

    @override
    def __next__(self) -> _ElementT:
        element = super().__next__()
        limit = min(self._left_weight, self._budget.remaining)
        weight = compare_weight(element, limit=limit)
        self._budget.charge(units=min(weight, self._left_weight), operation=_DRAWING, kind=BudgetKind.LOOP)
        return element


def compared_if_lazy(*, value: Any, budget: RenderBudget, left: object = _UNKNOWN) -> Any:
    """Wrap `value`, which `in` looks through for `left`, when it is lazy; hand anything else back as it is."""
    if type(value) in EAGER_TYPES or not is_lazy(value):
        return value
    if hasattr(value, "__aiter__"):
        return charged_if_lazy(value=value, budget=budget)
    return ComparedIterator(iterable=value, budget=budget, left=left)


def _children(*, value: Any) -> Iterator[object] | None:
    """The elements a walk visits under `value`, or None when `value` is a leaf."""
    if isinstance(value, dict):
        return _dict_children(value=cast("dict[Any, Any]", value))
    if isinstance(value, (list, tuple, set, frozenset)):
        return iter(cast("Collection[Any]", value))
    if isinstance(value, _DICT_VIEW_TYPES):
        # An item view's pairs are temporaries a walk could not remember by identity: walk its dict.
        if isinstance(value, type(_EMPTY_DICT.items())):
            return _dict_children(value=cast("dict[Any, Any]", cast("Any", value).mapping))
        return iter(cast("Collection[Any]", value))
    if isinstance(value, Namespace):
        # A namespace prints as `<Namespace {...}>`, the dict of what the template stored in it.
        # A namespace answers any name with what was stored under it, except its own store.
        attrs: dict[str, Any] = getattr(value, "_Namespace__attrs", {})
        return iter((attrs,))
    return None


def _dict_children(*, value: dict[Any, Any]) -> Iterator[object]:
    # Keys and values separately, never `items()`, whose tuples are temporaries a walk could not
    # remember by identity.
    yield from value.keys()
    yield from value.values()


def _walk(
    *,
    root: object,
    leaf_units: Callable[[object], int],
    container_units: Callable[[object], int],
    limit: int,
    children: Callable[..., Iterator[object] | None] = _children,
    leaf_lines: Callable[[object], int] | None = None,
    indents: Callable[[object], Iterator[int]] | None = None,
) -> int:
    """Add up a value's units over the containers under it, without recursing and stopping past `limit`.

    Each container is totalled once and its total counted at every reference to it, so a list holding
    the same big string a hundred thousand times costs a hundred thousand times the string, while the
    walk visits the string once. A container reached again while it is being totalled is a cycle, which prints as a
    short mark such as `[...]`, and counts a step.

    What a container in a cycle prints as depends on where it is reached from: a container of the cycle already open
    is a mark there, and is printed in full anywhere else. Its total is therefore counted again only at the other
    references the same container holds to it, and taken again at any other. Taking it again is work the number of
    objects held does not bound, so the render running now is charged for it (`charge_text_conversion`), and the walk
    stops once it passes `limit`.

    A text that indents each line by the depth it sits at grows with its lines times their depth. `indents` gives what
    a container indents each of its elements by, in the order `children` gives them, and `leaf_lines` the lines a leaf
    is written on, a container adding the two its brackets take: every line under an element is then counted that
    indentation at every level above it. The two are given together or not at all.
    """
    totals: dict[int, int] = {}
    # The lines each value totalled is written on, kept only when `indents` is given.
    line_counts: dict[int, int] = {}
    # The frame each container in a cycle was last totalled from.
    cyclic: dict[int, list[Any]] = {}
    revisit_units = 0
    # The depth in `frames` of each container being totalled.
    in_progress: dict[int, int] = {}
    root_children = children(value=root)
    if root_children is None:
        return leaf_units(root)
    # Each frame is the container, the elements left to visit, and the running total; then, when `indents` is given,
    # the lines so far, the indentations of the elements left, and that of the element being visited; last, the depth of
    # the shallowest container reached again under it.
    frames: list[list[Any]] = [[root, root_children, container_units(root), 2, None if indents is None else indents(root), 0, sys.maxsize]]
    in_progress[id(root)] = 0
    while frames:
        frame = frames[-1]
        child = next(frame[1], _END)
        if child is _END:
            frames.pop()
            finished: object = frame[0]
            finished_total: int = frame[2]
            del in_progress[id(finished)]
            totals[id(finished)] = finished_total
            if not frames:
                return finished_total
            parent = frames[-1]
            if frame[6] <= len(frames):
                cyclic[id(finished)] = parent
                parent[6] = min(parent[6], frame[6])
            if indents is not None:
                line_counts[id(finished)] = frame[3]
                parent[3] += frame[3]
                parent[2] += parent[5] * frame[3]
            parent_total: int = parent[2] + finished_total
            parent[2] = parent_total
            if parent_total > limit:
                return parent_total
            continue
        child_id = id(child)
        known = totals.get(child_id)
        if indents is not None:
            frame[5] = next(frame[4])
        if child_id in cyclic and cyclic[child_id] is not frame:
            known = None
            del totals[child_id], cyclic[child_id]
            line_counts.pop(child_id, None)
            units = WEIGHED_CONTAINER_UNITS + WEIGHED_ELEMENT_UNITS * _weighed_element_count(value=child)
            revisit_units += units
            if revisit_units > limit:
                return revisit_units
            charge_text_conversion(units=units)
        if known is not None:
            frame[2] += known
        elif child_id in in_progress:
            # A model that holds itself is marked by the name of its class.
            frame[2] += ELEMENT_UNITS + len(type(child).__name__)
            frame[6] = min(frame[6], in_progress[child_id])
        else:
            grandchildren = None if type(child) in PLAIN_TYPES else children(value=child)
            if grandchildren is None:
                units = leaf_units(child)
                totals[child_id] = units
                frame[2] += units
                if leaf_lines is not None:
                    line_counts[child_id] = leaf_lines(child)
            else:
                in_progress[child_id] = len(frames)
                frames.append([child, grandchildren, container_units(child), 2, None if indents is None else indents(child), 0, sys.maxsize])
                continue
        if indents is not None:
            lines = line_counts.get(child_id, 1)
            frame[3] += lines
            frame[2] += frame[5] * lines
        running_total: int = frame[2]
        if running_total > limit:
            return running_total
    return 0


_END: Final = object()


def _int_text_size(*, value: int) -> int:
    # A decimal digit carries about 3.32 bits.
    return value.bit_length() * 10 // 33 + 2


_ESCAPED_SLICE: Final = 65536


def _escaped_text_length(*, text: str, limit: int, is_ascii: bool) -> int:
    """At most the length of `repr(text)`, or of `ascii(text)`, stopping once past `limit`."""
    if text.isascii() and text.isprintable():
        return len(text) + text.count("\\") + text.count("'") + 2
    # A character that does not print takes up to ten, `\U0001f600`, and for `ascii` any character outside ASCII: the text
    # is escaped a slice at a time, each apart from the quotes around it.
    convert = ascii if is_ascii else repr
    total = text.count("'") + 2
    for start in range(0, len(text), _ESCAPED_SLICE):
        total += len(convert(str(text[start : start + _ESCAPED_SLICE]))) - 2
        if total > limit:
            break
    return total


def _escaped_bytes_length(*, value: bytes | bytearray, limit: int) -> int:
    """At most the length of `repr(value)`, a byte that does not print taking up to four characters, stopping once past
    `limit`: escaped a slice at a time, like a text.
    """
    total = len("bytearray(b'')")
    for start in range(0, len(value), _ESCAPED_SLICE):
        part = bytes(value[start : start + _ESCAPED_SLICE])
        # The quotes around the whole may differ from those around a slice, which then escapes no quote.
        total += len(repr(part)) - len("b''") + part.count(b"'")
        if total > limit:
            break
    return total


def _repr_leaf_size(value: Any, *, limit: int, is_ascii: bool) -> int:
    """The length of `repr(value)`, or of `ascii(value)`, for an element inside a printed container."""
    if isinstance(value, str):
        # Markup prints inside its class name.
        return _escaped_text_length(text=value, limit=limit, is_ascii=is_ascii) + (8 if isinstance(value, Markup) else 0)
    if isinstance(value, (bytes, bytearray)):
        return _escaped_bytes_length(value=value, limit=limit)
    if isinstance(value, bool) or value is None:
        return 5
    if isinstance(value, int):
        return _int_text_size(value=value)
    if isinstance(value, float):
        return 24
    if isinstance(value, Undefined):
        return 16
    return len(repr(value))


# The containers that print their elements alone, without the name of their class.
_UNNAMED_CONTAINER_TYPES: Final[frozenset[type]] = frozenset({list, tuple, dict, set, frozenset, Namespace, *_DICT_VIEW_TYPES})


def _names_length(*, names: str) -> int:
    """At most the length of `names`, written one after the other, where a letter outside ASCII may be written as its
    escape, as JSON and `ascii` write it.
    """
    return len(names) if names.isascii() else json_string_length(names)


def _container_names_size(*, value: object) -> int:
    """The length of the names a container's printed form writes: its class's, and those of a named tuple's fields."""
    kind = type(value)
    if kind in _UNNAMED_CONTAINER_TYPES:
        return 0
    field_names: tuple[str, ...] = getattr(kind, "_fields", ()) if isinstance(value, tuple) else ()
    # A subclass of a list or of a dict may print its name around its brackets, and what it was made with.
    return _names_length(names=kind.__name__ + "".join(field_names)) + ELEMENT_UNITS + 3 * len(field_names)


def _model_names_size(*, model: BaseModel) -> int:
    """The length of the names a model's text writes: its class's and those of its declared fields, whichever of a field's
    name and its alias is written. The names of its extra fields are counted with their values (`_model_parts`).
    """
    kind = type(model)
    size = _names_length(names=kind.__name__ + "".join(vars(model)))
    if kind.model_config.get("serialize_by_alias"):
        size += _names_length(names="".join(field.serialization_alias or "" for field in kind.model_fields.values()))
    return size


def _repr_container_size(value: Any) -> int:
    """What a container's printed form adds to its elements: brackets, separators, a class name."""
    if isinstance(value, Namespace):
        return 13
    if isinstance(value, _DICT_VIEW_TYPES):
        # `dict_items([('k', 'v')])`: the view's name and brackets, and a pair's parentheses and separators.
        return 16 + 6 * len(cast("Sized", value))
    if not isinstance(value, (list, tuple, dict, set, frozenset)):
        return 0
    length = len(cast("Sized", value))
    brackets = 2 + 4 * length if isinstance(value, dict) else 11 + 2 * length
    return brackets + _container_names_size(value=cast("object", value))


def escaped_length(text: str) -> int:
    """The exact length of `markupsafe.escape(text)`: `&`, `"` and `'` grow by four, `<` and `>` by three."""
    return len(text) + 4 * (text.count("&") + text.count('"') + text.count("'")) + 3 * (text.count("<") + text.count(">"))


_CONTROL_CHARACTERS: Final[dict[int, None]] = dict.fromkeys(range(32))


def json_string_length(text: str) -> int:
    r"""At most the length of `text` dumped as a JSON string by Jinja's `tojson`.

    A control character is escaped as `\u00XX` and `<`, `>`, `&` and `'` as `\u003c` and the like; a
    quote and a backslash take one more backslash; a character outside ASCII takes one or two `\uXXXX`.
    """
    non_ascii = 0 if text.isascii() else len(text) - len(text.encode("ascii", "ignore"))
    controls = len(text) - len(text.translate(_CONTROL_CHARACTERS))
    html_sensitive = text.count("<") + text.count(">") + text.count("&") + text.count("'")
    return 2 + len(text) + text.count('"') + text.count("\\") + 5 * (controls + html_sensitive) + 11 * non_ascii


def is_data_object(*, value: object) -> bool:
    """Whether `value` is an object of the run's data: neither text, a number, nothing, an undefined value
    nor a container a template can build.
    """
    return not isinstance(value, (str, int, float, type(None), Undefined, *_CONTAINER_TYPES))


# The method by which a wrapper of the run's data, such as a stuff artefact, names the data its text is rendered
# from, called on its class so that no attribute routing of the instance answers it. A private name, which the template
# sandbox refuses to read.
RENDERED_DATA_HOOK: Final = "_rendered_data"


def _data_children(*, value: object) -> Iterator[object] | None:
    """The parts of a value of the run's data its text is rendered from, or None when it is a leaf.

    A wrapper gives the data it renders (`RENDERED_DATA_HOOK`); a content whose value lives in storage, and a composite,
    the dict its rendering reads in place of its fields (`rendered_value_form`); a pydantic model, its fields; a container, its
    elements. Every hook is looked up on the value's class, never on the value.
    """
    value_type = type(value)
    rendered_data = getattr(value_type, RENDERED_DATA_HOOK, None)
    if rendered_data is not None:
        return iter((rendered_data(value),))
    rendered_value_form = getattr(value_type, "rendered_value_form", None)
    if rendered_value_form is not None:
        return _dict_children(value=cast("dict[Any, Any]", rendered_value_form(value)))
    if isinstance(value, BaseModel):
        return _model_parts(model=value)
    return _children(value=value)


def _model_parts(*, model: BaseModel) -> Iterator[object]:
    """The values a model holds: its fields, and the extra fields pydantic keeps apart from them, where a composite
    holds its parts, with their names, which are the run's data like their values.
    """
    extra = model.model_extra
    return itertools.chain(vars(model).values(), _dict_children(value=extra) if extra else ())


def _model_part_count(*, model: BaseModel) -> int:
    return len(vars(model)) + len(model.model_extra or ())


def _data_leaf_units(value: Any) -> int:
    if isinstance(value, (str, bytes, bytearray)):
        return len(cast("Sized", value))
    if isinstance(value, bool) or value is None:
        return 5
    if isinstance(value, int):
        return _int_text_size(value=value)
    if isinstance(value, float):
        return 24
    if isinstance(value, Undefined):
        return 0
    # A date, an enum member, a decimal: a value whose text is its own, short and taken in one step. A JSON or a Markdown
    # rendering may write it as an object of a few fields, the name of its class and of its module among them.
    kind = type(cast("object", value))
    return len(str(cast("object", value))) + len(kind.__name__) + len(kind.__module__) + _DATA_LEAF_OBJECT_UNITS


# The names and the separators written around a date or an enum member rendered as an object.
_DATA_LEAF_OBJECT_UNITS: Final[int] = 128


def _data_container_units(value: Any) -> int:
    # A field's separators, a list's bullet, a table's cell: what a rendering writes around each part, besides the names
    # a model and its fields have.
    if isinstance(value, BaseModel) and getattr(type(value), RENDERED_DATA_HOOK, None) is None:
        return ELEMENT_UNITS * (1 + _model_part_count(model=value)) + _model_names_size(model=value)
    if isinstance(value, (list, tuple, dict, set, frozenset, *_DICT_VIEW_TYPES)):
        return ELEMENT_UNITS * len(cast("Sized", value)) + _container_names_size(value=cast("object", value))
    return ELEMENT_UNITS


# The widest indentation a rendering of the run's data adds to a line for each container it sits in: four spaces in a
# JSON dump, two in a Markdown list.
_DATA_INDENT: Final[int] = 4


# The lines a date or an enum member rendered as an object is written on.
_DATA_LEAF_OBJECT_LINES: Final[int] = 8


def _data_leaf_lines(value: Any) -> int:
    if isinstance(value, str):
        return value.count("\n") + 1
    return 1 if type(value) in PLAIN_TYPES else _DATA_LEAF_OBJECT_LINES


def _data_indents(container: object) -> Iterator[int]:
    # A wrapper renders its data as it is, at the depth it sits at itself.
    return itertools.repeat(0 if getattr(type(container), RENDERED_DATA_HOOK, None) is not None else _DATA_INDENT)


def data_text_bound(value: object, *, limit: int) -> int:
    """Estimate the length of the text an object of the run's data renders to, without converting it, stopping past `limit`.

    A content renders every part it holds wherever it holds it, so a part held under several fields, as a construct
    step's output holds its source content under each field that reads it, is rendered once per field, and a chain of
    such steps renders exponentially more text than it holds objects. The estimate follows the rendering: each part is
    totalled once and counted at every reference to it (see `_walk`), so it takes time proportional to the objects
    held, while its total grows like the text, and a conversion too long for the budget is refused before it starts.
    Every line is counted with the indentation of the containers it sits in, which a deeply nested value repeats on
    each of its lines.
    """
    return _walk(
        root=value,
        leaf_units=_data_leaf_units,
        container_units=_data_container_units,
        limit=limit,
        children=_data_children,
        leaf_lines=_data_leaf_lines,
        indents=_data_indents,
    )


def _no_units(value: object) -> int:  # ruff: ignore[unused-function-argument]
    return 0


def _conversion_container_units(value: Any) -> int:
    # Converting an object dumps it and walks its fields; a list or a dict, its elements.
    if isinstance(value, BaseModel) and getattr(type(value), RENDERED_DATA_HOOK, None) is None:
        return DATA_OBJECT_UNITS + DATA_FIELD_UNITS * _model_part_count(model=value)
    if isinstance(value, (list, tuple, dict, set, frozenset, *_DICT_VIEW_TYPES)):
        return ELEMENT_UNITS * len(cast("Sized", value))
    return ELEMENT_UNITS


def data_conversion_units(value: object, *, limit: int) -> int:
    """Estimate the time converting an object of the run's data to text takes, in units, without converting it, stopping
    past `limit`.

    The conversion takes microseconds an object and under a microsecond a field (`DATA_OBJECT_UNITS`,
    `DATA_FIELD_UNITS`), many times what the characters it writes count, which the text it produces is charged for
    separately. Like `data_text_bound`, each part is totalled once and counted at every reference to it.
    """
    return _walk(root=value, leaf_units=_no_units, container_units=_conversion_container_units, limit=limit, children=_data_children)


_CONVERTING: Final = "converting a value of the run's data to text"
_CONVERTING_VALUE: Final = "converting a value to text"


def charge_text_conversion(*, units: int, kind: BudgetKind = BudgetKind.OUTPUT) -> None:
    """Charge the render running now for a text of `units` characters that an operation converts a value to on its way.

    An operation's result is charged once it exists, and tells nothing of a text the operation built and then cut or
    counted, such as the list behind `'%.0s' % items`. Outside any render nothing is charged.
    """
    budget = active_render_budget()
    if budget is not None:
        budget.charge(units=units, operation=_CONVERTING_VALUE, kind=kind)


def charge_data_conversion(*, value: object, budget: RenderBudget | None = None) -> None:
    """Charge the time converting `value`, an object of the run's data, takes (`data_conversion_units`), before it runs.

    Charged to `budget`, or to the render running now, by every operation that converts such a value: printing it, a
    filter rendering it in a format of its own, and an estimate converting it to measure or read its text. A
    conversion that would take longer than what is left is refused before it starts; outside any render nothing is
    charged.
    """
    charged_budget = budget if budget is not None else active_render_budget()
    if charged_budget is None:
        return
    units = data_conversion_units(value, limit=charged_budget.remaining)
    charged_budget.charge(units=units, operation=_CONVERTING, kind=BudgetKind.OUTPUT)


def _data_text_size(*, value: object, limit: int, memo: dict[int, int] | None) -> int:
    # An object of the run's data is first estimated without converting it (`data_text_bound`), so that one rendering
    # to far more text than what is left is refused before it is converted; within the budget it is converted to count
    # its text exactly, which is the conversion the operation being estimated makes. The memo converts an object
    # repeated a thousand times once, but the operation converts it at every occurrence, so the conversion's time is
    # charged at every occurrence.
    known = memo.get(id(value)) if memo is not None else None
    if known is None:
        bound = data_text_bound(value, limit=limit)
        if bound > limit:
            if memo is not None:
                memo[id(value)] = bound
            return bound
    elif known > limit:
        return known
    charge_data_conversion(value=value)
    if known is None:
        known = len(str(value))
        if memo is not None:
            memo[id(value)] = known
    return known


def repr_size(value: Any, *, limit: int, is_ascii: bool = False) -> int:
    """Estimate the length of `repr(value)`, or of `ascii(value)`, stopping once past `limit`."""
    if not isinstance(value, str):
        # What a list holding the value prints it as.
        return _container_text_size(value=[value], limit=limit, is_ascii=is_ascii)
    return _escaped_text_length(text=value, limit=limit, is_ascii=is_ascii)


def text_size(value: Any, *, limit: int, memo: dict[int, int] | None = None) -> int:
    """Estimate the length of `str(value)`, stopping once past `limit`.

    A string's length is exact. A container prints the `repr` of its elements, so it is walked (see
    `_walk`), and an element that is neither a string, a number nor a container counts the length of
    its own `repr`, taken once. An object of the run's data at the top level is estimated first, then converted
    when the estimate fits under `limit`, once per `memo` (see `_data_text_size`); one inside a container is never
    converted to be measured, since its `repr` can be as long as its text: it is estimated like its text
    (`data_text_bound`), and the time its `repr` takes is charged at every place the container holds it.
    """
    if isinstance(value, str):
        return len(value)
    if isinstance(value, Undefined):
        return 0
    if isinstance(value, bool) or value is None:
        return 5
    if isinstance(value, int):
        return _int_text_size(value=value)
    if isinstance(value, float):
        return 24
    if not isinstance(value, _CONTAINER_TYPES):
        return _data_text_size(value=cast("object", value), limit=limit, memo=memo)
    return _container_text_size(value=cast("object", value), limit=limit, is_ascii=False)


def _container_text_size(*, value: object, limit: int, is_ascii: bool) -> int:
    """The length of the text a container prints as, each text it holds written as its `repr`, or as its `ascii`."""
    held_models: list[object] = []
    size = _walk(
        root=value,
        leaf_units=lambda leaf: _held_leaf_size(leaf=leaf, limit=limit, is_ascii=is_ascii, held_models=held_models),
        container_units=_repr_container_size,
        limit=limit,
    )
    if held_models and size <= limit:
        _charge_held_data_models(value=value, limit=limit)
    return size


def _held_leaf_size(*, leaf: Any, limit: int, is_ascii: bool, held_models: list[object]) -> int:
    """The length of a container's element as the container prints it, an object of the run's data estimated like its text
    (`data_text_bound`), never converted to be measured, and noted in `held_models`.
    """
    if isinstance(leaf, BaseModel):
        held_models.append(leaf)
        # Walked by its fields, as its `repr` reads them, never by the text it renders, which a value kept in storage
        # holds only once loaded.
        return _walk(
            root=leaf,
            leaf_units=lambda part: _repr_leaf_size(part, limit=limit, is_ascii=is_ascii),
            container_units=_data_container_units,
            limit=limit,
            children=_compare_children,
        )
    return _repr_leaf_size(leaf, limit=limit, is_ascii=is_ascii)


def _charge_held_data_models(*, value: object, limit: int) -> None:
    """Charge the time converting the models of the run's data a container holds takes, at every place it holds them."""
    budget = active_render_budget()
    if budget is None:
        return
    units = _walk(
        root=value,
        leaf_units=lambda leaf: _repr_conversion_units(leaf=leaf, limit=limit),
        container_units=_no_units,
        limit=limit,
    )
    budget.charge(units=units, operation=_CONVERTING, kind=BudgetKind.OUTPUT)


# A line break of `str.splitlines()` followed by more white space, `\r\n` counting as one break.
_BREAK_BEFORE_SPACE: Final = re.compile(r"(?!\r\n)[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029](?=\s)")


def _printed_lines(value: Any) -> int:
    """At most the lines `pprint` prints a leaf on: it may break a text after each run of spaces, and after each line
    break inside one, and bytes every four.
    """
    if isinstance(value, str):
        return len(value.split()) + len(_BREAK_BEFORE_SPACE.findall(value)) + 1
    return len(cast("Sized", value)) // 4 + 1 if isinstance(value, (bytes, bytearray)) else 1


def _printed_indents(container: object) -> Iterator[int]:
    if not isinstance(container, dict):
        # A frozen set is indented past its name.
        return itertools.repeat(len("frozenset({"))
    keys = cast("dict[object, object]", container)
    # `_dict_children` gives the keys, then the values: an item's value starts past its key and the colon after it.
    return itertools.chain(itertools.repeat(0, len(keys)), (repr_size(key, limit=sys.maxsize) + 3 for key in keys))


def key_indentation_units(value: object, *, limit: int) -> int:
    """Estimate the indentation `pprint` writes past the keys of the dicts in `value`, stopping past `limit`: a line
    under an item of a dict starts past that item's key, whatever its length, and past those above it.
    """
    return _walk(root=value, leaf_units=_no_units, container_units=_no_units, limit=limit, leaf_lines=_printed_lines, indents=_printed_indents)


def json_indentation_units(value: object, *, indent: int, limit: int) -> int:
    """Estimate the indentation an indented JSON dump of `value` writes, stopping past `limit`: each element starts a line
    of its own, indented by `indent` at every level above it.
    """
    return _walk(
        root=value,
        leaf_units=_no_units,
        container_units=_no_units,
        limit=limit,
        leaf_lines=_one_line,
        indents=lambda _container: itertools.repeat(indent),
    )


def _one_line(value: object) -> int:  # ruff: ignore[unused-function-argument]
    return 1


def _repr_conversion_units(*, leaf: Any, limit: int) -> int:
    """The time taking the `repr` of a container's element takes: a model's, walked by its fields as `repr` reads them."""
    if not isinstance(leaf, BaseModel):
        return 0
    return _walk(root=leaf, leaf_units=_no_units, container_units=_conversion_container_units, limit=limit, children=_compare_children)


def _compare_children(*, value: object) -> Iterator[object] | None:
    # Two pydantic models are equal when their fields are, so a model is walked like a dict of its fields, and a wrapper
    # with an equality of its own compares the data it wraps.
    if isinstance(value, BaseModel):
        return _model_parts(model=value)
    value_type = type(value)
    rendered_data = getattr(value_type, RENDERED_DATA_HOOK, None)
    if rendered_data is not None and value_type.__eq__ is not object.__eq__:
        return iter((rendered_data(value),))
    return _children(value=value)


def _compare_leaf_units(value: Any) -> int:
    if isinstance(value, (str, bytes, bytearray)):
        return len(cast("Sized", value))
    # A number, nothing, an undefined value, or an object whose equality is its own: a step. An
    # object's `repr` is never taken, since the comparison would not take it.
    return 8


def _compare_container_units(value: Any) -> int:
    if isinstance(value, Namespace):
        return 8
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return 8 * len(cast("Sized", value))
    if isinstance(value, BaseModel):
        return _OBJECT_EQUALITY_UNITS + 8 * _model_part_count(model=value)
    if isinstance(value, _DICT_VIEW_TYPES):
        return 0
    # A wrapper of the run's data, whose equality compares what it wraps.
    return _OBJECT_EQUALITY_UNITS


def _weighed_element_count(*, value: Any) -> int:
    """The elements a comparison's walk visits under a container (`_compare_children`)."""
    if isinstance(value, BaseModel):
        return _model_part_count(model=value)
    return len(cast("Sized", value)) if isinstance(value, (list, tuple, dict, set, frozenset, *_DICT_VIEW_TYPES)) else 1


_COMPARING: Final = "a comparison"


def _weighed_container_units(*, value: object, limit: int, budget: RenderBudget | None) -> int:
    """What a container adds to a comparison's weight, going through it charged to `budget` before its elements are visited."""
    units = _compare_container_units(value)
    if budget is not None:
        # A container already past the limit is left after its first element.
        visited = _weighed_element_count(value=value) if units <= limit else 1
        budget.charge(units=WEIGHED_CONTAINER_UNITS + WEIGHED_ELEMENT_UNITS * visited, operation=_COMPARING, kind=BudgetKind.LOOP)
    return units


def compare_weight(value: Any, *, limit: int) -> int:
    """Estimate what comparing `value` with another value can cost, stopping once past `limit`.

    A string costs its length, since two strings of the same length are compared character by
    character; a container costs a reference per element plus the weight of each element, counted at
    every reference, since comparing two containers compares their elements in turn. A pydantic model
    is a container of its fields, whose equality costs a little of its own.

    Weighing a container takes longer than comparing one that holds little, so the render running now is charged for
    each container the walk enters, before its elements are visited, besides the weight its caller charges.
    """
    if type(value) in PLAIN_TYPES:
        return _compare_leaf_units(value)
    budget = active_render_budget()
    return _walk(
        root=value,
        leaf_units=_compare_leaf_units,
        container_units=lambda container: _weighed_container_units(value=container, limit=limit, budget=budget),
        limit=limit,
        children=_compare_children,
    )
