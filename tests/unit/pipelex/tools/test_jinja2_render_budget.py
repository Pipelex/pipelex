"""The render budget: every render spends from one budget, and an operation that would overdraw it is refused.

The refusals are checked at sizes that would take seconds, gigabytes or both without the budget, so a
hook that stops charging makes its test hang or run out of memory rather than pass: the class's
timeout turns that into a failure. The renders that must keep working are checked against Jinja's
stock sandbox, which renders the same text with no budget at all.
"""

from __future__ import annotations

import asyncio
import inspect
import tracemalloc
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

import jinja2.filters
import jinja2.tests
import pytest
from jinja2 import DictLoader
from jinja2.exceptions import FilterArgumentError, TemplateRuntimeError
from jinja2.sandbox import ImmutableSandboxedEnvironment
from markupsafe import Markup
from mthds.protocol.problem.registry import CoreCode, ProblemDomain
from typing_extensions import override

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.pipe_run.result_line import as_template_value
from pipelex.tools.jinja2.exceptions import Jinja2TemplateBudgetError
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_filters import markdown_to_html
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.jinja2.jinja2_render_budget import (
    DEFAULT_RENDER_BUDGET_UNITS,
    RenderBudget,
    RenderBudgetExceededError,
    active_render_budget,
    data_text_bound,
)
from pipelex.tools.jinja2.jinja2_render_charging import CHARGED_MARK, INTERNAL_FILTERS, RENDER_BUDGET_KEY
from pipelex.tools.jinja2.jinja2_render_costs import FILTER_COSTS, PLAIN_VALUE_METHOD_COSTS, REFUSED_PLAIN_VALUE_METHODS, TEST_COSTS, comparison_units
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_async
from pipelex.tools.jinja2.jinja2_sandbox import PipelexTemplateEnvironment
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.markdown.markdown_parser import render_markdown_as_html
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle
from pipelex.tools.templating.text_format import TextFormat

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# A budget small enough that a repeated step overdraws it in a few milliseconds.
_SMALL_BUDGET = 1_000_000


def _render(template_source: str, *, budget: int | None = None, autoescape: bool = False, is_async: bool = False, **context: Any) -> str:
    kwargs: dict[str, Any] = {} if budget is None else {"render_budget_units": budget}
    env = PipelexTemplateEnvironment(autoescape=autoescape, enable_async=is_async, **kwargs)
    template = env.from_string(template_source)
    if is_async:
        return asyncio.run(template.render_async(**context))
    return template.render(**context)


def _render_stock(template_source: str, *, autoescape: bool = False, is_async: bool = False, **context: Any) -> str:
    template = ImmutableSandboxedEnvironment(autoescape=autoescape, enable_async=is_async).from_string(template_source)
    if is_async:
        return asyncio.run(template.render_async(**context))
    return template.render(**context)


def _spent(template_source: str, *, is_async: bool = False, **context: Any) -> int:
    """The units a render of `template_source` spends from its budget."""
    budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
    # A render takes a budget handed in among its variables (`_with_render_budget`).
    variables: dict[str, Any] = {**context, RENDER_BUDGET_KEY: budget}
    _render(template_source, is_async=is_async, **variables)
    return budget.total - budget.remaining


def _refused_render_peak_bytes(render: Callable[[], object]) -> int:
    """Run a render the budget must refuse, and return the most memory it held on the way."""
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    tracemalloc.reset_peak()
    try:
        with pytest.raises(RenderBudgetExceededError):
            render()
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        if not was_tracing:
            tracemalloc.stop()
    return peak_bytes


# Single steps whose result would be enormous, each refused before it runs, under the default budget.
_AMPLIFIERS = [
    pytest.param("{{ '%(a(b))1000000000s' % {'a(b)': 'x'} }}", id="percent_width_after_a_nested_key"),
    pytest.param("{{ lipsum(n=1000000000, min=-100, max=-99) }}", id="lipsum_negative_bounds"),
    pytest.param("{{ 'x' * (10 ** 9) }}", id="repeat_string"),
    pytest.param("{{ ([0] * (10 ** 9)) | length }}", id="repeat_list"),
    pytest.param("{{ 2 ** (10 ** 9) }}", id="power"),
    pytest.param("{{ '%1000000000d' % 1 }}", id="percent_width"),
    pytest.param("{{ '%.1000000000f' % 1.0 }}", id="percent_precision"),
    pytest.param("{{ '%*d' % (1000000000, 1) }}", id="percent_star_width"),
    pytest.param("{{ '%1000000000d' | format(1) }}", id="format_filter_width"),
    pytest.param("{{ ['%1000000000s'] | format('x') | length }}", id="format_filter_on_a_list"),
    pytest.param("{{ '{:>1000000000}'.format(1) }}", id="str_format_width"),
    pytest.param("{{ '{:>{w}}'.format(1, w=1000000000) }}", id="str_format_nested_width"),
    pytest.param("{{ '{:>{w}}'.format(1, w='1000000000') }}", id="str_format_nested_text_width"),
    pytest.param("{{ '{a:>{w}}'.format_map({'a': 1, 'w': 1000000000}) }}", id="format_map_width"),
    pytest.param("{{ '{:.1000000000f}'.format(1.0) }}", id="str_format_precision"),
    pytest.param("{{ 'x'.ljust(1000000000) }}", id="ljust"),
    pytest.param("{{ 'x'.rjust(1000000000) }}", id="rjust"),
    pytest.param("{{ 'x'.center(1000000000) }}", id="center_method"),
    pytest.param("{{ 'x'.zfill(1000000000) }}", id="zfill"),
    pytest.param("{{ ('\\t' * 1000).expandtabs(1000000000) }}", id="expandtabs"),
    pytest.param("{{ ('x' * 1000).replace('x', 'y' * 10000000) }}", id="replace_method"),
    pytest.param("{{ ('x' * 100000).replace('', 'y' * 100000) }}", id="replace_method_empty_old"),
    pytest.param("{{ ('y' * 100000).join('x' * 1000000) }}", id="join_method"),
    pytest.param("{{ ('y' * 1000000).join(range(100000) | reverse) }}", id="join_method_lazy"),
    pytest.param("{{ ('a' * 100000).translate({97: 'x' * 100000}) }}", id="translate"),
    pytest.param("{{ ('ab ' * 30000000).split() | length }}", id="split"),
    pytest.param("{{ ('ab\\n' * 30000000).splitlines() | length }}", id="splitlines"),
    pytest.param("{{ 'x' | center(1000000000) }}", id="center_filter"),
    pytest.param("{{ ('x\\n' * 10) | indent(100000000) }}", id="indent_width"),
    pytest.param("{{ ('x\\n' * 1000000) | indent('y' * 10000) }}", id="indent_string"),
    pytest.param("{{ ('x ' * 1000000) | wordwrap(1, wrapstring='y' * 10000) }}", id="wordwrap_wrapstring"),
    pytest.param("{{ ('x' * 1000000) | wordwrap(1) }}", id="wordwrap_long_word"),
    pytest.param("{{ ('x' * 100000) | replace('', 'y' * 100000) }}", id="replace_filter"),
    pytest.param("{{ (range(1000) | list) | replace('', 'y' * 200000) | length }}", id="replace_filter_on_a_list"),
    pytest.param("{{ [1] | batch(1000000000, 'x') | list | length }}", id="batch_padding"),
    pytest.param("{{ [1] | slice(1000000000) | list | length }}", id="slice_count"),
    pytest.param("{{ range(100000) | join('x' * 100000) }}", id="join_filter"),
    pytest.param("{{ range(100000) | map('string') | join('x' * 100000) }}", id="join_filter_lazy"),
    pytest.param("{{ ([[0] * 1000] * 10000) | sum(start=[]) | length }}", id="sum_of_lists"),
    pytest.param("{{ ('<!---->' * 1000000) | striptags | length }}", id="striptags_comments"),
    pytest.param("{{ ('a.com ' * 100000) | urlize(target='t' * 100000) | length }}", id="urlize_target"),
    pytest.param("{{ lipsum(n=1000000000) }}", id="lipsum_paragraphs"),
    pytest.param("{{ lipsum(n=1, min=1000000000, max=1000000001) }}", id="lipsum_words"),
    pytest.param("{% set big = 'x' * 10000 %}{{ ([big] * 100000) | string | length }}", id="string_of_shared_list"),
    pytest.param("{% set big = 'x' * 10000 %}{{ [big] * 100000 }}", id="print_shared_list"),
    pytest.param("{% set big = 'x' * 10000 %}{{ ('y' ~ ([big] * 100000)) | length }}", id="concat_shared_list"),
    pytest.param("{% set big = 'x' * 10000 %}{{ ([big] * 100000) | tojson | length }}", id="tojson_shared_list"),
    pytest.param("{% set big = 'x' * 10000 %}{{ ([big] * 100000) | pprint | length }}", id="pprint_shared_list"),
    pytest.param("{% set big = 'x' * 10000 %}{{ '%s' % ([big] * 100000) }}", id="percent_shared_list"),
    pytest.param("{% set big = 'x' * 10000 %}{{ (big ~ '') in ([big] * 1000000) }}", id="in_shared_list"),
    pytest.param("{% set a = ['x' * 10000] * 500000 %}{% set b = ['x' * 10000 ~ ''] * 500000 %}{{ a == b }}", id="equal_shared_lists"),
    pytest.param("{{ range(0, 2305843009213693951 * 100000, 2305843009213693951) | unique | list | length }}", id="colliding_integers"),
    pytest.param("{{ range(2 ** 70, 2 ** 70 + 3) | list }}", id="range_of_wide_integers"),
    pytest.param("{{ ('9' * 4000) | int }}", id="int_filter_wide"),
    pytest.param("{{ ('x\\r' * 10000) | indent(100000) }}", id="indent_carriage_returns"),
    pytest.param("{{ ('x\\r' * 10000) | wordwrap(79, wrapstring='y' * 100000) }}", id="wordwrap_carriage_returns"),
    pytest.param("{{ range(5000) | join([0] * 60000) }}", id="join_filter_list_separator"),
    pytest.param("{{ ([{'a': [0] * 100000}] * 1000) | sum('a', []) | length }}", id="sum_of_an_attribute"),
    pytest.param("{{ ([{'a,b': 1, 'a': 'a' * 1000000, 'b': 1}] * 1000) | sort(attribute='a,b') | length }}", id="sort_by_two_attributes"),
    pytest.param("{{ [1, 2, 3] | sort(attribute=',' * 1000000) | length }}", id="sort_by_many_attributes"),
    pytest.param("{{ ([{}] * 1000) | groupby('x', default='a' * 1000000) | length }}", id="groupby_default"),
    pytest.param("{{ ([{'x': {}.y}] * 1000) | groupby('x', default='a' * 1000000) | length }}", id="groupby_default_for_an_undefined_item"),
    pytest.param("{{ ([[{}.y]] * 1000) | groupby(0, default='a' * 1000000) | length }}", id="groupby_default_for_an_undefined_element"),
    pytest.param("{{ ([0] * 1000) | tojson(indent='x' * 500000) | length }}", id="tojson_text_indent"),
    pytest.param("{{ {'k' * 100000: range(5000) | list} | pprint | length }}", id="pprint_long_key"),
    pytest.param("{{ {'k' * 100000: 'a ' * 5000} | pprint | length }}", id="pprint_long_key_over_words"),
    pytest.param("{{ {'k' * 100000: '\\n' * 5000} | pprint | length }}", id="pprint_long_key_over_empty_lines"),
    pytest.param("{{ 1 | round(3000000, 'ceil') }}", id="round_precision"),
    pytest.param("{{ 1 | round(-10000000) }}", id="round_negative_precision"),
    pytest.param("{{ ('.' * 20000 ~ 'a.') | urlize | length }}", id="urlize_punctuation"),
    pytest.param("{{ ('ab: ' * 50000) | urlize(extra_schemes=['ab:'] * 1000) | length }}", id="urlize_schemes"),
    pytest.param("{{ ('ab: ' * 50000) | urlize(none, false, none, none, ['ab:'] * 1000) | length }}", id="urlize_schemes_by_position"),
    pytest.param("{{ 'hello' | urlize(extra_schemes=['a' * 100000 ~ ':'] * 5000) | length }}", id="urlize_long_schemes"),
    pytest.param("{{ 'hello' | urlize(extra_schemes=(['a' * 100000 ~ ':'] * 5000) | reverse) | length }}", id="urlize_long_schemes_lazy"),
    pytest.param("{{ ('&gt;' * 5000 ~ 'a&gt;') | safe | urlize | length }}", id="urlize_escaped_brackets"),
    pytest.param("{{ ('\\n' * 20000 ~ ' \\n') | urlize | length }}", id="urlize_newlines"),
    pytest.param("{{ ('a' * 1000000).strip('b' * 1000000 ~ 'a') | length }}", id="strip_many_characters"),
    pytest.param("{{ ('a' * 1000000) | trim('b' * 1000000 ~ 'a') | length }}", id="trim_many_characters"),
    pytest.param("{{ ('a' * 200000).rfind('ab' ~ 'a' * 50000) }}", id="rfind_long_text"),
    pytest.param("{{ (' ' * 200000) | wordwrap(1) }}", id="wordwrap_spaces"),
    pytest.param("{{ ('a\\xa0' * 100000) | wordwrap(1) | length }}", id="wordwrap_unbreakable_spaces"),
    pytest.param("{% set s = 'a' * 1000000 %}{{ s.startswith((s[2:] ~ 'ba',) * 100000) }}", id="startswith_many_prefixes"),
    pytest.param("{{ lipsum(n=15000, min=99, max=100) | length }}", id="lipsum_drawn_words"),
    pytest.param("{{ '{0!r:.1}'.format(['x' * 1000000] * 500) }}", id="str_format_conversion"),
    pytest.param(
        "{% set ns = namespace(one=[0], each=[]) %}{% for i in range(150) %}{% set ns.one = [ns.one] %}{% set ns.each = [ns.one] + ns.each %}"
        "{% endfor %}{{ ns.each | tojson(indent=10000) | length }}",
        id="tojson_indented_chain",
    ),
]

