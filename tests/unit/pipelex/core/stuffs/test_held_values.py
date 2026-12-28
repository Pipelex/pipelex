from typing import Any

import pytest

from pipelex.core.stuffs.held_values import count_held_values, count_text_characters
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent


class TestHeldValues:
    @pytest.mark.parametrize(
        ("topic", "value", "nb_values", "nb_characters"),
        [
            ("a text", "note", 1, 4),
            ("a list", ["ab", 3, None], 4, 2),
            ("a mapping counts its keys", {"ab": 1}, 3, 2),
            ("nested", {"a": [{"b": "cd"}]}, 6, 4),
        ],
    )
    def test_values_and_characters_are_counted(self, topic: str, value: Any, nb_values: int, nb_characters: int) -> None:
        assert count_held_values(value=value) == nb_values, topic
        assert count_text_characters(value=value) == nb_characters, topic

    def test_a_shared_part_is_copied_once_and_written_at_each_place(self) -> None:
        shared = ["ab", "cd"]

        assert count_held_values(value=[shared, shared]) == 5
        assert count_text_characters(value=[shared, shared]) == 8

    def test_a_loaded_json_counts_in_a_copy_and_not_in_a_dump(self) -> None:
        """A copy carries the loaded tree, while a dump writes the reference alone."""
        content = JSONContent(url="pipelex-storage://org/value.json")
        unloaded_values = count_held_values(value=content)
        unloaded_characters = count_text_characters(value=content)

        content.accept_loaded_text(text='{"names": ["ab", "cd", "ef"]}')

        assert count_held_values(value=content) == unloaded_values + 5
        assert count_text_characters(value=content) == unloaded_characters

    def test_a_deep_value_is_counted(self) -> None:
        value: list[Any] = []
        for _ in range(5_000):
            value = [value]

        assert count_held_values(value=value) == 5_001

    def test_a_list_content_counts_its_items(self) -> None:
        one = count_held_values(value=ListContent[TextContent](items=[TextContent(text="a")]))
        two = count_held_values(value=ListContent[TextContent](items=[TextContent(text="a"), TextContent(text="b")]))

        assert two - one == count_held_values(value=TextContent(text="b"))
