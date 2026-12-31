"""Writing a value as indented text: the same text as before, measured as it grows."""

import json
from datetime import date
from typing import Any

import pytest
from kajson.json_encoder import UniversalJSONEncoder
from pydantic_core import to_json
from rich.json import JSON
from typing_extensions import override

from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.misc.markdown_utils import convert_to_markdown
from pipelex.tools.misc.structured_text import ask_about_indenting, indented_json, indented_json_or_compact, writing_json_compactly
from tests.helpers.recording_work_policy import recording_work_policy

_ORDER: dict[str, Any] = {"order": {"lines": [{"sku": "A1", "sizes": [1, 2]}, "a\nb"], "note": None, "empty": [], "accent": "é"}, "paid": True}


def _nested_lists(*, depth: int, width: int) -> Any:
    value: Any = [1] * width
    for _ in range(depth):
        value = [value]
    return value


class TestStructuredText:
    @pytest.mark.parametrize(
        ("encoder_class", "data"),
        [
            pytest.param(json.JSONEncoder, _ORDER, id="standard"),
            # The date is a value the standard encoder refuses.
            pytest.param(UniversalJSONEncoder, {**_ORDER, "placed_on": date(2026, 12, 28)}, id="universal"),
        ],
    )
    def test_the_json_is_the_one_json_dumps_writes(self, encoder_class: type[json.JSONEncoder], data: dict[str, Any]) -> None:
        expected = json.dumps(data, indent=4, cls=encoder_class)
        assert indented_json(data, indent=4, encoder_class=encoder_class) == expected
        with recording_work_policy() as policy:
            assert indented_json(data, indent=4, encoder_class=encoder_class) == expected
        assert policy.amounts_at(place=WorkPlace.STRUCTURED_TEXT, measure=WorkMeasure.CHARACTERS) == [len(expected)]

    @pytest.mark.parametrize(
        ("topic", "data", "expected"),
        [
            ("nested lists indent once per list", [[1, [2, 3]], 4], "- - 1\n  - - 2\n    - 3\n- 4"),
            ("a single short item stays on the line of its key", {"tags": ["a"]}, "# tags: - a"),
            ("several items go under their key", {"tags": ["a", "b"]}, "# tags\n\n- a\n- b"),
            ("a mapping in a list keeps no blank line", [{"name": "x", "sizes": [1, 2]}], "- # name: x\n  # sizes\n  - 1\n  - 2"),
            ("a text of several lines goes on under its bullet", ["a\n\nb", "c"], "- a\n  b\n- c"),
            ("an empty list holds nothing after its key", {"tags": []}, "# tags: "),
            ("a missing value is named", {"note": None}, "# note: None"),
        ],
    )
    def test_markdown_of_nested_data(self, topic: str, data: Any, expected: str) -> None:
        assert convert_to_markdown(data) == expected, topic

    def test_a_refused_json_is_written_without_indentation(self) -> None:
        nested = _nested_lists(depth=60, width=50)
        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 1000}):
            assert indented_json_or_compact(nested, indent=2) == json.dumps(nested)
            with writing_json_compactly():
                assert indented_json(nested, indent=4) == json.dumps(nested)

    @pytest.mark.parametrize("is_markdown", [True, False])
    def test_the_length_is_stated_as_the_text_grows(self, is_markdown: bool) -> None:
        """Nesting multiplies the text, and the policy is asked well before the whole of it is written."""
        nested = _nested_lists(depth=60, width=5000)

        def write() -> str:
            return convert_to_markdown(nested) if is_markdown else indented_json(nested, indent=4)

        with recording_work_policy() as policy:
            text = write()
        amounts = policy.amounts_at(place=WorkPlace.STRUCTURED_TEXT, measure=WorkMeasure.CHARACTERS)
        assert amounts == sorted(amounts)
        assert len(amounts) > 2
        assert amounts[-1] == len(text)

        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 100_000}) as policy, pytest.raises(WorkRefusedError):
            write()
        assert policy.amounts_at(place=WorkPlace.STRUCTURED_TEXT, measure=WorkMeasure.CHARACTERS)[-1] < 200_000

    @pytest.mark.parametrize("indent", [2, 4])
    def test_the_length_asked_about_is_the_length_once_indented(self, indent: int) -> None:
        values: list[Any] = [1, 1.5, float("nan"), True, None, "", 'quo"te\\', 'Été\n{"a": [1, 2]}', "\u2028"]
        data: dict[str, Any] = {"values": values, 'k"e:y,[': [[], {}, [[]], [{}], {"a": {"b": values}}], "": _nested_lists(depth=5, width=2)}

        with recording_work_policy(limits={}) as policy:
            ask_about_indenting(compact_json=to_json(data).decode(), indent=indent)

        asked = policy.amounts_at(place=WorkPlace.STRUCTURED_TEXT, measure=WorkMeasure.CHARACTERS)
        assert asked == [len(to_json(data, indent=indent).decode())]

    def test_a_wide_value_is_refused_before_all_of_it_is_converted(self) -> None:
        """What each value is certain to write counts as it is converted, so a refusal leaves the rest unread."""
        converted_sizes: list[int] = []

        class _Size(int):
            @override
            def __str__(self) -> str:
                converted_sizes.append(1)
                return "size"

        rows = [{"name": "x" * 100, "size": _Size(index)} for index in range(10_000)]
        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 100_000}), pytest.raises(WorkRefusedError):
            convert_to_markdown(rows)
        assert 0 < len(converted_sizes) < 2_000

    @pytest.mark.asyncio
    async def test_the_items_of_a_list_count_as_one_text(self) -> None:
        """A list writes its items one by one, and the policy hears of the text they make together."""
        items = ListContent[JSONContent](items=[JSONContent(json_obj={"name": "x" * 50}) for _ in range(20)])
        for render in (items.rendered_markdown, items.rendered_plain):
            with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 500}), pytest.raises(WorkRefusedError):
                render()
        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 500}), pytest.raises(WorkRefusedError):
            await items.rendered_markdown_async()
        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 500}):
            for item in items.items:
                item.rendered_markdown()

    def test_the_view_of_a_json_value_is_measured_and_reads_as_rich_writes_it(self) -> None:
        data = {"name": "é", "rows": [1, {"size": None}]}
        with recording_work_policy() as policy:
            view = JSONContent(json_obj=data).rendered_pretty()
        assert isinstance(view, JSON)
        assert view.text == JSON.from_data(data, indent=4).text
        assert policy.amounts_at(place=WorkPlace.STRUCTURED_TEXT, measure=WorkMeasure.CHARACTERS) == [len(view.text.plain)]
