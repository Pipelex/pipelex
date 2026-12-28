"""Where a render is charged: the hooks `PipelexTemplateEnvironment` installs, and the budget they share.

Every render gets its own `RenderBudget` with its context (`BudgetedContext`), and every hook below
reaches it through that context. The template (`BudgetedTemplate`) also makes it the active budget while
the render runs, for the work a template sets off where no hook reaches (`active_render_budget`):

- **Calls and operators.** The sandbox's `call` and `call_binop` hooks hand over to `charged_call` and
  `charged_binop`.
- **Filters and tests.** Every filter and test registered on the environment is wrapped by
  `charged_filter` and `charged_test` before a template compiles (`charge_registered_functions`),
  which refuses a function the cost tables do not classify.
- **Printing.** `{{ value }}` goes through the environment's `finalize`, built by `make_charged_finalize`,
  and a `{% filter %}` block's result through `printed_block`, which prints it the same way.
- **What no hook reaches.** Loops, `~`, comparisons, slices, static text and a filter block's result
  compile to plain Python, so the environment rewrites the parsed template (`jinja2_render_rewrite.py`)
  to route each through one of the internal filters defined here.

The rule each hook applies is in `jinja2_render_budget.py`, and the estimates in `jinja2_render_costs.py`.
"""

from __future__ import annotations

import functools
import inspect
import operator
from typing import TYPE_CHECKING, Any, Final, cast

from jinja2 import pass_context
from jinja2.environment import Template
from jinja2.runtime import Context, LoopContext, Macro, Undefined, markup_join, str_join
from jinja2.sandbox import SandboxedEscapeFormatter, SandboxedFormatter, safe_range
from jinja2.utils import Namespace, generate_lorem_ipsum
from markupsafe import Markup, escape
from typing_extensions import override

from pipelex.tools.jinja2.jinja2_render_budget import (
    CALL_UNITS,
    DEFAULT_RENDER_BUDGET_UNITS,
    EAGER_TYPES,
    ELEMENT_UNITS,
    ESCAPE_FACTOR,
    NODE_UNITS,
    PLAIN_TYPES,
    RENDERED_DATA_HOOK,
    STEP_UNITS,
    BudgetKind,
    DescribedOperation,
    RenderBudget,
    charge_data_conversion,
    charged_if_lazy,
    charged_iterable,
    check_int_result,
    compare_weight,
    compared_if_lazy,
    data_text_bound,
    describe_operation,
    is_data_object,
    loop_body_units,
    produced_size,
    refuse_int_result,
    repr_size,
    size_of,
    spending_from,
    text_size,
)
from pipelex.tools.jinja2.jinja2_render_costs import (
    FILTER_COSTS,
    INTEGER_FILTERS,
    LINEAR,
    PLAIN_VALUE_METHOD_COSTS,
    TEST_COSTS,
    CostInputs,
    OperationCost,
    comparison_units,
    elements_hash_units,
    escaped_text_size,
    format_field_units,
    hash_units,
    lipsum_units,
    percent_format_units,
)
from pipelex.tools.jinja2.textual_list import FILTERS_GIVEN_THE_TEXT, TextualList

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence, Sized

    from jinja2.environment import Environment

# The key a render's budget is kept under among its context's variables. It is no identifier, so no
# template can name it, and an included template, whose context is built from its includer's
# variables, shares it.
RENDER_BUDGET_KEY: Final = "pipelex:render-budget"


class BudgetedContext(Context):
    """A render's context, carrying the budget the render spends from."""

    def __init__(
        self,
        environment: Environment,
        parent: dict[str, Any],
        name: str | None,
        blocks: dict[str, Callable[[Context], Any]],
        **kwargs: Any,
    ) -> None:
        super().__init__(environment, parent, name, blocks, **kwargs)
        budget = parent.get(RENDER_BUDGET_KEY)
        if not isinstance(budget, RenderBudget):
            total: int = getattr(environment, "render_budget_units", DEFAULT_RENDER_BUDGET_UNITS)
            budget = RenderBudget(total=total)
            self.vars[RENDER_BUDGET_KEY] = budget
        self.render_budget: RenderBudget = budget


def _with_render_budget(*, environment: Environment, variables: dict[str, Any]) -> RenderBudget:
    """The budget of the render about to start with `variables`, put among them for its context to find."""
    budget = variables.get(RENDER_BUDGET_KEY)
    if not isinstance(budget, RenderBudget):
        total: int = getattr(environment, "render_budget_units", DEFAULT_RENDER_BUDGET_UNITS)
        budget = RenderBudget(total=total)
        variables[RENDER_BUDGET_KEY] = budget
    return budget


class BudgetedTemplate(Template):
    """A template whose render makes its budget the active one (`spending_from`) while it runs.

    The hooks reach the budget through the render's context; the active budget is for code that no hook
    reaches and that has no context, such as markupsafe calling a Markdown value's `__html__`. A render
    started with `generate` or `stream` has no active budget, since its output is produced as its caller
    iterates; Pipelex renders only with `render` and `render_async`.
    """

    @override
    def render(self, *args: Any, **kwargs: Any) -> str:
        variables: dict[str, Any] = dict(*args, **kwargs)
        with spending_from(budget=_with_render_budget(environment=self.environment, variables=variables)):
            return super().render(variables)

    @override
    async def render_async(self, *args: Any, **kwargs: Any) -> str:
        variables: dict[str, Any] = dict(*args, **kwargs)
        with spending_from(budget=_with_render_budget(environment=self.environment, variables=variables)):
            return await super().render_async(variables)


