from typing import Any

import pytest

from pipelex.core.stuffs.html_rendering import render_value_html


class TestRenderValueHtml:
    """Plain strings must ALWAYS be escaped — a value that merely looks like HTML is untrusted input."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            # A field value shaped like an HTML tag is an XSS vector and must not pass through raw
            pytest.param("<img src=x onerror=alert(1)>", "&lt;img src=x onerror=alert(1)&gt;", id="html-tag"),
            pytest.param("Tom & Jerry <3", "Tom &amp; Jerry &lt;3", id="ampersand-and-lt"),
            pytest.param(["<script>alert(1)</script>"], "<ul><li>&lt;script&gt;alert(1)&lt;/script&gt;</li></ul>", id="inside-list"),
            pytest.param({"payload": "<b>bold</b>"}, "<dl><dt>payload</dt><dd>&lt;b&gt;bold&lt;/b&gt;</dd></dl>", id="inside-dict"),
            # None is the only branch producing a literal HTML fragment with no data-derived value
            pytest.param(None, "<em>None</em>", id="none"),
        ],
    )
    def test_string_is_escaped_and_none_is_literal(self, value: Any, expected: str):
        assert render_value_html(value) == expected

    @pytest.mark.parametrize(
        ("bool_value", "expected"),
        [
            (True, "True"),
            (False, "False"),
        ],
    )
    def test_bool_renders_as_true_false_not_int(self, bool_value: bool, expected: str):
        """Guards the bool-before-int match-arm ordering: bool is a subclass of int, so a reorder would render True as '1'."""
        result = render_value_html(bool_value)
        assert result == expected

    @pytest.mark.parametrize(
        "empty_container",
        [
            [],
            (),
            {},
        ],
    )
    def test_empty_containers_render_as_em_empty(self, empty_container: Any):
        result = render_value_html(empty_container)
        assert result == "<em>empty</em>"
