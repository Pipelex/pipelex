"""What a render is charged for an argument that holds the same part at many places.

Such a value is small in memory and long to go through, whether an operation converts it to text, hashes it or compares it.
Every filter, test, plain value's method, global and statement a template can hand one to is tried here, so one added
later is tried too: whatever goes through the argument spends in proportion to the places it reads.
"""

from __future__ import annotations

import contextlib
import inspect
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

import pytest
from jinja2.exceptions import TemplateError
from markupsafe import Markup
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.pipe_run.result_line import as_template_value
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.jinja2.jinja2_render_budget import DEFAULT_RENDER_BUDGET_UNITS, RenderBudget
from pipelex.tools.jinja2.jinja2_render_charging import COMPARE_FILTER, INTERNAL_FILTERS, RENDER_BUDGET_KEY
from pipelex.tools.jinja2.jinja2_render_costs import PLAIN_VALUE_METHOD_COSTS
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.templating.templating_style import TagStyle
from pipelex.tools.templating.text_format import TextFormat

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pipelex.tools.jinja2.jinja2_sandbox import PipelexTemplateEnvironment

# The argument holds its one part at 2,048 places, more than any operation reads of a plain argument.
_NESTING_DEPTH = 11
_FEWEST_UNITS_A_READ = 4

_VALUES: dict[str, Any] = {
    "text": "ab",
    "markup": Markup("ab"),
    "integer": 3,
    "boolean": True,
    "number": 1.5,
    "decimal": Decimal("1.5"),
    "day": date(2026, 1, 1),
    "moment": datetime(2026, 1, 1),
    "hour": time(1),
    "duration": timedelta(1),
    "items": [{"a": 1}],
    "pair": (1, 2),
    "mapping": {"a": 1},
    "numbers": {1, 2},
    "frozen": frozenset({1}),
    "record": as_template_value(value={"a": 1}),
}

_ARGUMENTS = ["(nested)", "(1, nested)", "(nested, 1)", "('a', nested)", "('a', 'eq', nested)", "('a', 1, 1, nested)"]


class _CountedPart:
    """A value counting how many times it is hashed, compared or converted to text."""

    def __init__(self) -> None:
        self.read_count = 0

    @override
    def __hash__(self) -> int:
        self.read_count += 1
        return 1

    @override
    def __eq__(self, other: object) -> bool:
        self.read_count += 1
        return self is other

    @override
    def __repr__(self) -> str:
        self.read_count += 1
        return "part"


def _filters_and_tests() -> Iterator[tuple[str, Callable[..., Any]]]:
    """How a template applies each filter and test of the prompt and HTML templates, and the function it applies."""
    for category in (TemplateCategory.LLM_PROMPT, TemplateCategory.HTML):
        env = make_jinja2_env_without_loader(template_category=category)
        for name, function in env.filters.items():
            if name == COMPARE_FILTER or name not in INTERNAL_FILTERS:
                yield f"| {name!s}", inspect.unwrap(function)
        tests = cast("dict[str, Callable[..., Any]]", env.tests)
        for name, function in tests.items():
            if name.isidentifier():
                yield f"is {name}", inspect.unwrap(function)


def _applied(*, application: str, function: Callable[..., Any]) -> Iterator[str]:
    try:
        names = list(inspect.signature(function).parameters)
    except ValueError:
        # A test that is a builtin, such as `callable`, has no signature to read.
        names = []
    keywords = [f"({name}=nested)" for name in names if name not in {"context", "environment", "eval_ctx", "args", "kwargs"}]
    yield f"{{% set result = nested {application} %}}"
    for value in ("text", "items", "mapping", "number"):
        for arguments in (*_ARGUMENTS, *keywords, "(attribute=nested)", "(attribute='a', default=nested)"):
            yield (
                f"{{% set result = ({value} {application}{arguments}) %}}"
                "{% if result is iterable and result is not string %}{% for each in result %}{% endfor %}{% endif %}"
            )


def _method_calls() -> Iterator[str]:
    for name, value in _VALUES.items():
        plain_type = next((klass for klass in type(value).__mro__ if klass in PLAIN_VALUE_METHOD_COSTS), None)
        methods = ["get", "items", "keys", "values"] if plain_type is None else PLAIN_VALUE_METHOD_COSTS[plain_type]
        for method in methods:
            for arguments in (*_ARGUMENTS[:4], "([nested])", "({'a': nested})"):
                yield f"{{% set result = {name}.{method}{arguments} %}}"