def render_budget_of(context: Context) -> RenderBudget:
    """The budget of the render `context` belongs to."""
    try:
        return cast("BudgetedContext", context).render_budget
    except AttributeError:
        msg = f"A Pipelex template renders with a '{BudgetedContext.__name__}', not a '{type(context).__name__}'"
        raise TypeError(msg) from None


def _inputs_units(*, values: tuple[Any, ...], keywords: dict[str, Any], step: int = STEP_UNITS) -> int:
    units = step
    for value in values:
        units += size_of(value)
    for value in keywords.values():
        units += size_of(value)
    return units


def _walked_arguments_units(*, args: tuple[Any, ...], kwargs: dict[str, Any], budget: RenderBudget) -> int:
    """What going once through each argument that holds others costs, to convert it to text, hash it or compare it.
    A plain value costs nothing here.
    """
    units = 0
    for argument in (*args, *kwargs.values()):
        if type(argument) not in PLAIN_TYPES:
            units += compare_weight(argument, limit=budget.remaining)
    return units


def _charge_result(
    *, budget: RenderBudget, result: Any, operation: str | Callable[[], str | DescribedOperation], kind: BudgetKind, produces_int: bool
) -> Any:
    if produces_int and type(result) is int:
        # Only an operator or a filter produces an integer it checks, and neither quotes a name a value supplied.
        check_int_result(value=result, operation=describe_operation(operation=operation).anonymous_text, kind=kind)
    budget.charge(units=produced_size(result), operation=operation, kind=kind)
    return result


async def _charge_awaited(
    *, budget: RenderBudget, pending: Awaitable[Any], operation: str | Callable[[], str | DescribedOperation], kind: BudgetKind, produces_int: bool
) -> Any:
    result = await pending
    return _charge_result(budget=budget, result=result, operation=operation, kind=kind, produces_int=produces_int)


def _finish(
    *, budget: RenderBudget, result: Any, operation: str | Callable[[], str | DescribedOperation], kind: BudgetKind, produces_int: bool = False
) -> Any:
    """Charge an operation's result, once awaited when the operation is async."""
    if type(result) not in EAGER_TYPES and inspect.isawaitable(result):
        return _charge_awaited(budget=budget, pending=result, operation=operation, kind=kind, produces_int=produces_int)
    return _charge_result(budget=budget, result=result, operation=operation, kind=kind, produces_int=produces_int)


# The plain-value methods and the filters whose refusal is reported as padding text to a width, or as joining text or
# items; every other method or filter as printing what it produces, and Jinja's runtime calls (a macro, `caller`, a
# recursive `loop`) as the repeated work of a loop. Pipelex's `format` filter renders a value in a text format, which
# is printing, while `str.format` pads its fields to their widths.
_PADDING_METHODS: Final = frozenset({"center", "ljust", "rjust", "zfill", "expandtabs", "format", "format_map"})
_PADDING_FILTERS: Final = frozenset({"center", "indent", "wordwrap", "truncate"})
_JOINING_NAMES: Final = frozenset({"join", "sum"})


def _kind_of_name(*, name: str, padding_names: frozenset[str]) -> BudgetKind:
    """The family a refusal of the method or the filter named `name` is reported as."""
    if name in padding_names:
        return BudgetKind.PAD
    if name in _JOINING_NAMES:
        return BudgetKind.JOIN
    return BudgetKind.OUTPUT


########################################################################################
# Calls
########################################################################################


_FORMATTING: Final = "formatting a replacement field"


class _ChargedFormatter(SandboxedFormatter):
    """The sandbox's formatter, charging every replacement field it formats.

    A field is formatted with its spec already resolved, so a width taken from an argument (`{:{w}}`)
    or from a mapping is read as the number it is, and the value is whatever the field's name led to
    (`{0.text}`), after the sandbox's own checks.
    """

    def __init__(self, environment: Environment, *, budget: RenderBudget, escaping: bool, **kwargs: Any) -> None:
        super().__init__(environment, **kwargs)
        self._budget = budget
        self._escaping = escaping
        self._text_sizes: dict[int, int] = {}

    @override
    def convert_field(self, value: Any, conversion: Any) -> Any:
        # `!r`, `!s` and `!a` convert the value in full before its spec, which may cut the text, formats it.
        # `str()` returns a plain text as it is, and copies a marked-up one.
        if conversion is not None and not (conversion == "s" and type(value) is str):
            limit = self._budget.remaining
            units = text_size(value, limit=limit) if conversion == "s" else repr_size(value, limit=limit, is_ascii=conversion == "a")
            self._budget.charge(units=units, operation=_FORMATTING, kind=BudgetKind.PAD)
        return super().convert_field(value, conversion)

    @override
    def format_field(self, value: Any, format_spec: str) -> Any:
        budget = self._budget
        estimate = format_field_units(value=value, spec=format_spec, limit=budget.remaining, escaping=self._escaping, memo=self._text_sizes)
        budget.afford(units=STEP_UNITS + estimate, operation=_FORMATTING, kind=BudgetKind.PAD)
        text = super().format_field(value, format_spec)
        budget.charge(units=STEP_UNITS + size_of(text), operation=_FORMATTING, kind=BudgetKind.PAD)
        return text


