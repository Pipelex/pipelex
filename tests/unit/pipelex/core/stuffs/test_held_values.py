from typing import Any

import pytest

from pipelex.core.stuffs.held_values import HeldAmounts, count_held_values, count_written_characters, measure_held_amounts
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent


class TestHeldValues:
    @pytest.mark.parametrize(
        ("topic", "value", "nb_values", "nb_characters"),
        [
            ("a text", "note", 1, 4),
            ("a list", ["ab", 3, None], 4, 5),
            ("a mapping counts its keys", {"ab": 1}, 3, 4),
            ("nested", {"a": [{"b": "cd"}]}, 6, 7),
        ],
    )
    def test_values_and_characters_are_counted(self, topic: str, value: Any, nb_values: int, nb_characters: int) -> None:
        assert count_held_values(value=value) == nb_values, topic
        assert count_written_characters(value=value) == nb_characters, topic

    def test_what_a_value_holds_is_measured_with_the_text_a_stored_value_loaded(self) -> None:
        content = TextContent(url="pipelex-storage://org/note.txt")
        unloaded = measure_held_amounts(value=content)

        content.accept_loaded_text(text="a note")

        loaded = measure_held_amounts(value=content)
        assert loaded == HeldAmounts(values=unloaded.values, characters=unloaded.characters + len("a note"))
        assert loaded.values == count_held_values(value=content)

    def test_a_shared_part_is_held_once_and_a_text_alone_holds_its_characters(self) -> None:
        shared = {"name": "ab"}

        assert measure_held_amounts(value=[shared, shared]) == HeldAmounts(values=5, characters=6)
        assert measure_held_amounts(value="note") == HeldAmounts(values=1, characters=4)

    def test_a_shared_part_is_copied_once_and_written_at_each_place(self) -> None:
        shared = ["ab", "cd"]

        assert count_held_values(value=[shared, shared]) == 5
        assert count_written_characters(value=[shared, shared]) == 11

    def test_a_loaded_json_counts_in_a_copy_and_not_in_a_dump(self) -> None:
        """A copy carries the loaded tree, while a dump writes the reference alone."""
        content = JSONContent(url="pipelex-storage://org/value.json")
        unloaded_values = count_held_values(value=content)
        unloaded_characters = count_written_characters(value=content)

        content.accept_loaded_text(text='{"names": ["ab", "cd", "ef"]}')

        assert count_held_values(value=content) == unloaded_values + 5
        assert count_written_characters(value=content) == unloaded_characters

    def test_a_deep_value_is_counted(self) -> None:
        value: list[Any] = []
        for _ in range(5_000):
            value = [value]

        assert count_held_values(value=value) == 5_001

    def test_a_list_content_counts_its_items(self) -> None:
        one = count_held_values(value=ListContent[TextContent](items=[TextContent(text="a")]))
        two = count_held_values(value=ListContent[TextContent](items=[TextContent(text="a"), TextContent(text="b")]))

        assert two - one == count_held_values(value=TextContent(text="b"))

    def test_a_value_that_holds_itself_is_counted_once_inside_itself(self) -> None:
        value: dict[str, Any] = {"name": "ab"}
        value["self"] = value

        assert count_written_characters(value=value) == 11
        assert count_held_values(value=value) == 5

    def test_a_part_nested_in_itself_many_times_over_is_counted_without_walking_each_place(self) -> None:
        value: list[Any] = ["ab"]
        for _ in range(60):
            value = [value, value]

        assert count_written_characters(value=value) == 3 * 2**60 + (2**60 - 1)

    def test_the_names_of_fields_are_written_for_each_object(self) -> None:
        one = count_written_characters(value=ListContent[TextContent](items=[TextContent(text="ab")]))
        two = count_written_characters(value=ListContent[TextContent](items=[TextContent(text="ab"), TextContent(text="cd")]))

        assert two - one >= sum(len(name) for name in TextContent.model_fields)
