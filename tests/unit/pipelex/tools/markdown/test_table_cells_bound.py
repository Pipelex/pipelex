"""The bound on a text's table cells, taken from its lines, against the cells markdown-it parses them into.

A code block's lines make no table, so the bound leaves out the code blocks it can be certain of. A fence it took for one
that opens, or that closes, while markdown-it does not, would hide the tables after it, so each case and each generated
document is parsed too, by both parsers whose texts are bounded: Pipelex's, which reads no raw HTML, and Rich's, which does.
"""

import random

import pytest

from pipelex.tools.markdown.markdown_parser import get_markdown_parser, table_cells_bound
from pipelex.tools.markdown.pretty_markdown import (
    _pretty_parser,  # pyright: ignore[reportPrivateUsage]
)
from tests.helpers.markdown_documents import fenced_manifests

_TABLE = "| a | b |\n|---|---|\n| 1 | 2 |\n"
_TABLE_CELLS = 4

# The lines the generated documents are made of: fences of both characters, of several lengths, indented and in
# containers, with an info string or none, and the lines a fence is ambiguous beside, with tables everywhere.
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


def _parsed_cells(*, document: str) -> int:
    return max(
        sum(1 for token in parser.parse(document) if token.type in {"th_open", "td_open"}) for parser in (get_markdown_parser(), _pretty_parser())
    )


class TestTableCellsBound:
    @pytest.mark.parametrize(
        ("document", "expected_bound"),
        [
            pytest.param(f"```\n{_TABLE}```\n", 0, id="fence"),
            pytest.param(f"~~~ a`b\n{_TABLE}~~~\n", 0, id="tildes_with_a_backtick_in_the_info"),
            pytest.param(f"````md\n```\n{_TABLE}```\n{_TABLE}````\n", 0, id="shorter_fences_inside"),
            pytest.param(f"```\n~~~\n{_TABLE}```\n", 0, id="other_fence_inside"),
            pytest.param(f"```\n{_TABLE}``` x\n{_TABLE}   ````  \n", 0, id="closed_by_a_longer_fence_with_no_info"),
            pytest.param(f"```\n{_TABLE}    ```\n{_TABLE}```\n", 0, id="closing_fence_too_indented"),
            pytest.param(f"```\n{_TABLE}\n{_TABLE}", 0, id="never_closed"),
            pytest.param(f"text\n```\n{_TABLE}```\n", 0, id="fence_under_a_paragraph"),
            pytest.param("- step\n\n  ```\n  | a | b |\n  |---|---|\n\n  | 1 |\n  ```\n", 0, id="fence_in_a_list_item"),
            pytest.param("1.  - step\n\n      ```\n      | a | b |\n      |---|---|\n      ```\n", 0, id="fence_in_a_nested_list"),
            pytest.param(f"<details>\n\n```\n{_TABLE}```\n\n</details>\n", 0, id="fence_after_an_html_block"),
            pytest.param(f"<!-- note -->\n\n```\n{_TABLE}```\n", 0, id="fence_after_a_comment"),
            pytest.param(f"```\n{_TABLE}```\n{_TABLE}", _TABLE_CELLS, id="table_after_a_fence"),
            pytest.param(f"{_TABLE}```\n{_TABLE}```\n", _TABLE_CELLS, id="table_before_a_fence"),
            pytest.param(f"```a`b\n{_TABLE}", _TABLE_CELLS, id="backtick_in_the_info"),
            pytest.param(f"``\n{_TABLE}", _TABLE_CELLS, id="two_backticks"),
        ],
    )
    def test_the_cells_of_a_code_block_are_left_out(self, document: str, expected_bound: int) -> None:
        assert _parsed_cells(document=document) == expected_bound
        assert table_cells_bound(markdown_text=document) == expected_bound

    @pytest.mark.parametrize(
        "document",
        [
            pytest.param(f"- ```\n  code\n  ```\n\n  {_TABLE}".replace("\n|", "\n  |"), id="opened_on_the_line_of_a_list_marker"),
            pytest.param(f"- step\n\n  ```\n  code\n\n{_TABLE}```\n", id="list_item_left_before_the_fence_closes"),
            pytest.param(f"  ```\ncode\n```\n{_TABLE}", id="indented_fence_over_text_that_is_not"),
            pytest.param(f"   ```\n\n    ```\n```\n{_TABLE}", id="closing_fence_that_may_be_too_indented"),
            pytest.param("- <!--\n  ```\n  -->\n\n  | a | b |\n  |---|---|\n  | 1 | 2 |\n", id="fence_in_a_comment_of_a_list_item"),
            pytest.param(f"> ```\n> code\n{_TABLE}", id="quote_left_before_the_fence_closes"),
            pytest.param(f"    ```\n{_TABLE}", id="indented_code"),
            pytest.param("``` a|b\n|---|---|\n| 1 | 2 |\n", id="fence_that_is_a_table_header"),
            pytest.param(f"<!--\n```\n-->\n{_TABLE}", id="fence_in_a_comment"),
            pytest.param(f"<pre>\n\n```\n</pre>\n{_TABLE}", id="fence_in_preformatted_html"),
            pytest.param(f"<div>\n```\n</div>\n\n{_TABLE}", id="fence_in_an_html_block"),
        ],
    )
    def test_a_table_is_counted_where_a_fence_is_not_one_or_closes_early(self, document: str) -> None:
        cells = _parsed_cells(document=document)
        assert cells >= _TABLE_CELLS
        assert table_cells_bound(markdown_text=document) >= cells

    def test_the_bound_is_never_below_the_cells_of_mixed_fences(self) -> None:
        generator = random.Random(20261225)
        documents = [_generated_document(generator=generator) for _ in range(4_000)]
        assert [document for document in documents if table_cells_bound(markdown_text=document) < _parsed_cells(document=document)] == []

    def test_a_long_code_block_of_documents_counts_no_cells(self) -> None:
        assert table_cells_bound(markdown_text=fenced_manifests(count=400)) == 0
