from typing import Any

import pytest
from kajson import kajson

from pipelex.core.stuffs.json_content import JSONContent
from tests.unit.pipelex.core.stuffs.json_content.cases import JsonContentCases


class TestJSONContentKajsonRoundTrip:
    @pytest.mark.parametrize(
        ("json_obj"),
        [case[1] for case in JsonContentCases.JSON_OBJS_WITH_KAJSON_KEYS],
        ids=[case[0] for case in JsonContentCases.JSON_OBJS_WITH_KAJSON_KEYS],
    )
    def test_json_obj_keeps_every_key(self, json_obj: dict[str, Any]):
        """A JSON object holding `__class__`, `__module__` or `__kajson_escaped__`, at any depth, comes back through kajson as it was."""
        content = JSONContent(json_obj=json_obj)

        rehydrated = kajson.loads(kajson.dumps(content))

        assert isinstance(rehydrated, JSONContent)
        assert rehydrated.json_obj == json_obj

    @pytest.mark.parametrize(
        ("json_obj"),
        [case[1] for case in JsonContentCases.JSON_OBJS_WITH_KAJSON_KEYS],
        ids=[case[0] for case in JsonContentCases.JSON_OBJS_WITH_KAJSON_KEYS],
    )
    def test_smart_dump_keeps_every_key(self, json_obj: dict[str, Any]):
        """The content's smart dump, a plain dict, comes back through kajson with every key of the JSON object."""
        smart_dump = JSONContent(json_obj=json_obj).smart_dump()

        rehydrated = kajson.loads(kajson.dumps(smart_dump))

        assert rehydrated == {"json_obj": json_obj}
