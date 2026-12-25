from typing import Any

import pytest
import tomlkit
from tomlkit import TOMLDocument

from pipelex.tools.misc.toml_sync import collect_leaf_key_paths, get_nested_value

NESTED_TOML_CONTENT = """title = "hello"

[section]
key = 42

[section.sub]
deep = "x"
"""


def make_doc(doc_kind: str) -> TOMLDocument | dict[str, Any]:
    """Build the same nested structure as a tomlkit document or a plain dict."""
    if doc_kind == "tomlkit":
        return tomlkit.parse(NESTED_TOML_CONTENT)
    return {"title": "hello", "section": {"key": 42, "sub": {"deep": "x"}}}


class TestTomlSyncNestedAccess:
    @pytest.mark.parametrize("doc_kind", ["tomlkit", "plain_dict"])
    @pytest.mark.parametrize(
        ("key_path", "expected_value"),
        [
            ("title", "hello"),
            ("section.key", 42),
            ("section.sub.deep", "x"),
        ],
    )
    def test_get_nested_value_found(self, doc_kind: str, key_path: str, expected_value: Any) -> None:
        """Existing top-level, 2-deep and 3-deep dotted paths are found with the right value."""
        doc = make_doc(doc_kind)
        found, value = get_nested_value(doc, key_path=key_path)
        assert found is True
        assert value == expected_value

    @pytest.mark.parametrize("doc_kind", ["tomlkit", "plain_dict"])
    @pytest.mark.parametrize(
        "key_path",
        [
            "missing",
            "section.missing",
            "absent_table.key",
            "title.sub",
            "section.key.sub",
        ],
    )
    def test_get_nested_value_not_found(self, doc_kind: str, key_path: str) -> None:
        """Missing leaves, missing intermediate tables and traversal through scalars all yield (False, None)."""
        doc = make_doc(doc_kind)
        found, value = get_nested_value(doc, key_path=key_path)
        assert found is False
        assert value is None

    @pytest.mark.parametrize(
        ("toml_text", "expected"),
        [
            pytest.param('alpha = 1\nbeta = "two"\ngamma = true\n', ["alpha", "beta", "gamma"], id="flat_doc"),
            pytest.param(NESTED_TOML_CONTENT, ["title", "section.key", "section.sub.deep"], id="nested_tables"),
            pytest.param("", [], id="empty_doc"),
            pytest.param("nums = [1, 2, 3]\n", ["nums"], id="array_is_single_leaf"),
            # An [[array-of-tables]] is not a dict, so the whole array is one leaf, synced wholesale.
            pytest.param('[[servers]]\nname = "one"\n\n[[servers]]\nname = "two"\n', ["servers"], id="array_of_tables_is_single_leaf"),
            # An inline table is a dict subclass, so its keys become dotted leaf paths.
            pytest.param('inline = {alpha = 1, beta = "two"}\n', ["inline.alpha", "inline.beta"], id="inline_table_recurses"),
        ],
    )
    def test_collect_leaf_key_paths(self, toml_text: str, expected: list[str]) -> None:
        """Every table, at any depth, yields the dotted paths of its leaf keys; any other value is one leaf."""
        assert collect_leaf_key_paths(tomlkit.parse(toml_text)) == expected
