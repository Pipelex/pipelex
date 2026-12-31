import random
from typing import Any

import pytest
from markdown_it import MarkdownIt
from markdown_it.rules_core.linkify import linkify
from markdown_it.rules_inline import image, link
from pytest_mock import MockerFixture

from pipelex.tools.markdown import markdown_link_rules
from pipelex.tools.markdown.markdown_parser import get_markdown_parser, render_markdown_as_html

_LONG_LABEL = "a long label " * 12

# Links, images, references and bare addresses, whole and cut, with the characters that end, escape or hide one.
_LINK_PIECES = [
    *("[", "[", "![", "]", "]", "(", ")", "](", "][", "[]", "](/u)", "][r]", "[r]", "[ R ]", "[a](/u)", "![a](/i.png)"),
    *('(/u "t")', "(</u v> (t))", "( /u", "(javascript:x)", "<", ">", '"', "'", "`", "*", "_", "~~", "\\", "&amp;", "!"),
    *(
        "http://a.b/",
        "https://a.b/x",
        "http",
        "://",
        "//",
        "//a.b",
        "//a.b/",
        "mailto:a@b.co",
        "MAILTO:a@xn--bcher-kva.de",
        "MAILTO:",
        "@",
        ":",
        "/",
        ".",
        "-",
    ),
    *(" ", " ", "  ", "\n", "\u00a0", "a", "é", "ß", "SS", "{", "}", _LONG_LABEL, _LONG_LABEL.upper()),
]
_REFERENCES = f'[r]: /ref "t"\n[a]: /a\n[{_LONG_LABEL}]: /long\n[{_LONG_LABEL}ß]: /longer\n\n'


def _parser_with_markdown_it_rules() -> MarkdownIt:
    """Pipelex's parser, with markdown-it's own rules for links, images and the addresses left once a text is parsed."""
    parser = get_markdown_parser.__wrapped__()
    parser.linkify = MarkdownIt().linkify
    assert parser.linkify is not None
    parser.linkify.set({"fuzzy_link": False, "fuzzy_email": False})  # pyright: ignore[reportUnknownMemberType]
    parser.inline.ruler.at("link", link)
    parser.inline.ruler.at("image", image)
    parser.core.ruler.at("linkify", linkify)
    return parser


class TestMarkdownLinkRules:
    def test_links_images_and_addresses_make_the_tokens_markdown_it_makes(self) -> None:
        parser = get_markdown_parser()
        expected_parser = _parser_with_markdown_it_rules()
        generator = random.Random(20_261_230)
        nb_links = nb_images = 0
        for _ in range(4_000):
            pieces = generator.sample(_LINK_PIECES, generator.choice([5, 10, len(_LINK_PIECES)]))
            text = "".join(generator.choice(pieces) for _ in range(generator.randint(1, 40)))
            document = generator.choice(["", _REFERENCES]) + text
            tokens = [token.as_dict() for token in parser.parse(document)]
            assert tokens == [token.as_dict() for token in expected_parser.parse(document)], repr(document)
            html = parser.render(document)
            assert html == expected_parser.render(document), repr(document)
            nb_links += "<a " in html
            nb_images += "<img " in html
        assert nb_links > 1_000
        assert nb_images > 300

    @pytest.mark.parametrize("label", ["r", " R\n", _LONG_LABEL, _LONG_LABEL.upper(), f" {_LONG_LABEL}  SS ", f"{_LONG_LABEL}ß"])
    @pytest.mark.parametrize("markdown_format", ["[{}]", "[{}][]", "[text][{}]", "![{}]", "![text][{}]"])
    def test_a_reference_is_found_by_its_label_however_long(self, label: str, markdown_format: str) -> None:
        document = _REFERENCES + markdown_format.format(label)
        html = render_markdown_as_html(document)
        assert 'href="/' in html or 'src="/' in html
        assert html == _parser_with_markdown_it_rules().render(document)

    def test_a_reference_is_found_in_each_text_parsed_with_one_environment(self) -> None:
        parser = get_markdown_parser()
        env: dict[str, Any] = {}
        for label in (_LONG_LABEL, f"{_LONG_LABEL}again"):
            env.pop("references", None)
            assert '<a href="/u">' in parser.render(f"[{label}]\n\n[{label}]: /u", env)

    @pytest.mark.parametrize("ending", ["", " ]", " ](/u)", ' ](/u "title"', " ][r]", " ][x]"])
    def test_a_line_is_gone_through_once_whatever_brackets_it_holds(self, mocker: MockerFixture, ending: str) -> None:
        parser = get_markdown_parser()
        go_on = mocker.spy(parser.inline, "skipToken")
        look_up = mocker.spy(markdown_link_rules, "normalizeReference")
        read_destination = mocker.spy(markdown_link_rules, "parseLinkDestination")
        nb_steps: list[int] = []
        for nb_notes in (200, 400):
            go_on.reset_mock()
            look_up.reset_mock()
            read_destination.reset_mock()
            text = "[the note: http://a.b/\\" * nb_notes + ending
            parser.parse(f"[r]: /u\n\n{text}")
            nb_steps.append(go_on.call_count)
            assert sum(len(call.args[0]) for call in look_up.call_args_list) < len(text)
            assert read_destination.call_count <= 1
        assert nb_steps[1] <= 2 * nb_steps[0] + 10

    @pytest.mark.parametrize(
        ("text", "nb_links"),
        [
            pytest.param("ahttp://a.b/" * 100, 0, id="a-scheme-that-is-not-linked"),
            pytest.param("//a.b/c," * 100 + "d", 1, id="one-address-holding-others"),
            pytest.param("//a.b/c " * 100, 100, id="addresses-side-by-side"),
        ],
    )
    def test_an_address_is_matched_only_where_it_can_be_kept(self, mocker: MockerFixture, text: str, nb_links: int) -> None:
        parser = get_markdown_parser()
        match_address = mocker.spy(parser.linkify, "test_schema_at")

        html = render_markdown_as_html(text)

        # The first one is also matched to tell whether the text holds any, by each of the two rules that ask.
        assert match_address.call_count <= nb_links + 2
        assert html.count("<a ") == nb_links
        assert html == _parser_with_markdown_it_rules().render(text)
