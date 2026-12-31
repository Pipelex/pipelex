"""What a render is charged for reads, loop bodies and run data, and the bounds on parsing and caching a template.

- Every attribute or item a template reads is charged, and every turn of a loop is charged for the nodes of its body,
  so a long loop body costs in proportion to its length.
- A value of the run's data is sized before it is converted to text, so one that renders to far more text than what
  is left, or takes longer to convert than what is left allows, is refused before any conversion starts, and every
  conversion is charged for its time as well as its text.
- A refusal says which kind of operation passed the budget and the bound it passed.
- A template holding more nodes than the deployment compiles is refused when it is parsed.
- The read paths kept per template stay within a byte budget.
- A long template is compiled in a worker thread, off the event loop, and inline on a loop no thread can wake, such as
  the deterministic loop that runs Temporal workflow code.
"""

from __future__ import annotations

import asyncio
import random
import sys
import threading
from collections import OrderedDict
from datetime import date
from enum import Enum
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import pytest
from jinja2.utils import Namespace
from mthds.protocol.problem.registry import PipeTemplateBudgetExceededOperation
from pydantic import BaseModel, ConfigDict, Field, create_model

from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.jinja2 import jinja2_parsing, jinja2_rendering
from pipelex.tools.jinja2.exceptions import Jinja2TemplateBudgetError, Jinja2TemplateInvalidError, Jinja2TemplateSyntaxError, TemplateSizeError
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.jinja2.jinja2_parsing import check_jinja2_parsing, parse_jinja2_template
from pipelex.tools.jinja2.jinja2_render_budget import (
    DATA_FIELD_UNITS,
    DATA_OBJECT_UNITS,
    DEFAULT_RENDER_BUDGET_UNITS,
    NODE_UNITS,
    RenderBudget,
    RenderBudgetExceededError,
    data_conversion_units,
    data_text_bound,
    json_indentation_units,
    key_indentation_units,
    repr_size,
    spending_from,
    text_size,
)
from pipelex.tools.jinja2.jinja2_render_charging import RENDER_BUDGET_KEY
from pipelex.tools.jinja2.jinja2_required_variables import ReadPathsCache, detect_jinja2_read_paths
from pipelex.tools.jinja2.jinja2_sandbox import PipelexTemplateEnvironment
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.jinja2.template_owner import TemplateOwner
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle
from pipelex.tools.templating.text_format import TextFormat

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_STYLE = TemplatingStyle(tag_style=TagStyle.XML, text_format=TextFormat.PLAIN)
_LONG_TEMPLATE = "{{ a }}" * 80


class _LoopWithoutThreadsLikeAWorkflow(asyncio.SelectorEventLoop):
    """A real event loop that, like the deterministic loop running Temporal workflow code, lends no thread and takes no callback from one."""

    call_soon_threadsafe = asyncio.AbstractEventLoop.call_soon_threadsafe  # type: ignore[assignment]
    run_in_executor = asyncio.AbstractEventLoop.run_in_executor  # type: ignore[assignment]


def _spent(template_source: str, **context: Any) -> int:
    """The units one render of `template_source` spends."""
    budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
    PipelexTemplateEnvironment().from_string(template_source).render(**context, **{RENDER_BUDGET_KEY: budget})
    return budget.total - budget.remaining


def _loop_over_blocks(*, block: str, count: int, turns: int = 100) -> str:
    return "{% set ns = namespace(a=1) %}{% for i in range(" + str(turns) + ") %}" + block * count + "{% endfor %}"


class _Pair(StructuredContent):
    """A structure holding the same part under both of its fields, as a construct step's output can."""

    left: Any
    right: Any


def _shared_parts(*, levels: int, leaf_text: str = "a short leaf") -> Any:
    value: Any = TextContent(text=leaf_text)
    for _ in range(levels):
        value = _Pair(left=value, right=value)
    return value


class _PlainRecord(BaseModel):
    """A model of the run's data that renders in no format of its own, which the `format` filter passes through."""

    part: Any


