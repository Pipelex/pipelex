import pytest
from markdown_it import MarkdownIt
from pytest_mock import MockerFixture
from rich.markdown import Markdown
from rich.text import Text

from pipelex.config import get_config
from pipelex.core.stuffs import stuff_content as stuff_content_module
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.markdown.exceptions import MarkdownTooLargeError
from pipelex.tools.markdown.markdown_parser import MarkdownAllowance, sharing_markdown_allowance
from pipelex.tools.markdown.pretty_markdown import pretty_markdown
from pipelex.tools.misc.pretty import PrettyPrinter, PrettyPrintMode
from tests.helpers.markdown_documents import long_report, reused_reference, wide_tables


def _rich_markdown(*, markdown_text: str) -> Markdown:
    return Markdown(markdown_text)


class TestPrettyMarkdown:
    def test_a_report_shows_as_rich_shows_it(self) -> None:
        report = long_report(length=20_000) + "\n~~gone~~ **a **b <i>raw</i> https://example.com\n\n<div>block</div>\n"
        assert PrettyPrinter.pretty_text(pretty_markdown(markdown_text=report), width=100) == PrettyPrinter.pretty_text(Markdown(report), width=100)

    @pytest.mark.parametrize("content_class", [TextContent, MarkdownContent])
    def test_a_text_past_the_limit_is_shown_as_written_and_never_parsed(self, mocker: MockerFixture, content_class: type[TextContent]) -> None:
        parse_spy = mocker.spy(MarkdownIt, "parse")
        tables = wide_tables(count=8)
        content = content_class(text=tables)
        pretty = content.rendered_pretty()
        assert isinstance(pretty, Text)
        assert pretty.plain == tables
        assert parse_spy.call_count == 0

    def test_a_text_is_counted_as_the_pretty_view_parses_it(self, mocker: MockerFixture) -> None:
        """Rich reads raw HTML, so a fence in a comment opens no code block over the table after it."""
        parse_spy = mocker.spy(MarkdownIt, "parse")
        with sharing_markdown_allowance(allowance=MarkdownAllowance(max_characters=100_000, setting="a test")):
            assert isinstance(pretty_markdown(markdown_text="<!--\n```\n-->\n" + wide_tables(count=1)), Text)
        assert parse_spy.call_count == 0

    def test_a_text_that_prints_past_the_limit_is_shown_as_written(self) -> None:
        """An image with no caption prints the end of its address, at every use of the address."""
        images = reused_reference(uses=2_000, address_length=20_000).replace("[a][r]", "![][r]")
        pretty = pretty_markdown(markdown_text=images)
        assert isinstance(pretty, Text)
        assert pretty.plain == images

    def test_texts_sharing_an_allowance_are_bounded_together(self) -> None:
        notes = long_report(length=6_000)
        with sharing_markdown_allowance(allowance=MarkdownAllowance(max_characters=10_000, setting="a test")):
            assert isinstance(pretty_markdown(markdown_text=notes), Markdown)
            assert isinstance(pretty_markdown(markdown_text=notes), Text)

    def test_the_texts_of_a_printed_output_share_one_allowance(self, mocker: MockerFixture) -> None:
        mocker.patch.object(PrettyPrinter, "mode", PrettyPrintMode.RICH)
        print_spy = mocker.patch.object(stuff_content_module, "pretty_print")
        mocker.patch.object(get_config().runtime.markdown_conversion, "max_characters", 10_000)
        notes = MarkdownContent(text=long_report(length=6_000))
        parse_spy = mocker.spy(MarkdownAllowance, "parse")
        ListContent[MarkdownContent](items=[notes, notes]).pretty_print_content()
        assert print_spy.call_count == 1
        assert parse_spy.call_count == 2
        assert isinstance(parse_spy.spy_exception, MarkdownTooLargeError)

    @pytest.mark.parametrize("url", ["https://a.example/one.png", "https://a.example/" + "path/" * 600, "https://a.example/a) **b** c"])
    def test_the_address_of_an_image_is_formatted_within_the_allowance(self, mocker: MockerFixture, url: str) -> None:
        image = ImageContent(url=url)
        contents = [
            image,
            TextAndImagesContent(text=None, images=[image]),
            PageContent(text_and_images=TextAndImagesContent(text=None, images=None), page_view=image),
        ]
        pretty_texts = [PrettyPrinter.pretty_text(content.rendered_pretty(), width=100) for content in contents]
        for module in ("image_content", "text_and_images_content", "page_content"):
            mocker.patch(f"pipelex.core.stuffs.{module}.pretty_markdown", side_effect=_rich_markdown)
        assert pretty_texts == [PrettyPrinter.pretty_text(content.rendered_pretty(), width=100) for content in contents]

        mocker.stopall()
        parse_spy = mocker.spy(MarkdownAllowance, "parse")
        for content in contents:
            content.rendered_pretty()
        assert parse_spy.call_count == len(contents)
