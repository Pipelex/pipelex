import pytest
from pytest_mock import MockerFixture
from rich.markdown import Markdown
from rich.text import Text

from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.markdown import pretty_markdown as pretty_markdown_module
from pipelex.tools.markdown.markdown_parser import MarkdownAllowance, sharing_markdown_allowance
from pipelex.tools.markdown.pretty_markdown import pretty_markdown
from pipelex.tools.misc.pretty import PrettyPrinter
from tests.helpers.markdown_documents import long_report, wide_tables


class TestPrettyMarkdown:
    def test_a_report_shows_as_rich_shows_it(self) -> None:
        report = long_report(length=20_000) + "\n~~gone~~ **a **b <i>raw</i> https://example.com\n\n<div>block</div>\n"
        assert PrettyPrinter.pretty_text(pretty_markdown(markdown_text=report), width=100) == PrettyPrinter.pretty_text(Markdown(report), width=100)

    @pytest.mark.parametrize("content_class", [TextContent, MarkdownContent])
    def test_a_text_past_the_limit_is_shown_as_written_and_never_parsed(self, mocker: MockerFixture, content_class: type[TextContent]) -> None:
        parser_spy = mocker.spy(pretty_markdown_module, "_pretty_parser")
        tables = wide_tables(count=8)
        content = content_class(text=tables)
        pretty = content.rendered_pretty()
        assert isinstance(pretty, Text)
        assert pretty.plain == tables
        assert parser_spy.call_count == 0

    def test_texts_sharing_an_allowance_are_bounded_together(self) -> None:
        notes = long_report(length=6_000)
        with sharing_markdown_allowance(allowance=MarkdownAllowance(max_characters=10_000, setting="a test")):
            assert isinstance(pretty_markdown(markdown_text=notes), Markdown)
            assert isinstance(pretty_markdown(markdown_text=notes), Text)
