"""The number of a text's table cells, taken before it is parsed, against the cells markdown-it parses it into.

A code block's lines often look like a table's, and whether a line opens or closes a code block depends on the list, the
quote or the HTML it is in. Each case and each generated document is counted for both parsers whose texts are bounded:
Pipelex's, which reads no raw HTML, and Rich's, which does.
"""

import random

import pytest
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from pytest_mock import MockerFixture

from pipelex.tools.markdown import markdown_parser as markdown_parser_module
from pipelex.tools.markdown.markdown_parser import get_markdown_parser, table_cells_bound
from pipelex.tools.markdown.pretty_markdown import (
    _pretty_parser,  # pyright: ignore[reportPrivateUsage]
)
from tests.helpers.markdown_documents import fenced_manifests, wide_tables

_TABLE = "| a | b |\n|---|---|\n| 1 | 2 |\n"
_TABLE_CELLS = 4

_PARSERS = [pytest.param(get_markdown_parser(), id="pipelex"), pytest.param(_pretty_parser(), id="rich")]

# The lines the generated documents are made of: fences of both characters, of several lengths, indented and in
# containers, with an info string or none, and the lines that change what a fence does, with tables everywhere.
_INDENTS = ["", "", "", "", " ", "  ", "  ", "   ", "   ", "    ", "     ", "\t", " \t", "       "]
_MARKERS = ["", "", "", "", "", "", "- ", "1. ", "2. ", "> ", ">", "- - ", "> - ", "- > ", "-\t", "10. ", "-     "]
_CONTENTS = [
    "```",
    "```",
    "```",
    "~~~",
    "~~~",
    "````",
    "~~~~~",
    "``` ",
    "```\t",
    "```yaml",
    "~~~ a`b",
    "```a`b",
    "``` a|b",
    "``` x ```",
    "``",
    "| a | b |",
    "|---|---|",
    "| a | b |\n|---|---|",
    "| a | b |\n|---|---|\n| 1 |",
    "|a\n---",
    "| 1 |",
    "---",
    "text",
    "text | more",
    "# Title",
    "",
    "",
    "",
    "",
    "<!-- note",
    "<!-- note -->",
    "-->",
    "<!X",
    "<?x",
    "?>",
    "<pre>",
    "</pre>",
    "<div>",
    "</div>",
    "<br/>",
    "<https://example.com>",
    "[r]: /u",
    "[r]: /u 'title",
    "[r",
    "]: /u",
    "\x0c",
    "\xa0",
]


def _generated_document(*, generator: random.Random) -> str:
    lines = [
        generator.choice(_INDENTS) + generator.choice(_MARKERS) + generator.choice(_CONTENTS).replace("\n", "\n" + generator.choice(_INDENTS))
        for _ in range(generator.randint(2, 14))
    ]
    return generator.choice(["\n", "\n", "\n", "\r\n", "\r"]).join(lines)


def _parsed_cells(*, document: str, parser: MarkdownIt) -> int:
    return sum(1 for token in parser.parse(document) if token.type in {"th_open", "td_open"})