# Two equal values that share their parts at every level, small to build and long to go through.
_NESTED = "{% set ns = namespace(a=[1], b=[1]) %}{% for i in range(20) %}{% set ns.a = [ns.a, ns.a] %}{% set ns.b = [ns.b, ns.b] %}{% endfor %}"

# Steps that are cheap one at a time and overdraw a small budget when repeated. Each is sized so that
# only the charge it exercises can overdraw: its loop alone, at 64 units an element, stays well inside.
_REPEATED_STEPS = [
    pytest.param("{% for i in range(100) %}{% set v = [" + ", ".join(["i"] * 1000) + "] %}{% endfor %}", id="list_literal_in_loop"),
    pytest.param("{% for i in range(100) %}{% set v = (" + ", ".join(["i"] * 1000) + ") %}{% endfor %}", id="tuple_literal_in_loop"),
    pytest.param("{% set t = ((1,) * 200,) * 200 %}{% for i in range(30) %}{% set d = {t: i} %}{% endfor %}", id="dict_literal_hashing_a_tuple"),
    pytest.param("{% set t = ((1,) * 200,) * 200 %}{% set d = {} %}{% for i in range(30) %}{{ d[t] }}{% endfor %}", id="item_read_hashing_a_tuple"),
    pytest.param("{% set x = '<>' * 200 %}{% for i in range(500) %}{% set s = x | striptags %}{% endfor %}", id="striptags_in_loop"),
    pytest.param("{% set x = ('<>' * 200) | safe %}{% for i in range(500) %}{% set s = x.striptags() %}{% endfor %}", id="markup_striptags_in_loop"),
    pytest.param("{% set x = 'a' * 400 %}{% for i in range(100) %}{% set s = x | wordwrap(1) %}{% endfor %}", id="wordwrap_in_loop"),
    pytest.param("{% set ll = [[0]] * 100 %}{% for i in range(50) %}{% set s = ll | sum(start=[]) %}{% endfor %}", id="sum_in_loop"),
    pytest.param("{% for i in range(5) %}{% set s = lipsum(n=10000, min=-100, max=-99) %}{% endfor %}", id="lipsum_in_loop"),
    pytest.param(
        "{% set ns = namespace(s='x') %}{% for i in range(40) %}{% set ns.s = ns.s ~ ns.s %}{% endfor %}{{ ns.s | length }}", id="doubling_namespace"
    ),
    pytest.param(
        "{% macro d(s, n) %}{% if n %}{{ d(s ~ s, n - 1) }}{% else %}{{ s | length }}{% endif %}{% endmacro %}{{ d('x', 40) }}", id="doubling_macro"
    ),
    pytest.param(
        "{% set ns = namespace(l=[]) %}{% for i in range(1000) %}{% set ns.l = ns.l + [i] %}{% endfor %}{{ ns.l | length }}", id="list_growth"
    ),
    pytest.param("{% set ns = namespace(x=3) %}{% for i in range(40) %}{% set ns.x = ns.x * ns.x %}{% endfor %}{{ ns.x }}", id="integer_squaring"),
    pytest.param(
        "{% for a in range(1000) %}{% for b in range(1000) %}{% for c in range(1000) %}{% endfor %}{% endfor %}{% endfor %}",
        id="empty_nested_range_loops",
    ),
    pytest.param(
        "{% set l = ('x' * 1000) | list %}{% for a in l %}{% for b in l %}{% for c in l %}{% endfor %}{% endfor %}{% endfor %}",
        id="empty_nested_list_loops",
    ),
    pytest.param("{% macro f(n) %}{% if n %}{{ f(n - 1) }}{{ f(n - 1) }}{% endif %}{% endmacro %}{{ f(40) }}", id="macro_fan_out"),
    pytest.param("{% for i in range(1000) %}" + "x" * 10000 + "{% endfor %}", id="static_text_in_loop"),
    pytest.param("{% set big = 'x' * 10000 %}{% for i in range(1000) %}{{ big }}{% endfor %}", id="printed_value_in_loop"),
    pytest.param("{% set big = 'x' * 100000 %}{% for i in range(100) %}{% set s = big[1:] %}{% endfor %}", id="slice_in_loop"),
    pytest.param(
        "{% set a = 'x' * 100000 %}{% set b = a ~ '' %}{% for i in range(100) %}{% if a == b %}{% endif %}{% endfor %}", id="equality_in_loop"
    ),
    pytest.param("{% set a = 'x' * 100000 %}{% for i in range(100) %}{% if 'y' in a %}{% endif %}{% endfor %}", id="substring_in_loop"),
    # Two lists of equal but distinct strings: small to hold, so charging the test's inputs stays cheap,
    # and costly to compare, which only the comparison's estimate sees.
    pytest.param(
        "{% set a = ['x' * 1000] * 1000 %}{% set b = ['x' * 1000 ~ ''] * 1000 %}{% for i in range(20) %}{% if a is eq b %}{% endif %}{% endfor %}",
        id="equality_test_in_loop",
    ),
    pytest.param(
        "{% set a = 'x' * 100000 %}{% set b = a ~ '' %}{% for i in range(100) %}{% if a <= b <= a %}{% endif %}{% endfor %}",
        id="chained_comparison_in_loop",
    ),
    # Reading `loop.depth0` costs nothing, and passing a range to `loop(x)` is charged at its size, a few bytes an
    # element: only charging the elements `loop(x)` draws can overdraw.
    pytest.param(
        "{% for x in [range(5000)] * 10 recursive %}{% if not loop.depth0 %}{{ loop(x) }}{% endif %}{% endfor %}",
        id="recursive_loop",
    ),
    pytest.param("{% for i in range(1000) %}{% set s = range(100) | map('string') | join %}{% endfor %}", id="filters_in_loop"),
    # A lazy input produces its elements as a filter draws them, at no cost any other charge sees: `reject`
    # draws every element `select` produces, and yields none.
    pytest.param("{% set s = range(1, 30000) | select | reject | first %}", id="lazy_input_drawn"),
    # `reject` draws a range at no charge per element, so only sizing the range by its length can overdraw.
    pytest.param("{% for i in range(100) %}{% set s = range(1, 100000) | reject | first %}{% endfor %}", id="range_drawn_by_a_filter"),
    pytest.param("{% for i in range(5000) %}{% set s = 'abc'.upper() %}{% endfor %}", id="method_calls_in_loop"),
    pytest.param("{% for i in range(5000) %}{% set s = [i] | first %}{% endfor %}", id="filter_calls_in_loop"),
    pytest.param("{% for i in range(10000) %}{% set t = i is odd %}{% endfor %}", id="test_calls_in_loop"),
    # What an operation converts to text is spent, whatever its result holds of it.
    pytest.param("{% set b = ['x' * 1000] * 100 %}{% for i in range(20) %}{% set s = '%.0s' % (b,) %}{% endfor %}", id="percent_cut_in_loop"),
    pytest.param("{% set b = ['x' * 1000] * 100 %}{% for i in range(20) %}{% set s = '%.0s' | format(b) %}{% endfor %}", id="format_cut_in_loop"),
    pytest.param("{% set b = [['x' * 1000] * 10] %}{% for i in range(200) %}{% set s = b | wordcount %}{% endfor %}", id="wordcount_in_loop"),
    pytest.param("{% set b = [['x' * 1000] * 100] %}{% for i in range(20) %}{% set s = b | trim(\"[]'x, \") %}{% endfor %}", id="trim_in_loop"),
    pytest.param(
        "{% set b = ['x' * 1000] * 100 %}{% for i in range(20) %}{% set s = '{!s:.0}'.format(b) %}{% endfor %}", id="str_format_cut_in_loop"
    ),
    pytest.param("{% set m = ('x' * 100000) | safe %}{% for i in range(20) %}{% set s = '{!s:.0}'.format(m) %}{% endfor %}", id="str_format_markup"),
    pytest.param(
        "{% set a = ['x' * 100000] %}{% set b = [a[0] ~ '', 1] %}{% for i in range(20) %}{% if a is lt(b) %}{% endif %}{% endfor %}",
        id="ordering_test",
    ),
    pytest.param("{% set r = range(10000) %}{% for i in range(20) %}{% if 1.5 in r %}{% endif %}{% endfor %}", id="in_range"),
    pytest.param("{% set r = range(10000) %}{% for i in range(20) %}{% if 1.5 in r == true %}{% endif %}{% endfor %}", id="in_range_chained"),
    pytest.param("{% set r = range(10000) %}{% for i in range(20) %}{% if i / 3 in r == true %}{% endif %}{% endfor %}", id="in_range_computed"),
    pytest.param(
        "{% set d = {1: 'x' * 4000} %}{% set t = 'x' * 4000 ~ '' %}{% for i in range(300) %}{% if t in d.values() %}{% endif %}{% endfor %}",
        id="in_dict_values",
    ),
    pytest.param(_NESTED + "{% for x in [ns.a, ns.b] %}{{ loop.changed(x) }}{% endfor %}", id="loop_changed"),
    pytest.param(_NESTED + "{{ ns.a is in(seq=[ns.b]) }}", id="in_test_named_argument"),
    pytest.param(_NESTED + "{{ ns.a is in([ns.b] | reverse) }}", id="in_test_lazy"),
    pytest.param(_NESTED + "{{ ns.a in ([ns.b] | reverse) }}", id="in_lazy"),
    pytest.param(_NESTED + "{{ [1] in ([ns.b] | reverse) == true }}{{ [ns.a][0] in ([ns.b] | reverse) == true }}", id="in_lazy_chained"),
    pytest.param(
        "{% block b %}" + "{% if x %}{% endif %}" * 1000 + "{% endblock %}{% for i in range(200) %}{% set s = self.b() %}{% endfor %}",
        id="block_body",
    ),
]