class _ChargedEscapeFormatter(_ChargedFormatter, SandboxedEscapeFormatter):
    """The charged formatter of a markup format string, which escapes what it inserts."""


class SandboxedStrFormat:
    """The `str.format` or `str.format_map` of a string, routed through the sandbox's safe formatter.

    Jinja builds its own wrapper when a template reads `format` on a string, so that the replacement
    fields of the format string (`{0.name}`, `{0[key]}`) go through the environment's own attribute
    and item checks. Wrapping that in a type of its own lets the call policy recognise it by type,
    while the raw `str.format` stays refused, and lets a template's call format through a formatter
    that charges every field it formats (`format_charged`).
    """

    __slots__ = ("_environment", "_format", "_is_format_map", "template")

    def __init__(self, *, format_function: Callable[..., str], environment: Environment, template: str, is_format_map: bool) -> None:
        self._format = format_function
        self._environment = environment
        self._is_format_map = is_format_map
        self.template = template

    def __call__(self, *args: Any, **kwargs: Any) -> str:
        return self._format(*args, **kwargs)

    def format_charged(self, *, args: tuple[Any, ...], kwargs: dict[str, Any], budget: RenderBudget) -> str:
        """Format as `__call__` does, charging every replacement field to `budget` as it is formatted."""
        if self._is_format_map:
            if kwargs or len(args) != 1:
                # Jinja's own wrapper raises the error Python's `format_map` would.
                return self._format(*args, **kwargs)
            mapping: Any = args[0]
            args, kwargs = (), mapping
        formatter: _ChargedFormatter
        if isinstance(self.template, Markup):
            formatter = _ChargedEscapeFormatter(self._environment, budget=budget, escaping=True, escape=self.template.escape)
        else:
            formatter = _ChargedFormatter(self._environment, budget=budget, escaping=False)
        return type(self.template)(formatter.vformat(self.template, args, kwargs))


def _plain_method_cost(*, obj: Any) -> tuple[Any, OperationCost] | None:
    """The value a plain-value method is bound to and the method's cost, or None for any other callable."""
    bound_to: Any = getattr(obj, "__self__", None)
    if bound_to is None or isinstance(bound_to, type):
        return None
    name = getattr(obj, "__name__", "")
    for klass in type(bound_to).__mro__:
        table = PLAIN_VALUE_METHOD_COSTS.get(klass)
        if table is not None:
            cost = table.get(name)
            return (bound_to, cost) if cost is not None else None
    return None


def _call_inputs_units(*, obj: Any, plain_method: tuple[Any, OperationCost] | None, args: tuple[Any, ...], kwargs: dict[str, Any]) -> int:
    """What a call is charged for its inputs, before it runs."""
    if plain_method is not None:
        bound_value, cost = plain_method
        return _inputs_units(values=(bound_value, *args) if cost.reads_value else args, keywords=kwargs, step=CALL_UNITS)
    if isinstance(obj, (Macro, SandboxedStrFormat)):
        # A macro takes its arguments by reference, and its body is charged step by step; a format
        # string is charged field by field.
        return CALL_UNITS
    return _inputs_units(values=args, keywords=kwargs, step=CALL_UNITS)


_HASHING_KEYS: Final = "reading the keys of a dict"


def _charge_hashing(*, budget: RenderBudget, units: int) -> None:
    budget.charge(units=units, operation=_HASHING_KEYS, kind=BudgetKind.LOOP)


def _charged_pairs(*, pairs: Iterable[object], budget: RenderBudget) -> Iterator[object]:
    """The key and value pairs a dict is built from, each tuple key charged for its hash before the dict takes it."""
    for pair in pairs:
        held: object = pair
        if not isinstance(held, (str, list, tuple)) and hasattr(type(held), "__iter__"):
            # A pair may be any iterable, and one drawn to look at its key could not be drawn again.
            held = tuple(cast("Iterable[object]", charged_if_lazy(value=held, budget=budget)))
        if isinstance(held, (list, tuple)):
            for key in cast("Sequence[object]", held)[:1]:
                _charge_hashing(budget=budget, units=hash_units(key, limit=budget.remaining))
        yield held


def _charged_elements(*, elements: Iterable[object], budget: RenderBudget) -> Iterator[object]:
    """The elements of an iterator a set draws from, each charged for its hash before the set takes it."""
    for element in elements:
        _charge_hashing(budget=budget, units=hash_units(element, limit=budget.remaining))
        yield element


