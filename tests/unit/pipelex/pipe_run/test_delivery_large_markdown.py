import html

import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.output_html import UNFORMATTED_OUTPUT_NOTICE, render_output_html
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.pipe_run.delivery_executor import DeliveryExecutor
from pipelex.tools.markdown.markdown_parser import get_markdown_parser
from tests.helpers.markdown_documents import long_report, reused_reference, wide_tables

_RESULT_FILES = {"main_stuff.json", "main_stuff.md", "main_stuff.html", "main_stuff_viewer.html"}


async def _delivered_files(*, mocker: MockerFixture, content: StuffContent) -> dict[str, str]:
    main_stuff = Stuff(
        stuff_code="main-code",
        stuff_name="main_stuff",
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.MARKDOWN),
        content=content,
    )
    pipe_output = mocker.MagicMock()
    pipe_output.tokens_usages = None
    pipe_output.usage_assembly_error = None
    pipe_output.working_memory_raw = None
    pipe_output.working_memory.smart_dump.return_value = {}
    pipe_output.working_memory.resolve_main_stuff.return_value = main_stuff
    pipe_output.graph_spec = None
    files = await DeliveryExecutor().generate_result_files(pipe_output, read_scope=None)
    return {filename: files[filename].data.decode("utf-8") for filename in _RESULT_FILES & files.keys()}


@pytest.mark.asyncio(loop_scope="class")
class TestDeliveryLargeMarkdown:
    @pytest.mark.parametrize(
        "markdown_text",
        [
            pytest.param(reused_reference(uses=6_600, address_length=46_500), id="links"),
            pytest.param(wide_tables(count=8), id="tables"),
        ],
    )
    async def test_an_output_too_large_to_format_is_delivered_whole_as_plain_text(self, mocker: MockerFixture, markdown_text: str) -> None:
        files = await _delivered_files(mocker=mocker, content=MarkdownContent(text=markdown_text))

        assert files.keys() == _RESULT_FILES
        assert files["main_stuff.md"] == markdown_text
        assert files["main_stuff.html"] == f"<p>{UNFORMATTED_OUTPUT_NOTICE}</p>\n<pre>{html.escape(markdown_text)}</pre>"
        assert UNFORMATTED_OUTPUT_NOTICE in files["main_stuff_viewer.html"]
        # The page holds the source a few times over, as its JSON and as its HTML, beside its own fixed markup.
        assert len(files["main_stuff_viewer.html"]) < 200_000 + 5 * len(markdown_text)

    async def test_the_markdown_values_of_a_list_are_bounded_together(self) -> None:
        item = MarkdownContent(text=long_report(length=100_000))
        two = await render_output_html(content=ListContent[MarkdownContent](items=[item] * 2))
        assert two.count("<h2>Results of period 1</h2>") == 2
        many = await render_output_html(content=ListContent[MarkdownContent](items=[item] * 6))
        assert many.startswith(f"<p>{UNFORMATTED_OUTPUT_NOTICE}</p>")
        assert many.count("Results of period 1\n") == 6

    async def test_a_stored_text_of_a_composite_too_large_to_format_is_delivered_whole(self, mocker: MockerFixture) -> None:
        text = "The report opens here.\n\n" + wide_tables(count=8) + "The report ends here.\n"
        stored_report = MarkdownContent(url="pipelex-storage://runs/value.md", size=len(text), mime_type="text/markdown", preview=text[:20])
        stored_report.accept_loaded_text(text=text)
        files = await _delivered_files(mocker=mocker, content=CompositeContent.model_validate({"report": stored_report}))

        assert files.keys() == _RESULT_FILES
        assert files["main_stuff.html"].startswith(f"<p>{UNFORMATTED_OUTPUT_NOTICE}</p>")
        for filename in ("main_stuff.md", "main_stuff.html", "main_stuff_viewer.html"):
            assert "The report ends here." in files[filename]
        assert "pipelex-storage://runs/value.md" in files["main_stuff.json"]
        assert "The report ends here." not in files["main_stuff.json"]

    async def test_a_long_report_is_delivered_formatted(self, mocker: MockerFixture) -> None:
        report = long_report(length=300_000)
        files = await _delivered_files(mocker=mocker, content=MarkdownContent(text=report))
        assert files.keys() == _RESULT_FILES
        assert files["main_stuff.html"].startswith("<h2>Results of period 1</h2>")
        assert files["main_stuff.html"] == get_markdown_parser().render(report)
        assert UNFORMATTED_OUTPUT_NOTICE not in files["main_stuff_viewer.html"]

    async def test_the_plain_text_of_an_output_is_escaped(self) -> None:
        output_html = await render_output_html(content=MarkdownContent(text="<b>bold</b>\n\n" + wide_tables(count=8)))
        assert "<b>" not in output_html
        assert "&lt;b&gt;bold&lt;/b&gt;" in output_html