def _nested_list(*, depth: int, length: int) -> list[Any]:
    """A list of `length` numbers held in `depth` lists, one inside the other."""
    nested: list[Any] = [1] * length
    for _ in range(depth):
        nested = [nested]
    return nested


def _text_content(text: str) -> TextContent:
    return TextContent(text=text)


# Single steps that repeat an object of the run's data, whose text only converting it tells: each is
# refused before it allocates what the repetition asks, a few hundred megabytes.
_DATA_AMPLIFIERS = [
    pytest.param("{{ ([doc] * 20000) | join | length }}", id="join"),
    pytest.param("{{ (('%(a)s' * 20000) % {'a': doc}) | length }}", id="percent"),
    pytest.param("{{ ('{0.text}' * 20000).format(doc) | length }}", id="str_format_field"),
    pytest.param("{{ ('{a}' * 20000).format_map({'a': doc}) | length }}", id="format_map"),
    pytest.param("{{ links | urlize(target='t' * 2000) | length }}", id="urlize"),
    pytest.param("{{ (blob * 200000000) | length }}", id="bytes_repetition"),
    pytest.param("{{ ('%(text)s' * 20000) % artefact }}", id="percent_reading_fields"),
    pytest.param("{{ ([composite] * 400) | string | length }}", id="composite_parts"),
    pytest.param("{{ ([named_composite] * 400) | string | length }}", id="composite_part_names"),
    pytest.param("{{ nested_json }}", id="indented_json"),
]

# Operations that read every element of a value of the run's data, repeated.
_DATA_SCANS = [
    pytest.param("{% for i in range(20) %}{% if 'x' in listed %}{% endif %}{% endfor %}", id="in_list_content"),
    pytest.param("{% for i in range(20) %}{% if listed.short_desc %}{% endif %}{% endfor %}", id="computed_property"),
    pytest.param("{% for i in range(20) %}{% if listed['short_desc'] %}{% endif %}{% endfor %}", id="computed_property_by_item"),
    pytest.param("{% for i in range(20) %}{% if composite == same_composite %}{% endif %}{% endfor %}", id="composite_equality"),
    pytest.param("{% for i in range(20) %}{% if record == same_record %}{% endif %}{% endfor %}", id="record_equality"),
]

# Items that hold little, so that going through them takes longer than reading what they hold.
_SMALL_ITEMS = [
    pytest.param(dict, id="empty_dict"),
    pytest.param(lambda: {"a": 1}, id="dict"),
    pytest.param(lambda: as_template_value(value={}), id="empty_record"),
    pytest.param(lambda: as_template_value(value={"a": 1}), id="record"),
    pytest.param(lambda: _text_content("a"), id="model"),
]

# Every operation that hashes the tuple `key`, whose elements are hashed again each time.
_KEY_HASHINGS = [
    pytest.param("{{ {key: 1} | length }}", id="dict_literal"),
    pytest.param("{{ dict([(key, 1)]) | length }}", id="dict_call"),
    pytest.param("{{ dict([[key, 1]] | reverse) | length }}", id="dict_call_lazy"),
    pytest.param("{{ dict([[1, key] | reverse]) | length }}", id="dict_call_lazy_pair"),
    pytest.param("{% set ns = namespace([(key, 1)]) %}", id="namespace_call"),
    pytest.param("{{ {}.get(key) }}", id="dict_get"),
    pytest.param("{{ {}[key] }}", id="item_read"),
    pytest.param("{{ record.get(key) }}", id="record_get"),
    pytest.param("{{ ({}.keys() - [key]) | length }}", id="keys_difference"),
    pytest.param("{{ ({}.keys() - ([key] | reverse)) | length }}", id="keys_difference_lazy"),
    pytest.param("{{ ({}.keys() - []).union([key]) | length }}", id="set_union"),
    pytest.param("{{ ({}.keys() - []).union([key] | reverse) | length }}", id="set_union_lazy"),
]

# Ordering filters over long strings that share a prefix: few elements, each comparison scans them all.
_ORDERINGS = [
    pytest.param("{{ same | unique | list | length }}", id="unique"),
    pytest.param("{{ docs | sort(attribute='text') | length }}", id="sort_by_an_object_attribute"),
    pytest.param("{{ docs | sort(attribute='text', case_sensitive=true) | length }}", id="sort_by_an_object_attribute_case_sensitive"),
    pytest.param("{{ items | sort | length }}", id="sort"),
    pytest.param("{{ items | min | length }}", id="min"),
    pytest.param("{{ items | max(case_sensitive=true) | length }}", id="max"),
    pytest.param("{{ keyed | dictsort | length }}", id="dictsort"),
    pytest.param("{{ rows | groupby('k', case_sensitive=true) | list | length }}", id="groupby"),
]

