import json

import pytest

from pipelex.core.stuffs.rendered_json_encoding import is_rendered_json_kajson
from pipelex.core.stuffs.stuff_content import StuffContent
from tests.unit.pipelex.core.stuffs.rendered_json_encoding_cases import RenderedJsonEncodingCases


class TestRenderedJsonEncoding:
    @pytest.mark.parametrize(
        ("topic", "content", "is_kajson"),
        RenderedJsonEncodingCases.CONTENTS,
        ids=[case[0] for case in RenderedJsonEncodingCases.CONTENTS],
    )
    def test_the_implementation_a_class_runs_decides(self, topic: str, content: StuffContent, is_kajson: bool) -> None:
        """The default `rendered_json` and `HtmlContent`'s write kajson's JSON; any other implementation is plain JSON."""
        assert is_rendered_json_kajson(content=content) is is_kajson, topic

    def test_a_plain_form_holds_its_keys_as_they_stand(self) -> None:
        """A `JSON` content, read as plain, keeps its own `__class__` and `__module__` keys in its JSON form."""
        content = next(case[1] for case in RenderedJsonEncodingCases.CONTENTS if case[0] == "json")
        assert json.loads(content.rendered_json()) == {"__class__": "X", "__module__": "Y", "a": 1}
