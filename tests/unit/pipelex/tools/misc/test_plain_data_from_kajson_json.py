import json
from typing import Any

import pytest
from kajson import kajson

from pipelex.tools.misc.json_utils import clean_json_content, plain_data_from_kajson_json
from tests.unit.pipelex.tools.misc.kajson_json_cases import KajsonJsonCases


class TestPlainDataFromKajsonJson:
    @pytest.mark.parametrize(
        ("topic", "parsed", "expected"),
        KajsonJsonCases.PARSED_TO_PLAIN,
        ids=[case[0] for case in KajsonJsonCases.PARSED_TO_PLAIN],
    )
    def test_parsed_kajson_json_becomes_plain_data(self, topic: str, parsed: Any, expected: Any) -> None:
        """Each object loses its class marker, each escape entry kajson wrote gives its keys back, and anything else stays."""
        plain = plain_data_from_kajson_json(parsed)
        assert plain == expected, topic

    def test_data_kajson_wrote_comes_back_with_every_key(self) -> None:
        """Data holding kajson's reserved keys as its own, written by kajson and read with plain `json.loads`, comes back equal."""
        written = kajson.dumps(KajsonJsonCases.DATA_WITH_RESERVED_KEYS)
        assert "__kajson_escaped__" in written, "the keys must travel in an escape entry for this test to mean anything"
        plain = plain_data_from_kajson_json(json.loads(written))
        assert plain == KajsonJsonCases.DATA_WITH_RESERVED_KEYS

    def test_input_is_left_unchanged(self) -> None:
        """The walk builds a copy: the parsed value it was handed keeps its marker and its escape entry."""
        parsed: dict[str, Any] = {"__class__": "Leaf", "__module__": "some.module", "__kajson_escaped__": [["__class__", "data"]]}
        snapshot = json.loads(json.dumps(parsed))
        plain_data_from_kajson_json(parsed)
        assert parsed == snapshot

    def test_cleaning_with_no_field_to_skip_keeps_restored_keys(self) -> None:
        """`clean_json_content` with no field to skip keeps a restored `__class__` key; by default it still drops it."""
        plain = plain_data_from_kajson_json({"name": "x", "__kajson_escaped__": [["__class__", "data"]]})
        assert clean_json_content(plain, fields_to_skip=()) == {"name": "x", "__class__": "data"}
        assert clean_json_content(plain) == {"name": "x"}