# Operations that read a fixed part of a large value, repeated: each would overdraw the default budget
# if it were charged the whole value.
_FIXED_READS = [
    pytest.param("{% for i in range(100) %}{{ doc | length }}{{ doc | first }}{{ doc | last }}{% endfor %}", id="length_first_last"),
    pytest.param("{% for i in range(100) %}{{ lookup.get('k5') }}{{ lookup.keys() | length }}{% endfor %}", id="dict_get_and_keys"),
    pytest.param("{% for i in range(100) %}{% if doc is defined and doc is string %}y{% endif %}{% endfor %}", id="tests"),
    pytest.param("{% macro m(x) %}.{% endmacro %}{% for i in range(100) %}{{ m(doc) }}{% endfor %}", id="macro_argument"),
    pytest.param("{% for i in range(100) %}{{ doc.startswith('x') }}{{ doc | default('d') | length }}{% endfor %}", id="startswith_and_default"),
    pytest.param("{% for i in range(100) %}{{ i in numbers }}{{ 0 <= i in numbers }}{% endfor %}", id="integer_in_range"),
]

# Templates that must render exactly as Jinja's stock sandbox renders them.
_UNCHANGED = [
    pytest.param("{{ 1 < 2 < 3 }}|{{ 3 > 2 > 2 }}|{{ 1 == 1.0 }}|{{ 'a' != 'b' }}", id="comparisons"),
    pytest.param("{{ 'a' in 'abc' }}|{{ 'd' not in ['a'] }}|{{ 1 in {1: 2} }}|{{ 2 in range(3) }}|{{ 5 in range(3) | reverse }}", id="membership"),
    # Parts that are not all constants: Jinja folds a constant `~` at compile time, which drops the markup.
    pytest.param("{{ x ~ ('<b>' | safe) ~ 1 ~ [2] }}|{{ x ~ x }}", id="concat_with_markup"),
    pytest.param("<p>{{ x }}</p>{{ '<i>' }}", id="static_text_and_escaping"),
    pytest.param("{{ 'abcdef'[1:3] }}|{{ [1, 2, 3][::-1] }}|{{ 'abc'[1] }}", id="slices"),
    pytest.param("{% for i in [1, 2, 3] %}{{ loop.index }}/{{ loop.length }}/{{ loop.revindex }}/{{ loop.last }};{% endfor %}", id="loop_helpers"),
    pytest.param("{% for x in range(3) | map('string') %}{{ loop.length }}{{ x }}{% endfor %}", id="loop_length_over_lazy_iterable"),
    pytest.param(
        "{% for i in range(5) if i is odd %}{{ i }}{% else %}none{% endfor %}|{% for i in [] %}x{% else %}none{% endfor %}", id="loop_test_and_else"
    ),
    pytest.param(
        "{% for x in [[1, [2]], 3] recursive %}{% if x is iterable %}[{{ loop(x) }}]{% else %}{{ x }}{% endif %}{% endfor %}", id="recursive_loop"
    ),
    pytest.param("{% macro wrap(x) %}[{{ x }}{{ caller() }}]{% endmacro %}{% call wrap(1) %}C{% endcall %}", id="macro_with_caller"),
    pytest.param("{% set x %}a{{ 1 }}{% endset %}{{ x }}{% filter upper %}b{{ 'c' }}{% endfilter %}", id="set_and_filter_blocks"),
    # A filter block whose filter returns text prints it as it is, never escaped again under autoescape.
    pytest.param("{% filter wordwrap(3) %}aaa <b> {{ x }}{% endfilter %}|{% filter replace('a', x) %}a<i>{% endfilter %}", id="text_filter_blocks"),
    pytest.param("{{ 2 ** 10 }}|{{ 7 // 2 }}|{{ 7 % 3 }}|{{ 1.5 * 2 }}|{{ 'ab' * 3 }}|{{ [1] * 3 }}|{{ -3 + 1 }}|{{ 1 / 4 }}", id="arithmetic"),
    pytest.param("{{ '%05.1f|%s' % (3.14159, 'x') }}|{{ '%(a)s-%(a)s' % {'a': 1} }}", id="percent_format"),
    pytest.param("{{ '{:>5}|{}|{x:.2f}'.format('a', 2, x=1.5) }}|{{ '%d items' | format(3) }}", id="str_format"),
    pytest.param(
        "{{ 'a,b'.split(',') | join('-') }}|{{ 'x'.ljust(3) }}|{{ ' y '.strip() }}|{{ 'ab'.replace('a', 'c') }}|{{ ','.join(['1', '2']) }}",
        id="methods",
    ),
    pytest.param(
        "{{ [3, 1, 2] | sort | list }}|{{ [1, 1, 2] | unique | list }}|{{ [1, 2, 3] | batch(2) | list }}|{{ [1, 2, 3] | slice(2) | list }}",
        id="list_filters",
    ),
    pytest.param(
        "{{ {'b': 1, 'a': 2} | dictsort }}|{{ [1, 2, 3] | sum }}|{{ [1, 2] | min }}|{{ [1, 2] | max }}|{{ [1, 2] | first }}|{{ [1, 2] | last }}",
        id="aggregates",
    ),
    pytest.param(
        "{{ 'ab' | center(6) }}|{{ 'a\\nb' | indent(2) }}|{{ 'aaa bbb' | wordwrap(3) }}|{{ 'long text' | truncate(5, true, '') }}", id="text_filters"
    ),
    pytest.param(
        "{{ {'a': '<'} | tojson }}|{{ '<x>' | tojson }}|{{ [1, {'b': 2}] | pprint }}|{{ '<b>x</b>' | striptags }}", id="serialisation_filters"
    ),
    pytest.param("{{ '<' | escape }}|{{ 'a b' | urlencode }}|{{ 'see a.com' | urlize }}|{{ {'class': 'x'} | xmlattr }}", id="escaping_filters"),
    pytest.param(
        "{{ 'abc' | capitalize }}|{{ 'a b' | title }}|{{ ' a ' | trim }}|{{ 'a b c' | wordcount }}|{{ 1000 | filesizeformat }}",
        id="more_text_filters",
    ),
    pytest.param(
        "{{ '3' | int }}|{{ '1.5' | float }}|{{ 1.55 | round(1) }}|{{ -1 | abs }}|{{ 'abc' | reverse }}|{{ [1, 2] | reverse | list }}",
        id="number_filters",
    ),
    pytest.param("{{ x | default('d') }}|{{ [1, 2] | length }}|{{ {'a': 1} | items | list }}|{{ [1, 2] | string }}", id="misc_filters"),
    pytest.param(
        "{{ [{'a': 1}, {'a': 2}] | map(attribute='a') | select('odd') | list }}|{{ [{'a': 1}] | selectattr('a') | list | length }}",
        id="map_and_select",
    ),
    pytest.param("{{ [{'a': 1}, {'a': 1}] | groupby('a') | list | length }}|{{ [1, 2] | reject('odd') | list }}", id="groupby_and_reject"),
    pytest.param(
        "{{ 3 is odd }}{{ 'ab' is lower }}{{ nothing is defined }}{{ 2 is in [1, 2] }}{{ 1 is eq 1 }}{{ 2 is gt 1 }}{{ 'a' is string }}", id="tests"
    ),
    pytest.param("{% set ns = namespace(n=1) %}{% set ns.n = ns.n + 1 %}{{ ns.n }}|{{ dict(a=1)['a'] }}|{{ range(3) | list }}", id="globals"),
    pytest.param("{% set c = cycler('a', 'b') %}{{ c.next() }}{{ c.next() }}{% set j = joiner(',') %}{{ j() }}x{{ j() }}y", id="cycler_and_joiner"),
    pytest.param(
        "{{ (1).bit_length() }}|{{ 1.5.is_integer() }}|{{ {'a': 1}.get('a') }}|{{ [1, 2].index(2) }}|{{ (1, 2).count(1) }}", id="plain_methods"
    ),
    pytest.param(
        "{{ nope | default('d') }}|{{ nope | length }}|{{ '-'.join(nope) }}|{{ 'a' in nope }}|{% for x in nope %}x{% else %}empty{% endfor %}",
        id="undefined_values",
    ),
    pytest.param("{% macro m(v) %}{{ v is defined }}{% endmacro %}{{ m(nope) }}", id="undefined_macro_argument"),
    pytest.param(
        "{% macro show(l) %}[{{ l.index }}/{{ l.length }}]{% endmacro %}{% for i in range(3) %}{{ show(loop) }}{% endfor %}",
        id="loop_passed_to_a_macro",
    ),
    pytest.param("{{ '{:>{w}}|{a}'.format('x', w='3', a=[1]) }}|{{ '{a:>{w}}'.format_map({'a': 'y', 'w': 2}) }}", id="format_fields"),
    pytest.param(
        "{{ ['b', 'A', 'a'] | sort | join }}|{{ [{'k': 'b'}, {'k': 'a'}] | sort(attribute='k') | map(attribute='k') | join }}"
        "|{{ ['b', 'A'] | min }}|{{ {'b': 1, 'A': 2} | dictsort(by='value') }}",
        id="orderings",
    ),
    pytest.param(
        "{{ [{'a': 2, 'b': 1}, {'a': 1, 'b': 2}, {'a': 1, 'b': 1}] | sort(attribute='a,b') }}|{{ [[1, 'B'], [1, 'a']] | sort(attribute='0,1') }}"
        "|{{ [{'a': {'b': 2}}, {'a': {'b': 1}}] | sort(attribute='a.b') }}|{{ [{'k': 'x'}, {}] | groupby('k', default='A') | list }}"
        "|{{ [{'a': [1]}, {'a': [2]}] | sum('a', []) }}|{{ [{'a': 1}, {'a': 2}] | sum(attribute='a') }}",
        id="orderings_and_sums_by_attributes",
    ),
    pytest.param(
        "{{ dict([('a', 1), ['b', 2], 'cd']) }}|{{ dict({'a': 1}, b=2) }}|{{ dict([[1, 'a'] | reverse]) }}|{{ dict([((1, 2), 3)] | reverse) }}"
        "|{{ namespace([('a', 1)]).a }}|{{ namespace({'a': 1}, b=2).b }}|{{ dict() }}|{{ {(1, (2, 3)): x, 'k': 1}[(1, (2, 3))] }}",
        id="dicts_from_pairs",
    ),
    pytest.param(
        "{{ {'a': 1, 'b': 2}.keys() - ['a'] }}|{{ {(1, 2): 1}.keys() - ([(1, 2)] | reverse) }}|{{ ({'a': 1}.keys() - []).union(['a'] | reverse) }}"
        "|{{ {(1, 2): 3}.get((1, 2)) }}|{{ {}.get((1, 2), 'd') }}",
        id="keys_and_sets",
    ),
    pytest.param(
        "{{ 1.0 in range(3) }}|{{ 'a' in range(3) }}|{{ 2 in {'a': 2}.values() }}|{{ ('a', 2) in {'a': 2}.items() }}|{{ 'a' in {'a': 2}.keys() }}"
        "|{{ 1 in ([1, 2] | reverse) == true }}|{{ 1 < 2 in [2] }}"
        "|{{ 2 is in(seq=[1, 2]) }}|{{ 2 is in([1, 2] | reverse) }}|{{ 'b' not in 'abc' == true }}",
        id="more_membership",
    ),
    pytest.param(
        "{% set drawn = [1, 2, 3, 4] | reverse %}{{ 3 in drawn }}{{ drawn | list }}|{% for v in [1, 1, 2] %}{{ loop.changed(v) }}{% endfor %}",
        id="membership_stops_at_the_first_match",
    ),
    pytest.param(
        "{{ '{0!r:.3}|{0!s}|{0!a}'.format('é<b>') }}|{{ '{!r}'.format([1, x]) }}|{{ '%r %a %s %.2s %5.1f %%' % (x, 'é', [x], 'abc', 1.25) }}"
        "|{{ '%(a)s %(b)r' % {'a': [1], 'b': x} }}|{{ '%s' | format([1]) }}",
        id="conversions",
    ),
    pytest.param(
        "{{ [1, [2]] | tojson(indent='--') }}|{{ [1, [2]] | tojson(indent=2) }}|{{ {'key': [1] * 30, 'b': 'word ' * 30} | pprint }}"
        "|{{ [1, 2] | join([0]) }}|{{ 'a\\rb\\nc' | indent(2, true) }}|{{ '  aaa   bbb ccccc' | wordwrap(3) }}",
        id="indentation_and_separators",
    ),
    pytest.param(
        "{{ 15.5 | round(-1) }}|{{ 1234 | round(-2) }}|{{ 1.234 | round(2, 'ceil') }}|{{ 1.239 | round(2, 'floor') }}|{{ 'xxaxx'.strip('x') }}"
        "|{{ 'xaxbx' | trim('x') }}|{{ 'abab'.rfind('ab') }}|{{ 'a-b-c'.rsplit('-', 1) }}|{{ 'a-b'.rpartition('-') }}"
        "|{{ 'abc'.startswith(('x', 'a')) }}|{{ 'abc'.endswith('c') }}",
        id="rounding_and_stripping",
    ),
    pytest.param(
        "{{ '(see http://a.com/x_(y)). ftp:b, <a.org>...' | urlize }}|{{ 'ab:c d' | urlize(extra_schemes=['ab:']) }}|{{ [1] | urlize }}",
        id="links",
    ),
    pytest.param("{% block b %}{{ x }}{% endblock %}|{{ self.b() }}", id="blocks"),
    pytest.param(
        "{% set lazy = [1, 2] | reverse %}{{ lazy is eq(lazy) }}|{{ lazy is ne(lazy) }}|{{ 2 in lazy == lazy }}|{{ lazy | list }}",
        id="lazy_operands",
    ),
    pytest.param(
        "{% set held = ({}.keys() - []).union([1]) %}{% for name in ['isdisjoint', 'issuperset', 'issubset', 'intersection', 'union'] %}"
        "{% set lazy = [3, 2, 1] | reverse %}{{ held[name](lazy) }}{{ lazy | list }}|{% endfor %}",
        id="lazy_set_operands",
    ),
    pytest.param(
        "{% for key, rows in [[1], [2, 3]] | groupby(-2, default=0) %}{{ key }}{{ rows }}{% endfor %}|{{ [[2, 1], [1, 2]] | sort(attribute=-1) }}",
        id="negative_indices",
    ),
]

