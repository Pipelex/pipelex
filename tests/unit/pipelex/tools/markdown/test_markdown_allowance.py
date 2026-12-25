import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config, markdown_conversion_limits_from_config
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.errors.problem import ProblemView
from pipelex.runtime_hub import RuntimeHub
from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.tools.jinja2.jinja2_render_budget import DEFAULT_RENDER_BUDGET_UNITS, RenderBudget, RenderBudgetExceededError, spending_from
from pipelex.tools.markdown.exceptions import MarkdownTooLargeError
from pipelex.tools.markdown.markdown_conversion_config import MARKDOWN_CONVERSION_FALLBACK, MarkdownConversionLimitsSlot
from pipelex.tools.markdown.markdown_parser import MarkdownAllowance, get_markdown_parser, render_markdown_as_html, sharing_markdown_allowance
from pipelex.tools.misc.toml_utils import load_toml_from_path
from tests.helpers.markdown_documents import fenced_manifests, long_report, reused_reference, wide_tables


class TestMarkdownAllowance:
    @pytest.mark.parametrize(
        "markdown_text",
        [
            pytest.param(reused_reference(uses=6_600, address_length=46_500), id="93 KB of text"),
            pytest.param(reused_reference(uses=2_000, address_length=20_000), id="34 KB of text"),
        ],
    )
    @pytest.mark.builds_problems_without_required_params(
        reason="the Markdown conversion knows neither the input it converts nor the size it would reach"
    )
    def test_html_past_the_allowance_is_refused_before_it_is_written(self, mocker: MockerFixture, markdown_text: str) -> None:
        render_spy = mocker.spy(get_markdown_parser().renderer, "render")
        with pytest.raises(MarkdownTooLargeError) as caught:
            render_markdown_as_html(markdown_text)
        assert render_spy.call_count == 0
        caller = caught.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == "input.too_large"
        assert caller.params is not None
        assert caller.params.as_wire() == {"limit": markdown_conversion_limits_from_config().max_characters}
        assert "[runtime.markdown_conversion] max_characters" in caught.value.message

    def test_tables_past_the_allowance_are_refused_before_they_are_parsed(self, mocker: MockerFixture) -> None:
        parse_spy = mocker.spy(get_markdown_parser(), "parse")
        with pytest.raises(MarkdownTooLargeError):
            render_markdown_as_html(wide_tables(count=8))
        assert parse_spy.call_count == 0

    def test_a_long_report_converts_to_the_html_the_parser_makes(self) -> None:
        report = long_report(length=300_000)
        assert render_markdown_as_html(report) == get_markdown_parser().render(report)

    def test_a_long_code_block_converts_whatever_its_lines_look_like(self) -> None:
        report = fenced_manifests(count=400)
        assert render_markdown_as_html(report) == get_markdown_parser().render(report)

    def test_a_markdown_value_is_converted_under_the_same_limit(self) -> None:
        with pytest.raises(MarkdownTooLargeError):
            MarkdownContent(text=wide_tables(count=8)).rendered_html()

    def test_conversions_sharing_an_allowance_are_bounded_together(self) -> None:
        notes = long_report(length=6_000)
        with sharing_markdown_allowance(allowance=MarkdownAllowance(max_characters=10_000, setting="a test")):
            render_markdown_as_html(notes)
            with pytest.raises(MarkdownTooLargeError, match=r"10,000 characters of Markdown \(a test\)"):
                render_markdown_as_html(notes)
        render_markdown_as_html(notes)

    def test_what_the_conversions_make_counts_too(self) -> None:
        links = reused_reference(uses=100, address_length=1_000)
        with sharing_markdown_allowance(allowance=MarkdownAllowance(max_characters=10_000, setting="a test")):
            render_markdown_as_html(links)
            with pytest.raises(MarkdownTooLargeError):
                render_markdown_as_html(links)

    def test_a_template_render_keeps_its_own_budget(self) -> None:
        budget = RenderBudget(total=DEFAULT_RENDER_BUDGET_UNITS)
        with sharing_markdown_allowance(allowance=MarkdownAllowance(max_characters=1, setting="a test")), spending_from(budget=budget):
            assert render_markdown_as_html("# Title") == "<h1>Title</h1>\n"
            with pytest.raises(RenderBudgetExceededError):
                render_markdown_as_html(wide_tables(count=8))
        assert budget.remaining < budget.total

    def test_the_fallback_is_the_value_the_shipped_config_sets(self) -> None:
        shipped_config = load_toml_from_path(ConfigLoader().pipelex_root_dir / "pipelex.toml")
        assert shipped_config["runtime"]["markdown_conversion"] == MARKDOWN_CONVERSION_FALLBACK.model_dump()

    def test_without_a_config_the_limit_still_holds(self, mocker: MockerFixture) -> None:
        mocker.patch.object(RuntimeHub, "_instance", None)
        assert markdown_conversion_limits_from_config() == MARKDOWN_CONVERSION_FALLBACK
        assert MarkdownConversionLimitsSlot().resolve() == MARKDOWN_CONVERSION_FALLBACK

    def test_a_loaded_config_sets_the_limit(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().runtime.markdown_conversion, "max_characters", 20)
        with pytest.raises(MarkdownTooLargeError, match="20 characters"):
            render_markdown_as_html("A sentence longer than twenty characters.")