def _with_charged_hashing(*, obj: Any, args: tuple[Any, ...], kwargs: dict[str, Any], budget: RenderBudget) -> tuple[Any, ...]:
    """The arguments of a call, those it hashes charged first: a tuple does not keep its hash, so every element of it,
    nested ones included, is hashed again at every call.
    """
    if isinstance(obj, type):
        # `dict(pairs)` and `namespace(pairs)` hash the key of every pair. A mapping has names for keys.
        if issubclass(obj, (dict, Namespace)) and len(args) == 1:
            pairs: object = args[0]
            if not isinstance(pairs, (str, Undefined)) and hasattr(type(pairs), "__iter__") and not hasattr(pairs, "keys"):
                return (_charged_pairs(pairs=cast("Iterable[object]", pairs), budget=budget),)
        return args
    bound_to: object = getattr(obj, "__self__", None)
    if isinstance(bound_to, (set, frozenset)):
        # A set's operation hashes each element it draws, and some of them stop at the first that settles the answer.
        return tuple(_charged_elements(elements=argument, budget=budget) if hasattr(argument, "__next__") else argument for argument in args)
    if isinstance(bound_to, LoopContext):
        if getattr(obj, "__name__", "") == "changed":
            # `loop.changed(value)` compares the value with the one of the turn before.
            budget.charge(units=compare_weight(args, limit=budget.remaining), operation="a comparison", kind=BudgetKind.LOOP)
    elif getattr(type(bound_to), RENDERED_DATA_HOOK, None) is not None:
        # A wrapper of the run's data looks its argument up like a dict.
        _charge_hashing(budget=budget, units=sum(hash_units(argument, limit=budget.remaining) for argument in (*args, *kwargs.values())))
    return args


def charged_call(*, context: Context, obj: Any, args: tuple[Any, ...], kwargs: dict[str, Any], operation: Callable[[], DescribedOperation]) -> Any:
    """Make a call the sandbox has allowed, charging it to the render's budget.

    `operation` describes the call with the callable's name and without it, since a template reading the callable by
    `obj[key]` or `obj | attr(key)` names it by a value of the run's data; it runs only when the budget refuses.
    """
    budget = render_budget_of(context)
    plain_method = _plain_method_cost(obj=obj)
    bound_value: Any = plain_method[0] if plain_method is not None else None
    cost = plain_method[1] if plain_method is not None else LINEAR
    kind = (
        BudgetKind.LOOP if isinstance(obj, (Macro, LoopContext)) else _kind_of_name(name=getattr(obj, "__name__", ""), padding_names=_PADDING_METHODS)
    )
    budget.charge(units=_call_inputs_units(obj=obj, plain_method=plain_method, args=args, kwargs=kwargs), operation=operation, kind=kind)
    if any(type(argument) not in EAGER_TYPES for argument in args):
        args = tuple(charged_if_lazy(value=argument, budget=budget) for argument in args)
    if kwargs:
        kwargs = {name: charged_if_lazy(value=argument, budget=budget) for name, argument in kwargs.items()}
    if plain_method is not None and cost.reads_arguments:
        budget.charge(units=_walked_arguments_units(args=args, kwargs=kwargs, budget=budget), operation=operation, kind=kind)
    if cost.materializes and args and not isinstance(args[0], (str, list, tuple, dict, set, frozenset)):
        args = (list(args[0]), *args[1:])
    args = _with_charged_hashing(obj=obj, args=args, kwargs=kwargs, budget=budget)
    estimate = 0
    if isinstance(obj, SandboxedStrFormat):
        return _finish(budget=budget, result=obj.format_charged(args=args, kwargs=kwargs, budget=budget), operation=operation, kind=BudgetKind.PAD)
    if cost.work is not None:
        inputs = CostInputs(value=bound_value, args=args, kwargs=kwargs, limit=budget.remaining, escaping=False, environment=context.environment)
        budget.charge(units=cost.work(inputs=inputs), operation=operation, kind=kind)
    if cost.estimate is not None:
        inputs = CostInputs(value=bound_value, args=args, kwargs=kwargs, limit=budget.remaining, escaping=False, environment=context.environment)
        estimate = cost.estimate(inputs=inputs)
    elif obj is generate_lorem_ipsum:
        # Spent rather than only checked: every paragraph is generated, whatever text it ends with.
        budget.charge(
            units=lipsum_units(inputs=CostInputs(value=None, args=args, kwargs=kwargs, limit=budget.remaining, escaping=False)),
            operation=operation,
            kind=BudgetKind.OUTPUT,
        )
    elif obj is safe_range:
        for bound in (*args, *kwargs.values()):
            if isinstance(bound, int):
                refuse_int_result(bits=bound.bit_length(), operation="a range bound", kind=BudgetKind.LOOP)
    elif isinstance(obj, LoopContext) and args:
        # A recursive loop's `loop(children)` iterates `children` without passing the loop's own
        # iterable through the rewrite, so the elements are charged here, each turn as much as a turn of
        # the loop itself, which runs the same body.
        args = (charged_iterable(iterable=args[0], budget=budget, element_units=_loop_turn_units(loop=obj)), *args[1:])
    budget.afford(units=estimate, operation=operation, kind=kind)
    result = context.call(obj, *args, **kwargs)
    return _finish(budget=budget, result=result, operation=operation, kind=kind) if cost.reads_value else result


########################################################################################
# Operators
########################################################################################


_OPERATOR_DESCRIPTIONS: Final[dict[str, str]] = {operator: f"the operator '{operator}'" for operator in ("+", "-", "*", "/", "//", "%", "**")}


def _repeat_units(*, sequence: Any, times: Any) -> int | None:
    """The size of `sequence * times`, or None when that is not a repetition."""
    if isinstance(times, bool) or not isinstance(times, int) or not isinstance(sequence, (str, bytes, bytearray, list, tuple)):
        return None
    count: int = max(times, 0)
    per_element = 1 if isinstance(sequence, (str, bytes, bytearray)) else 8 + 64
    return len(cast("Sized", sequence)) * count * per_element