class _PlainText(StructuredContent):
    """A structure of the run's data holding one text."""

    text: str


class _Measure(NamedTuple):
    measured_length_in_millimetres_as_printed: int
    measured_height_in_millimetres_as_printed: int


class _Rows(OrderedDict[str, int]):
    """A dict with fields of its own, which it does not print."""

    _fields = None


class _Shade(Enum):
    LIGHT_GREY = "light grey"


_LONG_NAME = "description_of_" + "the_" * 60 + "item"


def _record_with_long_names(*, part: Any) -> Any:
    """A structure whose class and one field have long names."""
    fields: dict[str, Any] = {_LONG_NAME: (Any, ...)}
    record_class: Any = create_model(f"RecordOf{_LONG_NAME}", __base__=StructuredContent, **fields)
    return record_class(**{_LONG_NAME: part})


def _linked_namespaces(*, count: int) -> list[Namespace]:
    """Namespaces that each hold a list of all the others."""
    namespaces = [Namespace() for _ in range(count)]
    for namespace in namespaces:
        namespace["others"] = [other for other in namespaces if other is not namespace]
    return namespaces


def _random_linked_value(*, generator: random.Random) -> Any:
    """A few containers holding texts, numbers and one another, some of them several times and some in a circle."""
    containers: list[Any] = [generator.choice([list, dict, Namespace])() for _ in range(generator.randint(1, 6))]
    for container in containers:
        for index in range(generator.randint(1, 4)):
            element = generator.choice([*containers, *containers, "a text", "l'été\n", 12, 1.5, None, _Shade.LIGHT_GREY])
            if isinstance(container, list):
                cast("list[Any]", container).append(element)
            else:
                container[f"key_{index}"] = element
    return containers


# The templates that convert a value of the run's data to text: printing it, formatting, tagging or rendering it with its
# images, and filters reading its text.
_CONVERTING_TEMPLATES: list[str] = ["{{ v }}", "{{ v | format }}", "{{ v | tag }}", "{{ v | with_images }}", "{{ v | upper }}", "{{ [v] | join }}"]


def _render_async(*, template_source: str, value: Any, budget: RenderBudget | None = None) -> str:
    """Render `template_source` with `value` as `v`, async as a method's template is: the `tag` filter is registered only there."""
    template = make_jinja2_env_without_loader(template_category=TemplateCategory.LLM_PROMPT, enable_async=True).from_string(template_source)
    context: dict[str, Any] = {
        "v": value,
        Jinja2ContextKey.TEXT_FORMAT: TextFormat.MARKDOWN,
        Jinja2ContextKey.TAG_STYLE: TagStyle.XML,
        RENDER_BUDGET_KEY: budget if budget is not None else RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS),
    }
    return asyncio.run(template.render_async(**context))


