import random
import re
import time
from typing import cast

import pytest
from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.linkify import linkify
from markdown_it.tree import SyntaxTreeNode

from pipelex.tools.markdown.markdown_parser import (
    MAX_INLINE_NESTING,
    get_markdown_parser,
    html_length_bound,
    markdown_syntax_tree,
    render_markdown_as_html,
    table_cells_bound,
)
from pipelex.tools.markdown.markdown_rules import plain_text
from tests.unit.pipelex.tools.markdown.cases import MarkdownFormattingCases

# The pieces the generated documents are made of: emphasis and its unmatched delimiters, links, references and
# images, tables in and out of containers, padded rows, code, escapes, and every line ending markdown-it knows,
# with characters `str.splitlines` would break at and markdown-it does not.
_PIECES = [
    "*",
    "_",
    "~~",
    "**",
    "a",
    " ",
    "\n",
    "\r",
    "\r\n",
    "\n\n",
    "[",
    "]",
    "(",
    ")",
    "`",
    "\\*",
    "&",
    "<",
    '"',
    'https://a.co/&"x',
    "|",
    "| ",
    "-",
    "-|",
    "|-|",
    ":-",
    "# ",
    "> ",
    ">",
    "  ",
    "\t",
    "1. ",
    "- ",
    "![",
    "](/i.png)",
    "]: /u",
    "[r]",
    "[r][]",
    '\n[r]: /é&"<x> "t&"\n',
    "```py&\n",
    " ",
    "\x85",
    "|a|b|c|\n|-|:-:|-:|\n|1\n",
    "> |a|b|\n> |-|-|\n> |c\n",
    "- |a|b|\n  |-|-|\n  |c\n",
    "![![x](/in)](/out)",
]


def _generated_documents() -> list[str]:
    generator = random.Random(20261002)
    return ["".join(generator.choice(_PIECES) for _ in range(generator.randint(1, 120))) for _ in range(1000)]


def _stock_parser() -> MarkdownIt:
    parser = MarkdownIt("commonmark", {"html": False, "linkify": True}).enable(["table", "strikethrough", "linkify"])
    linkify = parser.linkify
    assert linkify is not None
    linkify.set({"fuzzy_link": False, "fuzzy_email": False})  # pyright: ignore[reportUnknownMemberType]
    return parser


def _link_url_after_pending_scheme(state: StateInline, silent: bool) -> bool:  # kw-only: ignore
    """markdown-it's inline `linkify` as markdown-it-py wrote it up to 4.3, looking for the scheme in the pending text.

    From 4.4 it looks in the source, as far back as the pending text is long, so whether it finds a URL in a link's text, and
    can undo the link, depends on how much text precedes the link. `link_bare_url` keeps to the rule written here.
    """
    if state.linkLevel > 0 or not state.src.startswith("://", state.pos):
        return False
    scheme_match = re.search(r"(?:^|[^a-z0-9.+-])([a-z][a-z0-9.+-]*)$", state.pending, re.IGNORECASE)
    if scheme_match is None:
        return False
    scheme = scheme_match.group(1)
    assert state.md.linkify is not None
    found = state.md.linkify.match_at_start(state.src[state.pos - len(scheme) :])  # pyright: ignore[reportUnknownMemberType]
    if found is None:
        return False
    url = cast("str", found.url).rstrip("*")  # pyright: ignore[reportUnknownMemberType]
    full_url = state.md.normalizeLink(url)
    if not state.md.validateLink(full_url):
        return False
    if not silent:
        state.pending = state.pending[: -len(scheme)]
        state.push("link_open", "a", 1).attrs = {"href": full_url}
        state.push("text", "", 0).content = state.md.normalizeLinkText(url)
        state.push("link_close", "a", -1)
    state.pos += len(url) - len(scheme)
    return True


def _deepest_inline_nesting(*, tree: SyntaxTreeNode) -> int:
    """How many emphasis, strong emphasis, strikethrough and link nodes the deepest path of a syntax tree crosses."""
    deepest = 0
    pending: list[tuple[SyntaxTreeNode, int]] = [(tree, 0)]
    while pending:
        node, depth = pending.pop()
        depth += node.type in {"em", "strong", "s", "link"}
        deepest = max(deepest, depth)
        pending.extend((child, depth) for child in node.children)
    return deepest