# Operations on values close to the small budget, each costing about what it reads or writes.
_LINEAR_OPERATIONS = [
    pytest.param("{% for i in range(5) %}{{ none in (rows | reverse) }}{% endfor %}", id="none_in_a_lazy_sequence"),
    pytest.param("{{ data[:2] in data }}", id="in_bytes"),
    pytest.param("{{ '{!r}'.format(accented) | length }}", id="format_repr"),
    pytest.param("{{ ('%r' % accented) | length }}", id="percent_repr"),
    pytest.param("{{ [line] | tojson(indent='    ') | length }}", id="tojson_text_indent"),
    pytest.param("{{ [line] | tojson(indent=40) | length }}", id="tojson_indent"),
    pytest.param("{% for i in range(20) %}{{ 0 <= i + 1 in numbers == numbers }}{% endfor %}", id="integer_in_a_chained_range"),
    pytest.param("{{ line.rfind(line) }}|{{ line.rfind(line * 2) }}", id="rfind_as_long_as_the_text"),
]

# Conversions to text that write several characters for each one a container holds.
_ESCAPING_CONVERSIONS = [
    pytest.param("{% for i in range(4) %}{{ '%.0a' % ([accented],) }}{% endfor %}", id="percent_ascii"),
    pytest.param("{% for i in range(4) %}{{ '{0!a:.0}'.format([accented]) }}{% endfor %}", id="format_ascii"),
    pytest.param("{% for i in range(4) %}{{ '%.0r' % ([controls],) }}{% endfor %}", id="percent_repr"),
    pytest.param("{% for i in range(4) %}{{ '%.0s' % ([controls],) }}{% endfor %}", id="percent_text"),
]


_STYLE = TemplatingStyle(tag_style=TagStyle.XML, text_format=TextFormat.PLAIN)


# A table whose two hundred columns pad three hundred one-character rows: sixty thousand cells, about sixty
# megabytes of parsed tokens, out of two kilobytes of text.
_PADDED_TABLE = "'|' ~ ('a|' * 222) ~ '\\n|' ~ ('-|' * 222) ~ '\\n' ~ ('|a\\n' * 300) ~ '\\n'"

# Markdown a template converts with the `markdown` filter, each refused before it parses or renders what it
# asks: a long source, which costs microseconds a character to parse; padded tables, which cost their cells;
# and a reference used thousands of times, whose destination is printed at every use.
_MARKDOWN_AMPLIFIERS = [
    pytest.param("{{ ('**a ' * 100000) | markdown }}", id="long_source"),
    pytest.param("{{ ((" + _PADDED_TABLE + ") * 3) | markdown }}", id="padded_tables"),
    pytest.param("{{ ('[a][r] ' * 2000 ~ '\\n\\n[r]: /' ~ 'y' * 20000) | markdown }}", id="reused_reference"),
]

# What a refused conversion may hold before the refusal: the source and its table scan, never its tokens
# or its output.
_MARKDOWN_REFUSAL_PEAK_BYTES = 32 * 1024 * 1024

# A Markdown value an HTML template converts again at every print, escape, join or format, the last only in
# async mode, where Pipelex's own `format` filter is registered.
_MARKDOWN_CONVERSIONS = [
    *(
        pytest.param(template_source, is_async, id=f"{name}-{'async' if is_async else 'sync'}")
        for name, template_source in (
            ("print", "{% for i in range(100) %}{{ report }}{% endfor %}"),
            ("escape", "{% for i in range(100) %}{{ report | e }}{% endfor %}"),
            ("join", "{{ ([report] * 100) | join }}"),
        )
        for is_async in (False, True)
    ),
    pytest.param("{% for i in range(100) %}{{ report | format }}{% endfor %}", True, id="format-async"),
]

_MARKDOWN_REPORT = "## Findings\n\nSome *text* with a [link](https://a.co), `code` and more.\n\n- one\n- two\n\n" * 300

_MARKDOWN_SAMPLE = (
    "# Report\n\n| a | b |\n| :- | -: |\n| 1 | 2 |\n| 3 |\n\n> quoted **bold** and ~~gone~~\n\n"
    'See [the docs][docs] and [again][docs], ![a chart](https://a.co/c.png "Chart"), https://a.co & <tags>.\n\n'
    "```python\nprint('<x>')\n```\n\n[docs]: https://a.co/docs \"The docs\"\n"
)


def _make_html_template(template_source: str, *, is_async: bool) -> Any:
    return make_jinja2_env_without_loader(TemplateCategory.HTML, enable_async=is_async).from_string(template_source)


def _render_html(template_source: str, *, is_async: bool, **context: Any) -> str:
    template = _make_html_template(template_source, is_async=is_async)
    context[Jinja2ContextKey.TEXT_FORMAT] = TextFormat.PLAIN
    if is_async:
        return cast("str", asyncio.run(template.render_async(**context)))
    return cast("str", template.render(**context))


class _Document:
    """An object of the run's data whose text is an attribute, read the way a filter reads it."""

    def __init__(self, text: str) -> None:
        self.text = text