_ESTIMATED_OPERATORS: Final = frozenset({"*", "**", "%", "+"})

# The family a refusal of each operator is reported as: `*` and `**` repeat, `%` formats to a width, `+` joins.
_OPERATOR_KINDS: Final[dict[str, BudgetKind]] = {
    "*": BudgetKind.REPEAT,
    "**": BudgetKind.REPEAT,
    "%": BudgetKind.PAD,
    "+": BudgetKind.JOIN,
    "-": BudgetKind.LOOP,
    "/": BudgetKind.LOOP,
    "//": BudgetKind.LOOP,
}


def _estimate_binop(*, operator: str, left: Any, right: Any, limit: int, describe: str) -> int:
    """Estimate an operator's result before it runs, refusing an integer result that would be too wide."""
    match operator:
        case "*":
            repeated = _repeat_units(sequence=left, times=right)
            if repeated is None:
                repeated = _repeat_units(sequence=right, times=left)
            if repeated is not None:
                return repeated
            if isinstance(left, int) and isinstance(right, int):
                refuse_int_result(bits=left.bit_length() + right.bit_length(), operation=describe, kind=BudgetKind.REPEAT)
        case "**":
            if isinstance(left, int) and isinstance(right, int) and right > 0 and abs(left) > 1:
                refuse_int_result(bits=(abs(left).bit_length() - 1) * right + 1, operation=describe, kind=BudgetKind.REPEAT)
        case "%":
            if isinstance(left, str):
                return percent_format_units(template=left, arguments=right, limit=limit, escaping=isinstance(left, Markup))
        case "+":
            if isinstance(left, (str, list, tuple)) and isinstance(right, (str, list, tuple)):
                # Adding text to markup escapes the text.
                left_factor = ESCAPE_FACTOR if isinstance(right, Markup) and not isinstance(left, Markup) else 1
                right_factor = ESCAPE_FACTOR if isinstance(left, Markup) and not isinstance(right, Markup) else 1
                return left_factor * size_of(left) + right_factor * size_of(right)
        case _:
            pass
    return 0


def charged_binop(*, context: Context, operator: str, left: Any, right: Any, compute: Callable[[Any, Any], Any]) -> Any:
    """Apply a binary operator the sandbox intercepted, charging it to the render's budget."""
    budget = render_budget_of(context)
    describe = _OPERATOR_DESCRIPTIONS[operator]
    kind = _OPERATOR_KINDS[operator]
    budget.charge(units=STEP_UNITS + size_of(left) + size_of(right), operation=describe, kind=kind)
    if operator == "-" and not isinstance(left, (int, float)):
        # Between sets or a dict's views, every element of both sides is hashed.
        if hasattr(right, "__next__"):
            right = list(charged_if_lazy(value=right, budget=budget))
        units = elements_hash_units(elements=left, limit=budget.remaining) + elements_hash_units(elements=right, limit=budget.remaining)
        budget.charge(units=units, operation=describe, kind=kind)
    if operator in _ESTIMATED_OPERATORS:
        estimate = _estimate_binop(operator=operator, left=left, right=right, limit=budget.remaining, describe=describe)
        budget.afford(units=estimate, operation=describe, kind=kind)
    return _charge_result(budget=budget, result=compute(left, right), operation=describe, kind=kind, produces_int=True)


########################################################################################
# Filters and tests
########################################################################################


def _pass_arg_of(*, function: Callable[..., Any]) -> str | None:
    """What a filter, test or finalize asked Jinja to pass before its value: the name of the mark Jinja's
    `pass_context`, `pass_eval_context` and `pass_environment` decorators leave on it.
    """
    mark = getattr(function, "jinja_pass_arg", None)
    return None if mark is None else str(mark.name)


def _first_argument(*, pass_arg: str | None, context: Context) -> tuple[Any, ...]:
    """What a filter or test asked Jinja to pass before its value, as Jinja would have passed it."""
    match pass_arg:
        case "context":
            return (context,)
        case "eval_context":
            return (context.eval_ctx,)
        case "environment":
            return (context.environment,)
        case _:
            return ()


async def _materialize_then(*, value: Any, then: Callable[[Any], Any]) -> Any:
    materialized = [element async for element in value]
    result = then(materialized)
    return await result if inspect.isawaitable(result) else result


CHARGED_MARK: Final = "pipelex_render_charged"


def _mark_charged(*, charged: Callable[..., Any], function: Callable[..., Any]) -> None:
    # `__wrapped__` lets `inspect.unwrap` find the filter or test behind the wrapper. The function's
    # `__dict__` is left behind (`updated=()`): it holds the function's own `jinja_pass_arg`, and the
    # wrapper's is its own.
    functools.update_wrapper(charged, function, updated=())
    setattr(charged, CHARGED_MARK, True)