class TestMarkdownParser:
    def test_only_a_url_with_a_scheme_becomes_a_link(self) -> None:
        html = render_markdown_as_html("See https://example.com/docs, README.md, www.example.com and ada@example.com.")
        assert '<a href="https://example.com/docs">' in html
        assert "README.md" in html
        assert html.count("<a ") == 1

    def test_an_explicit_link_keeps_its_target_in_html_whatever_its_scheme(self) -> None:
        html = render_markdown_as_html("[the readme](README.md), [files](ftp://example.com/file) and ![a chart](chart.png)")
        assert '<a href="README.md">the readme</a>' in html
        assert '<a href="ftp://example.com/file">files</a>' in html
        assert '<img src="chart.png" alt="a chart" />' in html

    @pytest.mark.parametrize(
        ("markdown_text", "expected_text"),
        [
            (MarkdownFormattingCases.DEEP_EMPHASIS, MarkdownFormattingCases.DEEP_EMPHASIS_TEXT),
            (MarkdownFormattingCases.DEEP_MIXED_EMPHASIS, MarkdownFormattingCases.DEEP_MIXED_EMPHASIS_TEXT),
        ],
    )
    def test_a_syntax_tree_caps_inline_nesting_and_keeps_the_text(self, markdown_text: str, expected_text: str) -> None:
        tree = markdown_syntax_tree(tokens=get_markdown_parser().parse(markdown_text))
        assert _deepest_inline_nesting(tree=tree) == MAX_INLINE_NESTING
        assert plain_text(nodes=tree.children) == expected_text

    def test_an_image_past_the_cap_prints_its_alt_text_as_written(self) -> None:
        markdown_text = "*a " * MAX_INLINE_NESTING + "![a *chart*](chart.png)" + " c*" * MAX_INLINE_NESTING
        tree = markdown_syntax_tree(tokens=get_markdown_parser().parse(markdown_text))
        assert "[image: a *chart*]" in plain_text(nodes=tree.children)

    def test_nesting_within_the_cap_is_left_as_parsed(self) -> None:
        parser = get_markdown_parser()
        nested_to_the_cap = "*a " * MAX_INLINE_NESTING + "b" + " c*" * MAX_INLINE_NESTING
        for document in [*_generated_documents(), nested_to_the_cap]:
            tokens = parser.parse(document)
            expected_html = parser.renderer.render(tokens, parser.options, {})
            markdown_syntax_tree(tokens=tokens)
            assert parser.renderer.render(tokens, parser.options, {}) == expected_html, repr(document)

    def test_joining_fragments_renders_as_markdown_it_does(self) -> None:
        stock = _stock_parser()
        stock.inline.ruler.at("linkify", _link_url_after_pending_scheme)
        parser = get_markdown_parser()
        assert [document for document in _generated_documents() if parser.render(document) != stock.render(document)] == []

    def test_html_length_bound_is_never_below_the_html(self) -> None:
        parser = get_markdown_parser()
        for document in _generated_documents():
            tokens = parser.parse(document)
            assert html_length_bound(tokens=tokens) >= len(parser.renderer.render(tokens, parser.options, {})), repr(document)

    def test_table_cells_bound_is_never_below_the_cells(self) -> None:
        parser = get_markdown_parser()
        for document in _generated_documents():
            cells = sum(1 for token in parser.parse(document) if token.type in {"th_open", "td_open"})
            assert table_cells_bound(markdown_text=document) >= cells, repr(document)

    def test_a_reused_reference_is_counted_at_every_use(self) -> None:
        document = "[a][r] " * 1000 + "\n\n[r]: /" + "y" * 10_000
        assert html_length_bound(tokens=get_markdown_parser().parse(document)) >= 1000 * 10_000

    def test_a_table_with_outer_pipes_counts_its_own_columns(self) -> None:
        document = "| a | b |\n|---|---|\n" + "| x | y |\n" * 99
        assert table_cells_bound(markdown_text=document) == 2 * 100

    def test_delimiter_lines_under_no_header_count_no_cells(self) -> None:
        """A run of `---` lines, as in a YAML stream in a code block, makes no table: a header holds a `|`."""
        document = "```\n" + "---\nkey: value\n" * 300 + "```\n"
        assert table_cells_bound(markdown_text=document) == 0

    def test_padded_cells_are_counted(self) -> None:
        document = "|" + "a|" * 200 + "\r|" + "-|" * 200 + "\r" + "|a\r" * 300
        assert table_cells_bound(markdown_text=document) >= 200 * 301

    def test_a_bare_url_is_linked_as_markdown_it_links_it(self) -> None:
        parser = get_markdown_parser()
        expected_parser = MarkdownIt("commonmark", {"html": False, "linkify": True}).enable(["table", "strikethrough", "linkify"])
        assert expected_parser.linkify is not None
        expected_parser.linkify.set({"fuzzy_link": False, "fuzzy_email": False})  # pyright: ignore[reportUnknownMemberType]
        assert expected_parser.inline.ruler.getRules("")[1] is linkify
        pieces = ["http", "https", "FTP", "x", "a.", "+", "://", "//", ":", "a.com", "/x?q=1", "*", "**", "_", "(", ")", '"', " ", "\n", "&amp;", "`"]
        generator = random.Random(20_261_228)
        nb_linked = 0
        for _ in range(3_000):
            text = "".join(generator.choice(pieces) for _ in range(generator.randint(1, 12))) + generator.choice(["", "https://a.com/b*"])
            html = parser.render(text)
            assert html == expected_parser.render(text), text
            nb_linked += "<a " in html
        assert nb_linked > 1_000

    def test_a_bare_url_ends_at_the_bracket_that_markdown_it_ends_it_at(self) -> None:
        parser = get_markdown_parser()
        expected_parser = MarkdownIt("commonmark", {"html": False, "linkify": True}).enable(["table", "strikethrough", "linkify"])
        assert expected_parser.linkify is not None
        expected_parser.linkify.set({"fuzzy_link": False, "fuzzy_email": False})  # pyright: ignore[reportUnknownMemberType]
        pieces = [
            *"()[]{}()[]{}",
            "a",
            "b.c",
            "/",
            "?",
            ".",
            "..",
            ",",
            "'",
            '"',
            "-",
            "!",
            "|",
            "@",
            ":80",
            "é",
            "\u00a0",
            "\u2028",
            " ",
            "https://a.com/(",
        ]
        generator = random.Random(20_261_228)
        nb_kept_brackets = 0
        for _ in range(3_000):
            text = "https://a.com" + generator.choice(["", "/"]) + "".join(generator.choice(pieces) for _ in range(generator.randint(1, 14)))
            html = parser.render(text)
            assert html == expected_parser.render(text), text
            nb_kept_brackets += re.search(r'href="[^"]*[)}]', html) is not None
        assert nb_kept_brackets > 100

    @pytest.mark.parametrize("piece", ["://", "x://", "http:// ", 'http://"', "http://a.b/(", "http://a.b/[{"])
    def test_a_line_of_url_separators_parses_in_time_proportional_to_its_length(self, piece: str) -> None:
        started = time.perf_counter()
        get_markdown_parser().parse(piece * (200_000 // len(piece)))
        assert time.perf_counter() - started < 5

    @pytest.mark.parametrize("text_before", ["", "a ", "abcd ", "a much longer text "])
    def test_a_link_whose_text_holds_a_url_is_that_link_however_long_the_text_before_it(self, text_before: str) -> None:
        html = render_markdown_as_html(f'{text_before}[http://a.b/"](/c)"')
        assert html == f'<p>{text_before}<a href="/c">http://a.b/&quot;</a>&quot;</p>\n'

    def test_a_url_separator_whose_scheme_stands_elsewhere_is_text(self) -> None:
        assert render_markdown_as_html("ahttps[<http://a.b>://") == '<p>ahttps[<a href="http://a.b">http://a.b</a>://</p>\n'
        assert render_markdown_as_html('http[://a.b/"](/c)"') == '<p>http<a href="/c">://a.b/&quot;</a>&quot;</p>\n'