def _operations() -> Iterator[str]:
    for name in _VALUES:
        for operator in ("+", "-", "*", "/", "//", "%", "**", "==", "!=", "<", ">", "in", "not in", "~"):
            yield f"{{% set result = nested {operator} {name} %}}"
            yield f"{{% set result = {name} {operator} nested %}}"
        yield f"{{% set result = nested in {name} == true %}}"
        for read in ("[nested]", "[nested:]", "[:nested]", "[::nested]", "[nested].a"):
            yield f"{{% set result = {name}{read} %}}"
    for name in ("cycler", "dict", "joiner", "lipsum", "namespace", "range"):
        for arguments in (*_ARGUMENTS[:4], "([nested])", "([(nested, 1)])", "(a=nested)"):
            yield f"{{% set result = {name}{arguments} %}}"


# By whether the category is HTML, and whether the environment is async: `tag` and our `format` exist only in an async one.
_ENVIRONMENTS = {
    (is_html, is_async): make_jinja2_env_without_loader(TemplateCategory.HTML if is_html else TemplateCategory.LLM_PROMPT, enable_async=is_async)
    for is_html in (False, True)
    for is_async in (False, True)
}

_STATEMENTS = [
    "{{ nested }}",
    "{% set result = {nested: 1} %}",
    "{% set result = '%s' is divisibleby([nested]) %}",
    "{{ '{}'.format(nested) }}",
    "{{ '{a}'.format_map({'a': nested}) }}",
    "{{ '%s' % [nested] }}",
    "{% set tag_style = nested %}{{ text | tag('a') }}",
    "{% set text_format = nested %}{{ text | format }}",
    "{% set text_format = nested %}{{ items | with_images }}",
    "{% include nested %}",
    "{% include nested ignore missing %}",
    "{% include [nested] ignore missing %}",
    "{% include [nested] | select ignore missing %}",
    "{% include mapping[nested] ignore missing %}",
    "{% extends nested %}",
    "{% import nested as imported %}",
    "{% from nested import imported %}",
    "{% macro apply(value) %}{{ kwargs[nested] }}{{ varargs[nested] }}{% endmacro %}{{ apply(nested) }}",
    "{% for item in items %}{{ loop.cycle(nested, 1) is defined }}{% endfor %}",
]


def _environment_of(*, template_source: str) -> PipelexTemplateEnvironment:
    """An environment holding the filters `template_source` applies.

    A sync one wherever it can be, since a filter such as `map` hands a loop nothing to draw from in a sync render of an
    async environment.
    """
    is_html = "| markdown" in template_source or "| escape_script_tag" in template_source
    return _ENVIRONMENTS[is_html, "| tag" in template_source or "| format" in template_source]


class TestNestedArguments:
    @staticmethod
    def _uncharged(*, templates: Iterator[str], container: type[list[Any] | tuple[Any, ...]]) -> list[str]:
        """The templates of `templates` that read the parts of a nested `container` for less than each read costs."""
        uncharged: list[str] = []
        for template_source in dict.fromkeys(templates):
            env = _environment_of(template_source=template_source)
            part = _CountedPart()
            nested: Any = container((part,))
            for _ in range(_NESTING_DEPTH):
                nested = container((nested, nested))
            budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
            context: dict[str, Any] = {
                **_VALUES,
                "nested": nested,
                RENDER_BUDGET_KEY: budget,
                Jinja2ContextKey.TAG_STYLE: TagStyle.XML,
                Jinja2ContextKey.TEXT_FORMAT: TextFormat.PLAIN,
            }
            # Most operations refuse such an argument, each with an error of its own.
            with contextlib.suppress(
                TemplateError, PipelexError, TypeError, ValueError, LookupError, ArithmeticError, AttributeError, AssertionError
            ):
                env.from_string(template_source).render(context)
            if part.read_count * _FEWEST_UNITS_A_READ > budget.total - budget.remaining:
                uncharged.append(template_source)
        return uncharged

    @pytest.mark.parametrize("container", [tuple, list])
    def test_filters_and_tests_charge_what_they_go_through(self, container: type[list[Any] | tuple[Any, ...]]) -> None:
        templates = (source for application, function in _filters_and_tests() for source in _applied(application=application, function=function))
        assert self._uncharged(templates=templates, container=container) == []

    @pytest.mark.parametrize("container", [tuple, list])
    def test_methods_charge_what_they_go_through(self, container: type[list[Any] | tuple[Any, ...]]) -> None:
        assert self._uncharged(templates=_method_calls(), container=container) == []

    @pytest.mark.parametrize("container", [tuple, list])
    def test_operators_reads_and_globals_charge_what_they_go_through(self, container: type[list[Any] | tuple[Any, ...]]) -> None:
        assert self._uncharged(templates=_operations(), container=container) == []

    @pytest.mark.parametrize("container", [tuple, list])
    def test_statements_charge_what_they_go_through(self, container: type[list[Any] | tuple[Any, ...]]) -> None:
        assert self._uncharged(templates=iter(_STATEMENTS), container=container) == []