class _CountedHash:
    """A value counting how many times it is hashed."""

    def __init__(self) -> None:
        self.hash_count = 0

    @override
    def __hash__(self) -> int:
        self.hash_count += 1
        return 1


class _Unread(tuple[Any, ...]):
    """A sequence that fails when it is gone through."""

    __slots__ = ()

    @override
    def __iter__(self) -> Iterator[Any]:
        msg = "gone through"
        raise RuntimeError(msg)


class _Opaque:
    """An object of the run's data whose `repr` fails, as nothing a template does should call it."""

    @override
    def __repr__(self) -> str:
        msg = "repr taken"
        raise RuntimeError(msg)


@pytest.mark.timeout(60)
class TestRenderBudget:
    @pytest.mark.parametrize("template_source", _AMPLIFIERS)
    @pytest.mark.parametrize("is_async", [False, True])
    def test_single_step_refused_before_it_runs(self, template_source: str, is_async: bool) -> None:
        # Refused after it ran, a step would still fail the render, having allocated gigabytes first. What
        # the render allocates before the refusal is its inputs, which fit in the budget.
        assert _refused_render_peak_bytes(lambda: _render(template_source, is_async=is_async)) < DEFAULT_RENDER_BUDGET_UNITS

    @pytest.mark.parametrize("template_source", _REPEATED_STEPS)
    @pytest.mark.parametrize("is_async", [False, True])
    def test_repeated_steps_overdraw(self, template_source: str, is_async: bool) -> None:
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=_SMALL_BUDGET, is_async=is_async)

    @pytest.mark.parametrize("template_source", _DATA_AMPLIFIERS)
    def test_repeated_data_is_refused_before_it_is_built(self, template_source: str) -> None:
        context: dict[str, Any] = {
            "doc": _text_content("x" * 10_000),
            "links": _text_content("a.com " * 10_000),
            "blob": b"x",
            "artefact": StuffArtefact(
                StuffFactory.make_stuff(
                    concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
                    content=_text_content("x" * 10_000),
                    name="doc",
                )
            ),
            "composite": CompositeContent.model_validate({"part": ["x" * 100] * 100}),
            "named_composite": CompositeContent.model_validate({"x" * 10_000: 1}),
            "nested_json": JSONContent(json_obj={"nested": _nested_list(depth=300, length=4000)}),
        }
        template = PipelexTemplateEnvironment(render_budget_units=_SMALL_BUDGET).from_string(template_source)
        assert _refused_render_peak_bytes(lambda: template.render(**context)) < 4 * _SMALL_BUDGET

    @pytest.mark.parametrize("template_source", _DATA_SCANS)
    def test_going_through_run_data_is_charged_at_every_time(self, template_source: str) -> None:
        texts = [str(index) for index in range(10_000)]
        context: dict[str, Any] = {
            "listed": ListContent(items=[_text_content(text) for text in texts]),
            "composite": CompositeContent.model_validate({"part": texts}),
            "same_composite": CompositeContent.model_validate({"part": list(texts)}),
            "record": as_template_value(value={"part": texts}),
            "same_record": as_template_value(value={"part": list(texts)}),
        }
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=_SMALL_BUDGET, **context)

    @pytest.mark.parametrize("make_item", _SMALL_ITEMS)
    def test_comparing_many_small_items_is_charged_for_going_through_them(self, make_item: Callable[[], Any]) -> None:
        left, right = ([make_item() for _ in range(1000)] for _ in range(2))
        # One comparison fits in the budget, and every comparison goes through the items again.
        assert _render("{{ left == right }}", budget=3 * _SMALL_BUDGET, left=left, right=right) == "True"
        with pytest.raises(RenderBudgetExceededError):
            _render("{% for i in range(5) %}{% if left == right %}{% endif %}{% endfor %}", budget=3 * _SMALL_BUDGET, left=left, right=right)

    def test_comparing_a_record_held_many_times_is_charged_every_time(self) -> None:
        # The two records are gone through once, and compared at every place the lists hold them:
        # building the lists and going through them fit in the budget.
        left, right = (as_template_value(value={}) for _ in range(2))
        template_source = "{% set a = [left] * 5000 %}{% set b = [right] * 5000 %}{% for i in range(5) %}{% if a == b %}{% endif %}{% endfor %}"
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=3 * _SMALL_BUDGET, left=left, right=right)

    def test_records_are_looked_up_among_hundreds(self) -> None:
        records = as_template_value(value=[{"id": index, "name": f"row {index}"} for index in range(500)])
        models = [_text_content(f"row {index}") for index in range(500)]
        template_source = (
            "{% set ns = namespace(found=0) %}{% for r in rows %}{% if r in rows %}{% set ns.found = ns.found + 1 %}{% endif %}{% endfor %}"
        )
        for rows in (records, models):
            assert _render(template_source + "{{ ns.found }}", rows=rows) == "500"

    @pytest.mark.parametrize("template_source", _KEY_HASHINGS)
    @pytest.mark.parametrize("is_async", [False, True])
    def test_a_tuple_key_is_charged_before_it_is_hashed(self, template_source: str, is_async: bool) -> None:
        element = _CountedHash()
        context: dict[str, Any] = {"key": ((element,) * 1000,) * 1000, "record": as_template_value(value={"a": 1})}
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=_SMALL_BUDGET, is_async=is_async, **context)
        assert element.hash_count == 0

    def test_ordinary_run_data_is_estimated_close_to_its_text(self) -> None:
        # The estimate of a value counts the indentation of its lines, and stays near the text it renders to.
        rows = [{"name": f"row {index}", "tags": ["a", "b"]} for index in range(1000)]
        content = JSONContent(json_obj={"rows": rows})
        assert len(content.rendered_plain()) <= data_text_bound(content, limit=DEFAULT_RENDER_BUDGET_UNITS) <= 10 * len(content.rendered_plain())

    def test_rendering_with_images_is_estimated_item_by_item(self) -> None:
        template = make_jinja2_env_without_loader(TemplateCategory.LLM_PROMPT, enable_async=False).from_string(
            "{{ ([doc] * 30000) | with_images | length }}"
        )
        context: dict[str, Any] = {"doc": _text_content("x" * 10_000), Jinja2ContextKey.TEXT_FORMAT: TextFormat.PLAIN}
        assert _refused_render_peak_bytes(lambda: template.render(**context)) < DEFAULT_RENDER_BUDGET_UNITS

    @pytest.mark.parametrize("template_source", _ORDERINGS)
    def test_ordering_is_charged_for_its_comparisons(self, template_source: str) -> None:
        items = ["x" * 100_000 + str(index) for index in range(100)]
        context: dict[str, Any] = {
            "items": items,
            "keyed": dict.fromkeys(items, 1),
            "rows": [{"k": item} for item in items],
            "docs": [_Document(item) for item in items],
            "same": ["X" * 100_000] * 100,
        }
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=_SMALL_BUDGET, **context)

    def test_comparing_models_weighs_their_fields(self) -> None:
        # Two equal texts of distinct strings, compared character by character; their models' `repr` is short.
        left = _text_content("x" * 2_000_000)
        right = _text_content("".join(["x" * 1_000_000, "x" * 1_000_000]))
        with pytest.raises(RenderBudgetExceededError):
            _render("{{ left == right }}", budget=_SMALL_BUDGET, left=left, right=right)

    @pytest.mark.parametrize("template_source", ["{{ big }}", "{{ ('' | safe) ~ big }}"])
    def test_escaped_text_is_estimated_before_it_is_escaped(self, template_source: str) -> None:
        # Printed under autoescape, or joined to markup, `<` grows fourfold: the text fits the budget, its
        # escaped form does not.
        template = PipelexTemplateEnvironment(autoescape=True, render_budget_units=_SMALL_BUDGET).from_string(template_source)
        big = "<" * 600_000
        assert _refused_render_peak_bytes(lambda: template.render(big=big)) < _SMALL_BUDGET

    @pytest.mark.parametrize("autoescape", [False, True])
    def test_escaping_is_estimated(self, autoescape: bool) -> None:
        # Printing, joining and escaping under autoescape grow `<` fourfold, which the estimate counts.
        with pytest.raises(RenderBudgetExceededError):
            _render("{{ big | escape }}{{ big ~ '' }}", budget=_SMALL_BUDGET, autoescape=autoescape, big="<" * 300_000)

    @pytest.mark.parametrize("view", ["keys", "values", "items"])
    def test_dict_view_is_sized_by_its_length(self, view: str) -> None:
        # A dict's view is a few bytes, and `reject` iterates all of it.
        template_source = f"{{% for i in range(100) %}}{{% set s = big.{view}() | reject | first %}}{{% endfor %}}"
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=_SMALL_BUDGET, big={number: number for number in range(1, 100_000)})

    def test_included_template_spends_from_the_includer_budget(self) -> None:
        env = PipelexTemplateEnvironment(loader=DictLoader({"child": "{{ big }}"}), render_budget_units=_SMALL_BUDGET)
        template = env.from_string("{% for i in range(1000) %}{% include 'child' %}{% endfor %}")
        with pytest.raises(RenderBudgetExceededError):
            template.render(big="x" * 10_000)

    def test_caller_finalize_output_is_charged(self) -> None:
        def inflate(_value: object) -> str:
            return "y" * 100_000

        env = PipelexTemplateEnvironment(finalize=inflate, render_budget_units=_SMALL_BUDGET)
        with pytest.raises(RenderBudgetExceededError):
            env.from_string("{% for i in range(100) %}{{ i }}{% endfor %}").render()

    def test_refusal_names_the_operation_and_never_the_source(self) -> None:
        template_source = "{{ 'secret-marker'.ljust(1000000000) }}"
        with pytest.raises(RenderBudgetExceededError, match=r"calling the method 'ljust' of a 'str' value") as exc_info:
            _render(template_source)
        assert "secret-marker" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_deep_recursion_is_a_budget_error(self) -> None:
        with pytest.raises(Jinja2TemplateBudgetError, match="deeper than Python allows"):
            await render_jinja2_async(
                template_source="{% macro f(n) %}{{ f(n + 1) }}{% endmacro %}{{ f(0) }}",
                template_category=TemplateCategory.LLM_PROMPT,
                templating_context={},
                templating_style=_STYLE,
            )

    @pytest.mark.parametrize("template_source", _MARKDOWN_AMPLIFIERS)
    @pytest.mark.parametrize("is_async", [False, True])
    def test_markdown_conversion_refused_before_it_parses_or_renders(self, template_source: str, is_async: bool) -> None:
        peak_bytes = _refused_render_peak_bytes(lambda: _render_html(template_source, is_async=is_async))
        assert peak_bytes < _MARKDOWN_REFUSAL_PEAK_BYTES

    @pytest.mark.parametrize(("template_source", "is_async"), _MARKDOWN_CONVERSIONS)
    def test_markdown_value_is_charged_at_every_conversion(self, template_source: str, is_async: bool) -> None:
        # Each conversion of this report costs about a third of the default budget, and takes a few
        # milliseconds whatever it is charged: printed a hundred times, it is refused at the fourth.
        report = MarkdownContent(text=_MARKDOWN_REPORT)
        with pytest.raises(RenderBudgetExceededError, match="converting Markdown to HTML"):
            _render_html(template_source, is_async=is_async, report=report)

    @pytest.mark.parametrize("is_async", [False, True])
    def test_markdown_renders_as_outside_any_render(self, is_async: bool) -> None:
        rendered = _render_html(
            "{{ notes | markdown }}|{{ report }}", is_async=is_async, notes=_MARKDOWN_SAMPLE, report=MarkdownContent(text=_MARKDOWN_SAMPLE)
        )
        assert active_render_budget() is None
        expected = render_markdown_as_html(_MARKDOWN_SAMPLE)
        assert rendered == f"{expected}|{expected}"

    def test_markdown_the_budget_admits_parses_within_it(self) -> None:
        # Unclosed emphasis leaves a text token per delimiter, which markdown-it's own join held a copy of
        # every prefix of: thirty thousand characters peaked at over three hundred megabytes.
        tracemalloc.start()
        try:
            rendered = _render_html("{{ ('**a ' * 7500) | markdown }}", is_async=False)
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(rendered) > 30_000
        assert peak_bytes < _MARKDOWN_REFUSAL_PEAK_BYTES

    def test_the_active_budget_ends_with_its_render(self) -> None:
        with pytest.raises(RenderBudgetExceededError):
            _render_html("{{ ('**a ' * 100000) | markdown }}", is_async=False)
        assert active_render_budget() is None

    @pytest.mark.parametrize("method", ["count", "index"])
    @pytest.mark.parametrize("container", ["list", "tuple"])
    def test_searching_a_sequence_is_charged_for_its_comparisons(self, method: str, container: str) -> None:
        # Two equal strings that are distinct objects compare character by character.
        needle = "".join(["x" * 1000, "y"])
        items = ["x" * 1000 + "y" for _ in range(999)] + [needle]
        sequence: Any = items if container == "list" else tuple(items)
        with pytest.raises(RenderBudgetExceededError):
            _render(
                f"{{% for i in range(20) %}}{{% set c = seq.{method}(needle) %}}{{% endfor %}}", budget=_SMALL_BUDGET, seq=sequence, needle=needle
            )

    @pytest.mark.parametrize(
        "template_source", ["{{ big.values() }}", "{{ big.items() }}", "{{ 'a' ~ big.values() }}", "{{ big.values() | string }}"]
    )
    def test_a_dict_view_is_estimated_before_it_is_printed(self, template_source: str) -> None:
        big = {"k": ["x" * 1000] * 5000, **{f"k{index}": "y" * 1000 for index in range(2000)}}
        template = PipelexTemplateEnvironment(render_budget_units=_SMALL_BUDGET).from_string(template_source)
        assert _refused_render_peak_bytes(lambda: template.render(big=big)) < 4 * _SMALL_BUDGET

    @pytest.mark.parametrize("filter_name", ["upper", "lower", "capitalize", "title", "trim", "markdown"])
    def test_a_container_is_estimated_before_a_filter_converts_it(self, filter_name: str) -> None:
        env = PipelexTemplateEnvironment(autoescape=True, render_budget_units=_SMALL_BUDGET)
        env.filters["markdown"] = markdown_to_html
        template = env.from_string(f"{{{{ items | {filter_name} }}}}")
        assert _refused_render_peak_bytes(lambda: template.render(items=["x" * 1000] * 5000)) < 4 * _SMALL_BUDGET

    def test_a_percent_key_left_open_is_read_in_one_pass(self) -> None:
        # A quadratic scan of `%(` would take minutes here; Python refuses the format string at once.
        with pytest.raises(ValueError, match="incomplete format key"):
            _render("{{ ('%(' * 200000) % {} }}")

    def test_a_long_word_under_its_width_is_read_in_one_pass(self) -> None:
        # A run of non-space characters one short of the width is rescanned from every start by a pattern.
        template_source = "{{ (('a' * 199999 ~ ' ') * 2) | wordwrap(199999) | length }}"
        assert _render(template_source) == _render_stock(template_source)

    def test_stripping_tags_from_a_data_object_reads_its_text(self) -> None:
        text = "word " * 2400
        assert _render("{{ doc | striptags }}", doc=_text_content(text)) == _render("{{ text | striptags }}", text=text)

    @pytest.mark.builds_problems_without_required_params(
        reason="builds the error with a message alone, outside any pipe and any render, to check the code each owner gives it"
    )
    def test_budget_error_is_the_method_s_or_the_input_s(self) -> None:
        """A method's template past its budget is the method's to fix; a Pipelex template's, the caller's input."""
        method_fault = Jinja2TemplateBudgetError("refused by the render budget").to_problem(view=ProblemView.CALLER)
        assert method_fault.code == CoreCode.PIPE_TEMPLATE_BUDGET_EXCEEDED
        assert method_fault.domain == ProblemDomain.METHOD
        input_fault = Jinja2TemplateBudgetError("refused by the render budget").with_error_code(CoreCode.INPUT_TOO_LARGE)
        assert input_fault.to_problem(view=ProblemView.CALLER).domain == ProblemDomain.INPUT

    @pytest.mark.parametrize("template_source", _UNCHANGED)
    @pytest.mark.parametrize("autoescape", [False, True])
    @pytest.mark.parametrize("is_async", [False, True])
    def test_renders_as_the_stock_sandbox(self, template_source: str, autoescape: bool, is_async: bool) -> None:
        context: dict[str, Any] = {"x": "<&>"}
        assert _render(template_source, autoescape=autoescape, is_async=is_async, **context) == _render_stock(
            template_source, autoescape=autoescape, is_async=is_async, **context
        )

    @pytest.mark.parametrize("template_source", _FIXED_READS)
    def test_reading_part_of_a_large_value_stays_cheap(self, template_source: str) -> None:
        context: dict[str, Any] = {"doc": "x" * 2_000_000, "lookup": {f"k{index}": index for index in range(100_000)}, "numbers": range(10**9)}
        assert _render(template_source, **context) == _render_stock(template_source, **context)

    @pytest.mark.parametrize(
        "condition", ["rows == none", "none == rows", "rows != 'x'", "rows == []", "rows == fewer", "rows in []", "rows in [none, '', []]"]
    )
    def test_telling_a_long_list_apart_at_once_stays_cheap(self, condition: str) -> None:
        rows = [{"id": index} for index in range(5000)]
        template_source = f"{{% for i in range(20) %}}{{{{ {condition} }}}}{{% endfor %}}"
        context: dict[str, Any] = {"rows": rows, "fewer": rows[1:]}
        assert _render(template_source, budget=4 * _SMALL_BUDGET, **context) == _render_stock(template_source, **context)

    def test_a_sequence_too_long_for_the_budget_is_not_gone_through(self) -> None:
        assert comparison_units(operator="in", left=[1], right=_Unread([None] * 1000), limit=100) > 100

    @pytest.mark.parametrize("is_async", [False, True])
    @pytest.mark.parametrize(
        ("template_source", "refusal", "message"),
        [
            ("{{ row | attr(name) }}", FilterArgumentError, "'attr' takes the name of an attribute as a text"),
            ("{{ row | attr(name=name) }}", FilterArgumentError, "'attr' takes the name of an attribute as a text"),
            ("{{ [row] | map('attr', name) | list }}", FilterArgumentError, "'attr' takes the name of an attribute as a text"),
            ("{{ [row] | map(name) | list }}", TemplateRuntimeError, "A filter is named by a text"),
            ("{{ [row] | select(name) | list }}", TemplateRuntimeError, "A test is named by a text"),
            ("{{ [row] | reject(name) | list }}", TemplateRuntimeError, "A test is named by a text"),
            ("{{ [row] | selectattr('id', name) | list }}", TemplateRuntimeError, "A test is named by a text"),
            ("{{ [row] | rejectattr('id', name) | list }}", TemplateRuntimeError, "A test is named by a text"),
            ("{{ 1.5 | round(0, name) }}", FilterArgumentError, "'round' takes the name of its method as a text"),
        ],
    )
    def test_a_name_that_is_no_text_is_not_looked_up(self, template_source: str, refusal: type[Exception], message: str, is_async: bool) -> None:
        counted = _CountedHash()
        with pytest.raises(refusal, match=message):
            _render(template_source, is_async=is_async, row={"id": 1}, name=(counted,))
        assert counted.hash_count == 0

    @pytest.mark.parametrize("method", ["ceil", "floor"])
    @pytest.mark.parametrize("value", ["12", Markup("12"), b"12", [1, 2], (1, 2)])
    def test_a_sequence_is_not_rounded(self, value: Any, method: str) -> None:
        with pytest.raises(FilterArgumentError, match="'round' takes a number"):
            _render("{{ value | round(3, method) }}", value=value, method=method)

    @pytest.mark.parametrize(
        "template_source",
        [
            "{{ row | attr('items') is callable }}|{{ [row] | map(attribute='id') | list }}|{{ ['a'] | map('upper') | list }}",
            "{{ [] | map(5) | list }}|{{ [] | select(5) | list }}",
            "{{ [0, 1] | select | list }}|{{ [1, 2] | reject('odd') | list }}|{{ [row] | selectattr('id', 'eq', 1) | list }}",
            "{{ 1.234 | round(2, 'ceil') }}|{{ 1234 | round(-2, 'floor') }}|{{ true | round(1, 'ceil') }}|{{ price | round(1, 'floor') }}",
            "{{ 1.25 | round(1) }}|{{ 1234 | round(-2) }}|{{ price | round(1) }}",
        ],
    )
    def test_names_and_numbers_are_read_as_jinja_reads_them(self, template_source: str) -> None:
        context: dict[str, Any] = {"row": {"id": 1}, "price": Decimal("12.34")}
        assert _render(template_source, **context) == _render_stock(template_source, **context)

    @pytest.mark.parametrize("template_source", _LINEAR_OPERATIONS)
    def test_a_linear_operation_costs_about_what_it_reads(self, template_source: str) -> None:
        context: dict[str, Any] = {
            "rows": [["x" * 10_000] for _ in range(100)],
            "data": bytes(300_000),
            "accented": "é\n" * 100_000,
            "line": "x" * 60_000,
            "numbers": range(100_000),
        }
        assert _render(template_source, budget=_SMALL_BUDGET, **context) == _render_stock(template_source, **context)

    @pytest.mark.parametrize("template_source", _ESCAPING_CONVERSIONS)
    def test_a_conversion_is_charged_for_the_escapes_it_writes(self, template_source: str) -> None:
        with pytest.raises(RenderBudgetExceededError):
            _render(template_source, budget=_SMALL_BUDGET, accented="é" * 80_000, controls="\x01" * 80_000)

    def test_pretty_printing_is_refused_before_its_text_is_split(self) -> None:
        template = PipelexTemplateEnvironment(render_budget_units=_SMALL_BUDGET).from_string("{{ held | pprint | length }}")
        held = {"key": "ab " * 500_000}
        assert _refused_render_peak_bytes(lambda: template.render(held=held)) < _SMALL_BUDGET

    @pytest.mark.parametrize("is_async", [False, True])
    def test_comparing_objects_never_takes_their_repr(self, is_async: bool) -> None:
        template_source = "{{ obj == obj }}|{{ obj in [obj] }}|{{ obj != 1 }}"
        context: dict[str, Any] = {"obj": _Opaque()}
        assert _render(template_source, is_async=is_async, **context) == _render_stock(template_source, is_async=is_async, **context)

    def test_each_render_gets_its_own_budget(self) -> None:
        env = PipelexTemplateEnvironment(render_budget_units=_SMALL_BUDGET)
        template = env.from_string("{{ big }}")
        # Each render spends most of its budget, which only works if every render gets a new one.
        for _ in range(3):
            assert len(template.render(big="x" * 700_000)) == 700_000

    def test_large_text_in_an_escaping_template(self) -> None:
        # A 20 MB string of plain text prints under autoescape: its escaped length is counted, not guessed.
        big = "a" * 20_000_000
        assert len(_render("{{ big }}{{ big | escape }}", autoescape=True, big=big)) == 40_000_000

    @pytest.mark.parametrize("is_async", [False, True])
    def test_a_filter_block_prints_a_result_that_is_no_text_as_a_tag_prints_it(self, is_async: bool) -> None:
        # Jinja writes a filter block's result out as it is, which fails the render's join for anything but text.
        rendered = _render("{% filter length %}abc{% endfilter %}|{% filter list %}ab{% endfilter %}", is_async=is_async)
        assert rendered == _render("{{ 'abc' | length }}|{{ 'ab' | list }}", is_async=is_async) == "3|['a', 'b']"

    def test_a_filter_block_s_result_that_is_no_text_is_escaped_as_a_printed_value(self) -> None:
        rendered = _render("{% filter list %}<{% endfilter %}", autoescape=True)
        assert rendered == _render("{{ '<' | list }}", autoescape=True) == "[&#39;&lt;&#39;]"

    def test_a_filter_block_s_result_goes_through_the_caller_s_finalize(self) -> None:
        def blank_none(value: object) -> object:
            return "" if value is None else value

        env = PipelexTemplateEnvironment(finalize=blank_none)
        # An empty body is false, so `default(none, true)` returns None, which the caller's finalize blanks.
        assert env.from_string("[{% filter default(none, true) %}{% endfilter %}]").render() == "[]"

    @pytest.mark.parametrize(
        ("block_source", "printed_source"),
        [
            pytest.param("{% filter upper %}{{ big }}{% endfilter %}", "{{ big }}{{ big | upper }}", id="text"),
            pytest.param("{% filter list %}{{ big }}{% endfilter %}", "{{ big }}{{ big | list }}", id="no_text"),
        ],
    )
    @pytest.mark.parametrize("is_async", [False, True])
    def test_a_filter_block_s_result_is_charged_as_a_print(self, block_source: str, printed_source: str, is_async: bool) -> None:
        # The block prints its body's value, then the filter's result; the printed form prints the same two values.
        big = "x" * 10_000
        assert _spent(block_source, is_async=is_async, big=big) == _spent(printed_source, is_async=is_async, big=big)

    def test_caller_finalize_still_applies(self) -> None:
        def blank_none(value: object) -> object:
            return "" if value is None else value

        env = PipelexTemplateEnvironment(finalize=blank_none)
        assert env.from_string("{{ nothing }}|{{ none }}|{{ 1 }}").render(nothing=None) == "||1"

    @pytest.mark.parametrize(
        "template_source",
        ["{% block one %}{{ body }}{% endblock %}", "{% macro one() %}{{ body }}{% endmacro %}{% set made = one() %}{{ made }}"],
    )
    def test_a_body_prints_nothing_of_its_own_through_the_caller_s_finalize(self, template_source: str) -> None:
        printed: list[object] = []

        def record(value: object) -> object:
            printed.append(value)
            return value

        assert PipelexTemplateEnvironment(finalize=record).from_string(template_source).render(body="text") == "text"
        assert set(printed) == {"text"}

    def test_finalize_assigned_after_construction_is_refused(self) -> None:
        env = PipelexTemplateEnvironment()
        env.finalize = str
        with pytest.raises(RuntimeError, match="takes its finalize at construction"):
            env.from_string("{{ 1 }}")

    def test_every_jinja_filter_and_test_is_classified(self) -> None:
        filters = cast("dict[str, Callable[..., Any]]", jinja2.filters.FILTERS)
        tests = cast("dict[str, Callable[..., Any]]", jinja2.tests.TESTS)
        assert [name for name, function in filters.items() if function not in FILTER_COSTS] == []
        assert [name for name, function in tests.items() if function not in TEST_COSTS] == []

    @pytest.mark.parametrize("category", list(TemplateCategory))
    def test_every_registered_filter_and_test_is_charged(self, category: TemplateCategory) -> None:
        env = make_jinja2_env_without_loader(category)
        env.filters["late"] = jinja2.filters.FILTERS["upper"]
        env.from_string("{{ 1 }}")
        for name, function in env.filters.items():
            assert name in INTERNAL_FILTERS or getattr(function, CHARGED_MARK, False), name
        for name, function in env.tests.items():
            assert getattr(function, CHARGED_MARK, False), name

    def test_unclassified_filter_is_refused_before_any_template_compiles(self) -> None:
        env = PipelexTemplateEnvironment()
        env.filters["shout"] = str.upper
        with pytest.raises(TypeError, match="has no cost in the render budget's tables"):
            env.from_string("{{ 'a' }}")

    @pytest.mark.parametrize("plain_type", list(PLAIN_VALUE_METHOD_COSTS))
    def test_every_plain_method_is_classified(self, plain_type: type) -> None:
        """A method a later Python adds fails here until someone decides what it costs."""
        instance_methods = {
            name
            for name in dir(plain_type)
            if not name.startswith("_")
            and callable(member := inspect.getattr_static(plain_type, name))
            and not isinstance(member, (classmethod, staticmethod))
            and type(member).__name__ not in {"classmethod_descriptor", "builtin_function_or_method"}
        }
        allowed = set(PLAIN_VALUE_METHOD_COSTS[plain_type])
        refused = set(REFUSED_PLAIN_VALUE_METHODS.get(plain_type, {}))
        assert not allowed & refused
        assert instance_methods <= allowed | refused, sorted(instance_methods - allowed - refused)

    def test_plain_types_cover_the_sandbox(self) -> None:
        assert set(PLAIN_VALUE_METHOD_COSTS) == {
            str,
            Markup,
            int,
            bool,
            float,
            Decimal,
            date,
            datetime,
            time,
            timedelta,
            list,
            tuple,
            dict,
            set,
            frozenset,
        }