@pytest.mark.parametrize("parser", _PARSERS)
class TestTableCellsBound:
    @pytest.mark.parametrize(
        "document",
        [
            pytest.param(f"```\n{_TABLE}```\n", id="fence"),
            pytest.param(f"~~~ a`b\n{_TABLE}~~~\n", id="tildes_with_a_backtick_in_the_info"),
            pytest.param(f"````md\n```\n{_TABLE}```\n{_TABLE}````\n", id="shorter_fences_inside"),
            pytest.param(f"```\n~~~\n{_TABLE}```\n", id="other_fence_inside"),
            pytest.param(f"```\n{_TABLE}    ```\n{_TABLE}```\n", id="closing_fence_too_indented"),
            pytest.param(f"```\n{_TABLE}\n{_TABLE}", id="never_closed"),
            pytest.param(f"  ```\n{_TABLE}  ```\n", id="indented_fence_over_text_that_is_not"),
            pytest.param("- step\n\n  ```\n  | a | b |\n  |---|---|\n\n  | 1 |\n  ```\n", id="fence_in_a_list_item"),
            pytest.param("- ```\n  | a | b |\n  |---|---|\n  ```\n", id="fence_on_the_line_of_a_list_marker"),
            pytest.param("> ```\n> | a | b |\n> |---|---|\n> ```\n", id="fence_in_a_quote"),
        ],
    )
    def test_the_lines_of_a_code_block_count_no_cells(self, document: str, parser: MarkdownIt) -> None:
        assert _parsed_cells(document=document, parser=parser) == 0
        assert table_cells_bound(markdown_text=document, parser=parser) == 0

    @pytest.mark.parametrize(
        "document",
        [
            pytest.param(f"```\n{_TABLE}```\n{_TABLE}", id="table_after_a_fence"),
            pytest.param(f"{_TABLE}```\n{_TABLE}```\n", id="table_before_a_fence"),
            pytest.param(f"```a`b\n{_TABLE}", id="backtick_in_the_info"),
            pytest.param("``` a|b\n|---|---|\n| 1 | 2 |\n", id="fence_that_is_a_table_header"),
            pytest.param(f"    ```\n{_TABLE}", id="indented_code"),
            pytest.param(f"- step\n\n  ```\n  code\n\n{_TABLE}```\n", id="list_item_left_before_the_fence_closes"),
            pytest.param(f"> ```\n> code\n{_TABLE}", id="quote_left_before_the_fence_closes"),
        ],
    )
    def test_a_table_beside_a_fence_is_counted(self, document: str, parser: MarkdownIt) -> None:
        assert _parsed_cells(document=document, parser=parser) == _TABLE_CELLS
        assert table_cells_bound(markdown_text=document, parser=parser) == _TABLE_CELLS

    @pytest.mark.parametrize(
        "document",
        [
            pytest.param(f"<!--\n```\n-->\n{_TABLE}", id="fence_in_a_comment"),
            pytest.param(f"<pre>\n\n```\n</pre>\n{_TABLE}", id="fence_in_preformatted_html"),
            pytest.param(f"<div>\n```\n</div>\n\n{_TABLE}", id="fence_in_an_html_block"),
        ],
    )
    def test_a_fence_in_html_opens_nothing_where_html_is_read(self, document: str, parser: MarkdownIt) -> None:
        expected_cells = _TABLE_CELLS if parser.options.html else 0
        assert _parsed_cells(document=document, parser=parser) == expected_cells
        assert table_cells_bound(markdown_text=document, parser=parser) == expected_cells

    @pytest.mark.parametrize("max_cells", [pytest.param(None, id="counted"), pytest.param(3, id="past_what_is_afforded")])
    def test_the_bound_is_never_below_the_cells_of_mixed_blocks(self, max_cells: int | None, parser: MarkdownIt) -> None:
        generator = random.Random(20261225)
        documents = [_generated_document(generator=generator) for _ in range(2_000)]
        assert [
            document
            for document in documents
            if table_cells_bound(markdown_text=document, max_cells=max_cells, parser=parser) < _parsed_cells(document=document, parser=parser)
        ] == []

    def test_the_count_stops_at_what_is_afforded(self, mocker: MockerFixture, parser: MarkdownIt) -> None:
        """A table past the limit is refused without a visit to its every cell."""
        push_spy = mocker.spy(StateBlock, "push")
        token_spy = mocker.spy(markdown_parser_module, "Token")
        assert table_cells_bound(markdown_text=wide_tables(count=1), max_cells=1_000, parser=parser) > 1_000
        assert push_spy.call_count + token_spy.call_count < 5_000

    def test_a_long_code_block_of_documents_counts_no_cells(self, parser: MarkdownIt) -> None:
        assert table_cells_bound(markdown_text=fenced_manifests(count=400), parser=parser) == 0