def charged_filter(*, name: str, function: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a filter so that applying it is charged to the render's budget."""
    cost = FILTER_COSTS.get(function)
    if cost is None:
        msg = f"The template filter '{name}' has no cost in the render budget's tables (jinja2_render_costs.py), so it cannot be registered."
        raise TypeError(msg)
    produces_int = function in INTEGER_FILTERS
    pass_arg = _pass_arg_of(function=function)
    operation = f"the filter '{name}'"
    kind = _kind_of_name(name=name, padding_names=_PADDING_FILTERS)

    def apply(*, context: Context, budget: RenderBudget, value: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        escaping = bool(context.eval_ctx.autoescape)
        if cost.work is not None:
            inputs = CostInputs(value=value, args=args, kwargs=kwargs, limit=budget.remaining, escaping=escaping, environment=context.environment)
            budget.charge(units=cost.work(inputs=inputs), operation=operation, kind=kind)
        if cost.estimate is not None:
            inputs = CostInputs(value=value, args=args, kwargs=kwargs, limit=budget.remaining, escaping=escaping, environment=context.environment)
            budget.afford(units=cost.estimate(inputs=inputs), operation=operation, kind=kind)
        result = function(*_first_argument(pass_arg=pass_arg, context=context), value, *args, **kwargs)
        if not cost.reads_value:
            return result
        return _finish(budget=budget, result=result, operation=operation, kind=kind, produces_int=produces_int)

    @pass_context
    def charged(context: Context, value: Any, *args: Any, **kwargs: Any) -> Any:
        budget = render_budget_of(context)
        if name in FILTERS_GIVEN_THE_TEXT and isinstance(value, TextualList):
            value = str(value)
        budget.charge(units=_inputs_units(values=(value, *args) if cost.reads_value else args, keywords=kwargs), operation=operation, kind=kind)
        value = charged_if_lazy(value=value, budget=budget)
        if any(type(argument) not in EAGER_TYPES for argument in (*args, *kwargs.values())):
            args = tuple(charged_if_lazy(value=argument, budget=budget) for argument in args)
            kwargs = {name: charged_if_lazy(value=argument, budget=budget) for name, argument in kwargs.items()}
        if cost.reads_arguments:
            budget.charge(units=_walked_arguments_units(args=args, kwargs=kwargs, budget=budget), operation=operation, kind=kind)
        if cost.materializes and type(value) not in EAGER_TYPES:
            if hasattr(value, "__aiter__"):
                return _materialize_then(
                    value=value, then=lambda materialized: apply(context=context, budget=budget, value=materialized, args=args, kwargs=kwargs)
                )
            if hasattr(value, "__next__"):
                value = list(value)
        return apply(context=context, budget=budget, value=value, args=args, kwargs=kwargs)

    _mark_charged(charged=charged, function=function)
    return charged


def charged_test(*, name: str, function: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a test so that applying it is charged to the render's budget."""
    cost = TEST_COSTS.get(function)
    if cost is None:
        msg = f"The template test '{name}' has no cost in the render budget's tables (jinja2_render_costs.py), so it cannot be registered."
        raise TypeError(msg)

    pass_arg = _pass_arg_of(function=function)
    operation = f"the test '{name}'"

    @pass_context
    def charged(context: Context, value: Any, *args: Any, **kwargs: Any) -> Any:
        budget = render_budget_of(context)
        # A test reads its value only when it compares it or scans its text, both charged below.
        units = _inputs_units(values=args, keywords=kwargs)
        if cost.comparison is not None and (args or kwargs):
            # What the value is compared with comes first, or by its name. Only `in` draws from it.
            name = "" if args else next(iter(kwargs))
            compared: Any = args[0] if args else kwargs[name]
            if cost.comparison == "in":
                compared = compared_if_lazy(value=compared, left=value, budget=budget)
                if args:
                    args = (compared, *args[1:])
                else:
                    kwargs = {**kwargs, name: compared}
            units += comparison_units(operator=cost.comparison, left=value, right=compared, limit=budget.remaining)
        elif cost.hashes_value:
            units += hash_units(value, limit=budget.remaining)
        elif cost.scans_text and isinstance(value, str):
            units += len(value)
        elif cost.scans_text and is_data_object(value=value):
            # The test converts an object of the run's data to text first: estimated without converting it, and the
            # time the conversion takes charged before it runs.
            charge_data_conversion(value=value, budget=budget)
            units += data_text_bound(value, limit=budget.remaining)
        elif cost.scans_text:
            units += text_size(value, limit=budget.remaining)
        if cost.comparison is None:
            units += _walked_arguments_units(args=args, kwargs=kwargs, budget=budget)
        budget.charge(units=units, operation=operation, kind=BudgetKind.LOOP)
        return function(*_first_argument(pass_arg=pass_arg, context=context), value, *args, **kwargs)

    _mark_charged(charged=charged, function=function)
    return charged


def is_charged(*, function: Callable[..., Any]) -> bool:
    """Whether `function` is a filter or a test already wrapped to charge the render's budget."""
    return bool(getattr(function, CHARGED_MARK, False))


def charge_registered_functions(*, filters: dict[str, Callable[..., Any]], tests: dict[str, Callable[..., Any]]) -> None:
    """Wrap, in place, every filter and test registered since the last time, the budget's own filters apart.

    The environment calls this before it compiles a template, so a filter registered by assigning into
    `environment.filters`, as Jinja lets anyone do, is charged like the rest, and one the cost tables
    do not classify is refused before any template can use it.
    """
    for name, function in list(filters.items()):
        if not is_charged(function=function) and INTERNAL_FILTERS.get(name) is not function:
            filters[name] = charged_filter(name=name, function=function)
    for name, function in list(tests.items()):
        if not is_charged(function=function):
            tests[name] = charged_test(name=name, function=function)


########################################################################################
# Printing
########################################################################################


_PRINTING: Final = "printing a value"


def make_charged_finalize(*, inner: Callable[..., Any] | None) -> Callable[..., Any]:
    """The environment's `finalize`: convert a printed value to text, charged, after the caller's own `finalize`.

    Jinja converts what `finalize` returns once more (`str()`, or `escape()` under autoescape), which
    leaves text this has already converted unchanged. A `{% filter %}` block's result that is not text
    reaches it too, through `printed_block`.
    """
    inner_pass_arg = _pass_arg_of(function=inner) if inner is not None else None

    @pass_context
    def charged_finalize(context: Context, value: Any) -> Any:
        if inner is not None:
            value = inner(*_first_argument(pass_arg=inner_pass_arg, context=context), value)
        budget = render_budget_of(context)
        autoescape = context.eval_ctx.autoescape
        # An object of the run's data is estimated without converting it (`data_text_bound`), since its exact size
        # would take the conversion printing it makes anyway, and charged once converted; the time the conversion
        # takes is charged before it runs.
        if is_data_object(value=value):
            charge_data_conversion(value=value, budget=budget)
            budget.afford(units=STEP_UNITS + data_text_bound(value, limit=budget.remaining), operation=_PRINTING, kind=BudgetKind.OUTPUT)
        elif autoescape:
            budget.afford(units=STEP_UNITS + escaped_text_size(value, limit=budget.remaining), operation=_PRINTING, kind=BudgetKind.OUTPUT)
        elif type(value) is not str:
            budget.afford(units=STEP_UNITS + text_size(value, limit=budget.remaining), operation=_PRINTING, kind=BudgetKind.OUTPUT)
        text: Any = escape(value) if autoescape else value if isinstance(value, str) else str(value)
        budget.charge(units=STEP_UNITS + size_of(text), operation=_PRINTING, kind=BudgetKind.OUTPUT)
        return text

    return charged_finalize


########################################################################################
# The internal filters the rewritten template calls
########################################################################################

ITERATE_FILTER: Final = "_pipelex_charged_iteration"
CONCAT_FILTER: Final = "_pipelex_charged_concat"
COMPARE_FILTER: Final = "_pipelex_charged_comparison"
COMPARED_FILTER: Final = "_pipelex_charged_operand"
SLICED_FILTER: Final = "_pipelex_charged_slice"
LITERAL_FILTER: Final = "_pipelex_charged_literal"
KEY_FILTER: Final = "_pipelex_charged_key"
PRINTED_BLOCK_FILTER: Final = "_pipelex_printed_block"
BODY_FILTER: Final = "_pipelex_charged_body"

_COMPARISONS: Final[dict[str, Callable[[Any, Any], Any]]] = {
    "eq": operator.eq,
    "ne": operator.ne,
    "gt": operator.gt,
    "gteq": operator.ge,
    "lt": operator.lt,
    "lteq": operator.le,
    "in": lambda left, right: left in right,
    "notin": lambda left, right: left not in right,
}


@pass_context
def charged_iteration(context: Context, iterable: Any, body_nodes: int = 0) -> Any:
    """A loop's iterable, charged for every element the loop draws and for the `body_nodes` nodes each turn runs."""
    return charged_iterable(iterable=iterable, budget=render_budget_of(context), element_units=loop_body_units(body_nodes=body_nodes))


def _loop_turn_units(*, loop: LoopContext) -> int:
    """The units a turn of `loop` costs, read off the charged iterator the rewrite made of its iterable.

    Jinja 3.1's `LoopContext` keeps the iterable it was given as `_iterable`: the charged iterator itself in a
    sync render, and in an async one the async wrapper Jinja's `auto_aiter` put around it, which keeps it as
    `_iterator`.
    """
    iterable = getattr(loop, "_iterable", None)
    for candidate in (iterable, getattr(iterable, "_iterator", None)):
        units = getattr(candidate, "element_units", None)
        if isinstance(units, int):
            return units
    return ELEMENT_UNITS


@pass_context
def charged_body(context: Context, body_nodes: int) -> str:
    """The first thing a body that is called runs, a macro's, a call block's or a block's: charge the `body_nodes` nodes of
    the body, and print nothing.
    """
    render_budget_of(context).charge(units=NODE_UNITS * body_nodes, operation="running the body of a macro or a block", kind=BudgetKind.LOOP)
    return ""


@pass_context
def charged_concat(context: Context, parts: list[Any]) -> Any:
    """`a ~ b ~ c`: join the parts' text, estimated before it is built."""
    budget = render_budget_of(context)
    autoescape = bool(context.eval_ctx.autoescape)
    measure = escaped_text_size if autoescape else text_size
    estimate = sum(measure(part, limit=budget.remaining) for part in parts)
    budget.afford(units=STEP_UNITS + estimate, operation="joining text with '~'", kind=BudgetKind.JOIN)
    joined = markup_join(parts) if autoescape else str_join(parts)
    budget.charge(units=STEP_UNITS + size_of(joined), operation="joining text with '~'", kind=BudgetKind.JOIN)
    return joined


@pass_context
def charged_comparison(context: Context, left: Any, operator: str, right: Any) -> Any:
    """`left <operator> right`, one comparison, charged for what comparing the two can cost."""
    budget = render_budget_of(context)
    # The operator is looked up by its name, which hashes it.
    _charge_hashing(budget=budget, units=hash_units(operator, limit=budget.remaining))
    if operator in {"in", "notin"}:
        right = compared_if_lazy(value=right, left=left, budget=budget)
    units = STEP_UNITS + comparison_units(operator=operator, left=left, right=right, limit=budget.remaining)
    budget.charge(units=units, operation="a comparison", kind=BudgetKind.LOOP)
    return _COMPARISONS[operator](left, right)


class _ScannedRange:
    """A range `in` looks through in a chained comparison for a value the template does not name, charged once that value
    is known: Python computes whether a range holds an integer, and looks for any other value in it. It equals the
    range, which the next link of the chain may compare it with.
    """

    __slots__ = ("_budget", "_scanned")

    def __init__(self, *, scanned: range, budget: RenderBudget) -> None:
        self._scanned = scanned
        self._budget = budget

    def __contains__(self, sought: object) -> bool:
        units = comparison_units(operator="in", left=sought, right=self._scanned, limit=self._budget.remaining)
        self._budget.charge(units=units, operation="a comparison", kind=BudgetKind.LOOP)
        return sought in self._scanned

    @override
    def __eq__(self, other: object) -> bool:
        return self._scanned == (other._scanned if isinstance(other, _ScannedRange) else other)

    @override
    def __hash__(self) -> int:
        return hash(self._scanned)


@pass_context
def charged_operand(context: Context, value: Any, looked_through: bool = False, *sought: Any) -> Any:
    """An operand of a chained comparison (`a < b < c`), charged for everything comparing it can cost.

    `looked_through` marks an operand `in` looks through, and `sought` holds what it looks for there when the template
    names it, since any other expression cannot be evaluated a second time to tell.
    """
    budget = render_budget_of(context)
    units = STEP_UNITS
    if looked_through:
        if sought:
            value = compared_if_lazy(value=value, left=sought[0], budget=budget)
            units += comparison_units(operator="in", left=sought[0], right=value, limit=budget.remaining)
        else:
            value = compared_if_lazy(value=value, budget=budget)
    budget.charge(units=units + compare_weight(value, limit=budget.remaining), operation="a comparison", kind=BudgetKind.LOOP)
    return _ScannedRange(scanned=value, budget=budget) if looked_through and not sought and isinstance(value, range) else value


@pass_context
def charged_slice(context: Context, value: Any) -> Any:
    """The result of `value[start:stop]`, which Jinja slices without its `getitem` hook."""
    budget = render_budget_of(context)
    budget.charge(units=STEP_UNITS + produced_size(value), operation="a slice", kind=BudgetKind.LOOP)
    return value


@pass_context
def charged_literal(context: Context, value: Any) -> Any:
    """A list, tuple or dict a template writes out (`[a, b]`, `(a, b)`, `{k: v}`), charged once built.

    A literal holds as many elements as the template's source writes, so it is charged after it is
    built, for its storage and its elements. A dict's keys are charged before it hashes them (`charged_key`).
    """
    budget = render_budget_of(context)
    budget.charge(units=STEP_UNITS + produced_size(value), operation="building a list, a tuple or a dict", kind=BudgetKind.LOOP)
    return value


@pass_context
def charged_key(context: Context, key: Any) -> Any:
    """A key of a dict a template writes out, or a bound of a slice, which a dict looks up as a key: charged before the dict
    hashes it.
    """
    budget = render_budget_of(context)
    _charge_hashing(budget=budget, units=hash_units(key, limit=budget.remaining))
    return key


@pass_context
def printed_block(context: Context, value: Any) -> Any:
    """What a `{% filter %}` block prints: its filters' result, printed as a `{{ }}` tag prints a value.

    Jinja writes a filter block's result out as it is, with neither the environment's `finalize` nor a conversion
    to text, so a filter returning anything but text, such as `length` or the document templates' `markdown`, would
    fail the render. A text result is returned as it is, left unescaped under autoescape as Jinja leaves it, since
    Jinja's filters keep the markup of a block's body. Any other result goes through the environment's `finalize`,
    which charges it, then is converted as a printed value is. A text result is charged here as `finalize` charges
    a printed one, so that everything a template prints is charged as printing.
    """
    if isinstance(value, str):
        render_budget_of(context).charge(units=STEP_UNITS + size_of(value), operation=_PRINTING, kind=BudgetKind.OUTPUT)
        return value
    finalize = context.environment.finalize
    if finalize is not None:
        value = finalize(*_first_argument(pass_arg=_pass_arg_of(function=finalize), context=context), value)
    return escape(value) if context.eval_ctx.autoescape else str(value)


INTERNAL_FILTERS: Final[dict[str, Callable[..., Any]]] = {
    ITERATE_FILTER: charged_iteration,
    CONCAT_FILTER: charged_concat,
    COMPARE_FILTER: charged_comparison,
    COMPARED_FILTER: charged_operand,
    SLICED_FILTER: charged_slice,
    LITERAL_FILTER: charged_literal,
    KEY_FILTER: charged_key,
    PRINTED_BLOCK_FILTER: printed_block,
    BODY_FILTER: charged_body,
}