@pytest.mark.timeout(60)
class TestTemplateReadsAndSizes:
    @pytest.mark.parametrize("block", ["{% if ns.a %}{% endif %}", "{% if d.a %}{% endif %}", "{% if d['a'] %}{% endif %}"])
    def test_each_read_in_a_loop_body_is_charged(self, block: str) -> None:
        short_body = _spent(_loop_over_blocks(block=block, count=1), d={"a": 1})
        long_body = _spent(_loop_over_blocks(block=block, count=20), d={"a": 1})
        # Twenty reads a turn instead of one: the render costs more than ten times as much.
        assert long_body > 10 * short_body

    def test_each_node_of_a_loop_body_is_charged(self) -> None:
        short_body = _spent(_loop_over_blocks(block="{% if a and not b %}{% endif %}", count=1), a=1, b=0)
        long_body = _spent(_loop_over_blocks(block="{% if a and not b %}{% endif %}", count=20), a=1, b=0)
        assert long_body > 5 * short_body

    def test_a_short_template_of_many_reads_is_refused_under_the_default_budget(self) -> None:
        template_source = _loop_over_blocks(block="{% if ns.a %}{% endif %}", count=200, turns=3000)
        assert len(template_source) < 6000
        with pytest.raises(RenderBudgetExceededError) as exc_info:
            PipelexTemplateEnvironment().from_string(template_source).render()
        assert exc_info.value.kind == PipeTemplateBudgetExceededOperation.LOOP

    @pytest.mark.parametrize(
        ("short_template", "long_template"),
        [
            (
                "{% for i in range(100) %}{% for j in [] %}{% else %}{% if a %}{% endif %}{% endfor %}{% endfor %}",
                "{% for i in range(100) %}{% for j in [] %}{% else %}" + "{% if a %}{% endif %}" * 20 + "{% endfor %}{% endfor %}",
            ),
            (
                "{% for x in [1] recursive %}{% if a %}{% endif %}{% if loop.depth < 2 %}{{ loop(range(100)) }}{% endif %}{% endfor %}",
                "{% for x in [1] recursive %}"
                + "{% if a %}{% endif %}" * 20
                + "{% if loop.depth < 2 %}{{ loop(range(100)) }}{% endif %}{% endfor %}",
            ),
            (
                "{% macro m() %}{% if a %}{% endif %}{% endmacro %}{% for i in range(100) %}{{ m() }}{% endfor %}",
                "{% macro m() %}" + "{% if a %}{% endif %}" * 20 + "{% endmacro %}{% for i in range(100) %}{{ m() }}{% endfor %}",
            ),
        ],
        ids=["inner_loop_else", "recursive_loop", "macro_body"],
    )
    def test_a_body_run_on_its_own_is_charged_for_its_nodes(self, short_template: str, long_template: str) -> None:
        # The long body runs a hundred times with nineteen more `if` tests, each an `If` and a `Name` node.
        assert _spent(long_template, a=0) - _spent(short_template, a=0) >= 100 * 19 * 2 * NODE_UNITS

    def test_reads_render_as_before(self) -> None:
        template_source = "{% for row in rows %}{{ row.name }}={{ row['value'] }};{% endfor %}"
        rows = [{"name": "a", "value": 1}, {"name": "b", "value": 2}]
        assert PipelexTemplateEnvironment().from_string(template_source).render(rows=rows) == "a=1;b=2;"

    @pytest.mark.parametrize("template_source", _CONVERTING_TEMPLATES)
    def test_shared_parts_are_refused_before_they_are_converted(self, template_source: str, mocker: MockerFixture) -> None:
        # A few parts that all print one long text: the budget affords the time of their conversion, never their text.
        value = _shared_parts(levels=6, leaf_text="x" * 100_000)
        budget = RenderBudget(total=1024 * 1024)
        assert data_conversion_units(value, limit=10**12) < budget.total // 2
        conversions = [
            mocker.patch.object(StructuredContent, "rendered_plain", side_effect=AssertionError("converted")),
            mocker.patch.object(StructuredContent, "rendered_markdown", side_effect=AssertionError("converted")),
            mocker.patch.object(StructuredContent, "render_with_images", side_effect=AssertionError("converted")),
        ]
        with pytest.raises(RenderBudgetExceededError):
            _render_async(template_source=template_source, value=value, budget=budget)
        for conversion in conversions:
            conversion.assert_not_called()

    @pytest.mark.parametrize("template_source", _CONVERTING_TEMPLATES)
    def test_short_parts_shared_at_many_levels_are_refused_before_they_are_converted(self, template_source: str, mocker: MockerFixture) -> None:
        conversions = [
            mocker.patch.object(StructuredContent, method_name, side_effect=AssertionError("converted"))
            for method_name in ("rendered_plain", "rendered_markdown", "render_with_images")
        ]
        with pytest.raises(RenderBudgetExceededError):
            _render_async(template_source=template_source, value=_shared_parts(levels=12), budget=RenderBudget(total=64 * 1024))
        for conversion in conversions:
            conversion.assert_not_called()

    def test_the_estimate_is_of_the_order_of_the_text(self) -> None:
        value = _shared_parts(levels=6)
        text_length = len(str(value))
        assert text_length <= data_text_bound(value, limit=10**12) < 50 * text_length

    def test_a_composite_is_estimated_from_its_components_as_it_holds_them(self) -> None:
        """A component held in several places is totalled once, and two composites are never taken for one another."""
        shared: Any = TextContent(text="a short leaf")
        for _ in range(60):
            shared = CompositeContent.model_validate({"left": shared, "right": shared})
        assert data_text_bound(shared, limit=1_000_000) > 1_000_000

        texts = ["x"] + ["x" * 10_000] * 20
        composites = [CompositeContent.model_validate({"inner": _PlainText(text=text)}) for text in texts]
        value = ListContent[CompositeContent](items=composites)
        assert data_text_bound(value, limit=10**12) >= len(value.rendered_markdown())

    def test_a_value_is_never_estimated_shorter_than_it_prints(self) -> None:
        generator = random.Random(20)
        for _ in range(500):
            value = _random_linked_value(generator=generator)
            assert repr_size(value, limit=10**12) >= len(repr(value))
            assert repr_size(value, limit=10**12, is_ascii=True) >= len(ascii(value))
            assert text_size(value, limit=10**12) >= len(str(value))

    @pytest.mark.parametrize(
        "content", [b"", b"plain bytes", b"it's\n\x00\xff", bytes(range(256)) * 600], ids=["empty", "plain", "escaped", "every_byte"]
    )
    def test_bytes_held_in_a_value_are_estimated_as_they_print(self, content: bytes) -> None:
        for value in ([content], [bytearray(content)], [_PlainRecord(part=content)]):
            assert len(repr(value)) <= repr_size(value, limit=10**12) <= 1.1 * len(repr(value)) + 200
        # Only the first of the bytes are gone through when they already print past the limit.
        assert repr_size([bytes(1_000_000)], limit=1_000) < 400_000

    @pytest.mark.parametrize("count", [2, 3, 4, 5, 6])
    def test_namespaces_holding_one_another_are_estimated_as_they_print(self, count: int) -> None:
        namespaces = _linked_namespaces(count=count)
        text_length = len(repr(namespaces[0]))
        assert text_length <= repr_size(namespaces[0], limit=10**12) < 5 * text_length
        assert key_indentation_units(namespaces[0], limit=10**12) < 50 * text_length

    def test_an_estimate_stops_at_its_limit_and_is_charged_for_what_it_counts_again(self) -> None:
        namespaces = _linked_namespaces(count=6)
        assert repr_size(namespaces[0], limit=1_000) > 1_000
        # An estimate that adds nothing up stops too, at what going through the value again costs.
        assert json_indentation_units(namespaces[0], indent=0, limit=1_000) > 1_000
        budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
        with spending_from(budget=budget):
            repr_size([1, [2, 3]] * 100, limit=budget.total)
            repr_size([_linked_namespaces(count=1)[0]] * 100, limit=budget.total)
            assert budget.remaining == budget.total
            repr_size(namespaces[0], limit=budget.total)
        assert budget.total - budget.remaining > len(repr(namespaces[0]))

    def test_a_namespace_holding_itself_prints_as_before(self) -> None:
        template_source = "{% set ns = namespace(name='a') %}{% set ns.me = ns %}{{ ns }}{{ [ns] * 2 }}"
        budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
        namespace = Namespace(name="a")
        namespace["me"] = namespace
        printed = PipelexTemplateEnvironment().from_string(template_source).render(**{RENDER_BUDGET_KEY: budget})
        assert printed == f"{namespace}{[namespace] * 2}"

    @pytest.mark.parametrize("part", ["a text", "l'été\n\t", 3, [], [_Shade.LIGHT_GREY] * 20, [date(2026, 1, 31)] * 20, TextContent(text="a note")])
    def test_the_names_a_model_prints_are_estimated(self, part: Any) -> None:
        record = _record_with_long_names(part=part)
        values: list[Any] = [record, _record_with_long_names(part=[record, record]), CompositeContent.model_validate({"inner": record})]
        for value in [*values, ListContent[Any](items=values)]:
            for text in (str(value), value.rendered_markdown(), value.rendered_html(), value.rendered_json()):
                assert data_text_bound(value, limit=10**12) >= len(text)
            for held in ([value], [value] * 20, {"key": (value, value)}):
                text_length = len(repr(held))
                assert text_length <= repr_size(held, limit=10**12) < 10 * text_length
                assert repr_size(held, limit=10**12, is_ascii=True) >= len(ascii(held))

    @pytest.mark.parametrize("name", ["libellé_détaillé" * 20, "説明" * 100])
    def test_the_accented_names_of_a_model_are_estimated_as_they_are_escaped(self, name: str) -> None:
        fields: dict[str, Any] = {name: (int, 1)}
        record_class: Any = create_model(f"Record_{name}", __base__=StructuredContent, **fields)
        record: Any = record_class()
        assert data_text_bound(record, limit=10**12) >= len(record.rendered_json())
        assert repr_size([record], limit=10**12, is_ascii=True) >= len(ascii([record]))

    def test_the_escapes_of_a_held_text_are_estimated(self) -> None:
        held = [_PlainText(text="l'été\n" * 200)]
        assert repr_size(held, limit=10**12) >= len(repr(held))
        assert repr_size(held, limit=10**12, is_ascii=True) >= len(ascii(held))

    def test_an_alias_a_model_is_written_with_is_estimated(self) -> None:
        class _Aliased(StructuredContent):
            model_config = ConfigDict(serialize_by_alias=True)

            size: int = Field(default=1, serialization_alias=_LONG_NAME)

        value = ListContent[_Aliased](items=[_Aliased()] * 10)
        assert _LONG_NAME in value.rendered_json()
        assert data_text_bound(value, limit=10**12) >= len(value.rendered_json())

    def test_the_names_a_named_tuple_prints_are_estimated(self) -> None:
        rows = _Rows(first=1, second=2)
        assert repr_size([rows], limit=10**12) >= len(repr([rows]))
        value = [_Measure(measured_length_in_millimetres_as_printed=1, measured_height_in_millimetres_as_printed=2)] * 5
        assert repr_size(value, limit=10**12) >= len(repr(value))
        assert data_text_bound(_PlainRecord(part=value), limit=10**12) >= len(str(_PlainRecord(part=value)))

    def test_a_model_of_long_names_is_refused_before_it_is_converted(self, mocker: MockerFixture) -> None:
        record = _record_with_long_names(part="a text")
        # The time its conversions take fits, and its text does not.
        mocker.patch.object(StructuredContent, "__repr__", side_effect=AssertionError("converted"))
        with pytest.raises(RenderBudgetExceededError):
            _render_async(template_source="{{ [v] * 100 }}", value=record, budget=RenderBudget(total=240_000))

    def test_the_conversion_is_estimated_at_every_object_it_converts(self) -> None:
        levels = 6
        # Every reference to a part converts it: the pairs and the leaves of a full binary tree.
        objects_converted = 2 ** (levels + 1) - 1
        units = data_conversion_units(_shared_parts(levels=levels), limit=10**12)
        assert DATA_OBJECT_UNITS * objects_converted <= units <= (DATA_OBJECT_UNITS + 4 * DATA_FIELD_UNITS) * objects_converted

    @pytest.mark.parametrize("template_source", [*_CONVERTING_TEMPLATES, "{{ [v] }}", "{% if v is lower %}x{% endif %}"])
    def test_a_value_slower_to_convert_than_the_budget_allows_is_refused_before_it_is_converted(
        self, template_source: str, mocker: MockerFixture
    ) -> None:
        # Its text is a few megabytes, well within the default budget, but converting it takes over a second.
        value = _shared_parts(levels=16)
        conversions = [
            mocker.patch.object(StructuredContent, "rendered_plain", side_effect=AssertionError("converted")),
            mocker.patch.object(StructuredContent, "rendered_markdown", side_effect=AssertionError("converted")),
            mocker.patch.object(StructuredContent, "render_with_images", side_effect=AssertionError("converted")),
            mocker.patch.object(StructuredContent, "__repr__", side_effect=AssertionError("converted")),
        ]
        with pytest.raises(RenderBudgetExceededError):
            _render_async(template_source=template_source, value=value)
        for conversion in conversions:
            conversion.assert_not_called()

    @pytest.mark.parametrize(
        "printed",
        [*_CONVERTING_TEMPLATES, "{{ [v] }}", "{% if v is lower %}x{% endif %}"],
    )
    def test_every_conversion_of_a_value_is_charged(self, printed: str) -> None:
        # One conversion fits the budget, but a hundred of them take far longer than a render may.
        with pytest.raises(RenderBudgetExceededError):
            _render_async(template_source="{% for i in range(100) %}" + printed + "{% endfor %}", value=_shared_parts(levels=10))

    @pytest.mark.parametrize("template_source", ["{{ ([v] * 100) | join }}", "{{ ('{0}' * 100).format(v) }}", "{{ ('%(a)s' * 100) % {'a': v} }}"])
    def test_a_value_converted_at_every_occurrence_is_charged_at_every_occurrence(self, template_source: str) -> None:
        with pytest.raises(RenderBudgetExceededError):
            _render_async(template_source=template_source, value=_shared_parts(levels=10))

    def test_printing_a_value_is_charged_its_conversion_and_its_text(self) -> None:
        value = _shared_parts(levels=4)
        assert _spent("{{ v }}", v=value) >= data_conversion_units(value, limit=10**12) + len(str(value))

    def test_a_long_text_is_charged_its_characters_once(self) -> None:
        text = "x" * 1_000_000
        assert _spent("{{ v }}", v=TextContent(text=text)) < 1.1 * len(text)

    def test_a_list_holding_a_text_kept_in_storage_prints_without_loading_it(self) -> None:
        stored = TextContent(url="pipelex-storage://bucket/notes.txt", size=10, mime_type="text/plain", preview="hello")
        printed = (
            PipelexTemplateEnvironment()
            .from_string("{{ items }}")
            .render(items=[stored], **{RENDER_BUDGET_KEY: RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)})
        )
        assert printed == str([stored])

    def test_a_text_test_converts_a_value_once(self, mocker: MockerFixture) -> None:
        conversion = mocker.spy(_PlainText, "rendered_plain")
        _render_async(template_source="{% if v is lower %}lower{% endif %}", value=_PlainText(text="quiet"))
        assert conversion.call_count == 1

    def test_a_value_the_format_filter_passes_through_is_not_charged_a_conversion(self) -> None:
        budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
        value = _PlainRecord(part=_shared_parts(levels=10))
        _render_async(template_source="{{ (v | format).part is defined }}", value=value, budget=budget)
        assert budget.total - budget.remaining < data_conversion_units(value, limit=10**12)

    def test_format_passes_a_list_through_without_sizing_its_text(self) -> None:
        template = make_jinja2_env_without_loader(template_category=TemplateCategory.LLM_PROMPT, enable_async=True).from_string(
            "{{ items | format | length }}"
        )
        context: dict[str, Any] = {
            "items": ["x" * 10_000] * 20,
            Jinja2ContextKey.TEXT_FORMAT: TextFormat.PLAIN,
            RENDER_BUDGET_KEY: RenderBudget(total=100_000),
        }
        assert asyncio.run(template.render_async(**context)) == "20"

    def test_a_small_value_renders_as_before(self) -> None:
        value = _shared_parts(levels=2)
        template = make_jinja2_env_without_loader(template_category=TemplateCategory.LLM_PROMPT, enable_async=False).from_string("{{ v }}")
        assert template.render(v=value) == str(value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("template_source", "operation", "limit"),
        [
            ("{{ 'x' * (10 ** 9) }}", PipeTemplateBudgetExceededOperation.REPEAT, DEFAULT_RENDER_BUDGET_UNITS),
            ("{{ 'x'.ljust(10 ** 9) }}", PipeTemplateBudgetExceededOperation.PAD, DEFAULT_RENDER_BUDGET_UNITS),
            ("{{ 2 ** 100 }}", PipeTemplateBudgetExceededOperation.REPEAT, 64),
            (
                "{% macro f(n) %}{{ f(n + 1) }}{% endmacro %}{{ f(0) }}",
                PipeTemplateBudgetExceededOperation.RECURSION,
                sys.getrecursionlimit(),
            ),
        ],
    )
    async def test_a_refusal_gives_its_operation_and_limit(
        self, template_source: str, operation: PipeTemplateBudgetExceededOperation, limit: int
    ) -> None:
        with pytest.raises(Jinja2TemplateBudgetError) as exc_info:
            await jinja2_rendering.render_jinja2_async(
                template_source=template_source,
                template_category=TemplateCategory.LLM_PROMPT,
                templating_context={},
                templating_style=_STYLE,
                template_owner=TemplateOwner.METHOD,
            )
        assert exc_info.value.given_params == {"operation": operation, "limit": limit}

    def test_a_template_past_the_limit_is_refused_when_parsed(self, mocker: MockerFixture) -> None:
        mocker.patch.object(jinja2_parsing, "MAX_TEMPLATE_NODES", 50)
        env = make_jinja2_env_without_loader(template_category=TemplateCategory.LLM_PROMPT)
        with pytest.raises(TemplateSizeError, match="50"):
            parse_jinja2_template(jinja2_env=env, template_source=_LONG_TEMPLATE)
        parse_jinja2_template(jinja2_env=env, template_source="{{ a }}" * 10)

    def test_the_names_an_import_lists_count_toward_the_limit(self, mocker: MockerFixture) -> None:
        mocker.patch.object(jinja2_parsing, "MAX_TEMPLATE_NODES", 50)
        env = make_jinja2_env_without_loader(template_category=TemplateCategory.LLM_PROMPT)
        parse_jinja2_template(jinja2_env=env, template_source="{% from 'macros' import heading, footer as foot %}")
        names = ", ".join(f"name_{index}" for index in range(50))
        with pytest.raises(TemplateSizeError, match="50"):
            parse_jinja2_template(jinja2_env=env, template_source="{% from 'macros' import " + names + " %}")

    def test_the_parse_check_names_the_limit_and_not_the_source(self, mocker: MockerFixture) -> None:
        mocker.patch.object(jinja2_parsing, "MAX_TEMPLATE_NODES", 50)
        with pytest.raises(Jinja2TemplateSyntaxError) as exc_info:
            check_jinja2_parsing(template_source=_LONG_TEMPLATE)
        assert "PIPELEX_MAX_TEMPLATE_NODES" in str(exc_info.value)
        assert _LONG_TEMPLATE not in str(exc_info.value)

    def test_a_render_refuses_it_as_an_invalid_template(self, mocker: MockerFixture) -> None:
        mocker.patch.object(jinja2_parsing, "MAX_TEMPLATE_NODES", 50)
        with pytest.raises(Jinja2TemplateInvalidError):
            jinja2_rendering.render_jinja2_sync(
                template_source=_LONG_TEMPLATE,
                template_category=TemplateCategory.BASIC,
                templating_context={"a": 1},
                template_owner=TemplateOwner.METHOD,
            )

    def test_the_cache_stays_within_its_byte_budget(self) -> None:
        cache = ReadPathsCache(budget_bytes=20_000, entry_bytes=10_000)
        for index in range(50):
            template_source = "".join(f"{{{{ doc{index}.field{number} }}}}" for number in range(20))
            paths = frozenset(detect_jinja2_read_paths(template_category=TemplateCategory.LLM_PROMPT, template_source=template_source))
            key = ReadPathsCache.make_key(template_category=TemplateCategory.LLM_PROMPT, template_source=template_source)
            cache.put(key=key, paths=paths)
            assert cache.held_bytes <= cache.budget_bytes
            assert cache.get(key=key) == paths
        assert 0 < len(cache) < 50

    def test_a_path_set_past_the_entry_limit_is_not_kept(self) -> None:
        cache = ReadPathsCache(budget_bytes=1_000_000, entry_bytes=100)
        key = ReadPathsCache.make_key(template_category=TemplateCategory.LLM_PROMPT, template_source="{{ a.b }}{{ c.d }}")
        cache.put(key=key, paths=frozenset({"a.b", "c.d"}))
        assert cache.get(key=key) is None
        assert cache.held_bytes == 0

    def test_the_least_recently_read_entry_goes_first(self) -> None:
        paths = frozenset({"doc.text"})
        cache = ReadPathsCache(budget_bytes=10_000, entry_bytes=10_000)
        keys = [ReadPathsCache.make_key(template_category=TemplateCategory.LLM_PROMPT, template_source=f"{{{{ doc{index} }}}}") for index in range(3)]
        cache.put(key=keys[0], paths=paths)
        cache.put(key=keys[1], paths=paths)
        # Room for the two entries held, and no third.
        cache.budget_bytes = cache.held_bytes
        assert cache.get(key=keys[0]) == paths
        cache.put(key=keys[2], paths=paths)
        assert cache.get(key=keys[1]) is None
        assert cache.get(key=keys[0]) == paths

    @pytest.mark.parametrize(("template_source", "is_off_the_loop"), [("{{ a }}", False), ("{{ a }}" + "x" * 2000, True)])
    def test_a_long_template_compiles_off_the_event_loop(self, template_source: str, is_off_the_loop: bool, mocker: MockerFixture) -> None:
        compiling_threads: list[threading.Thread] = []
        # A template compiled before is reused without compiling: start from none kept, so that this one compiles.
        jinja2_rendering._COMPILED_TEMPLATES.clear()  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        compile_template = jinja2_rendering._compile_jinja2_template  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        def recording_compile(*args: Any, **kwargs: Any) -> Any:
            compiling_threads.append(threading.current_thread())
            return compile_template(*args, **kwargs)

        mocker.patch.object(jinja2_rendering, "_compile_jinja2_template", side_effect=recording_compile)

        async def render() -> tuple[str, threading.Thread]:
            text = await jinja2_rendering.render_jinja2_async(
                template_source=template_source, template_category=TemplateCategory.BASIC, templating_context={"a": "ok"}
            )
            return text, threading.current_thread()

        text, loop_thread = asyncio.run(render())
        assert text.startswith("ok")
        assert (compiling_threads[0] is not loop_thread) is is_off_the_loop

    def test_a_long_template_compiles_inline_on_a_loop_without_threads(self, mocker: MockerFixture) -> None:
        template_source = "{{ a }}" + "x" * 2000
        compiling_threads: list[threading.Thread] = []
        # A template compiled before is reused without compiling: start from none kept, so that this one compiles.
        jinja2_rendering._COMPILED_TEMPLATES.clear()  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        compile_template = jinja2_rendering._compile_jinja2_template  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        def recording_compile(*args: Any, **kwargs: Any) -> Any:
            compiling_threads.append(threading.current_thread())
            return compile_template(*args, **kwargs)

        mocker.patch.object(jinja2_rendering, "_compile_jinja2_template", side_effect=recording_compile)

        async def render() -> str:
            return await jinja2_rendering.render_jinja2_async(
                template_source=template_source, template_category=TemplateCategory.BASIC, templating_context={"a": "ok"}
            )

        loop = _LoopWithoutThreadsLikeAWorkflow()
        try:
            text = loop.run_until_complete(asyncio.wait_for(render(), timeout=10.0))
        finally:
            loop.close()
        assert text.startswith("ok")
        assert compiling_threads == [threading.current_thread()]
