import json
from typing import ClassVar

from typing_extensions import override

from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.yes_no_content import YesNoContent


class CompositeWithPlainJson(CompositeContent):
    """A content whose class overrides `rendered_json` with plain JSON, under a class whose own form kajson writes."""

    @override
    def rendered_json(self) -> str:
        return json.dumps(self.smart_dump())


class RenderedJsonEncodingCases:
    # Each case is (id, content, whether kajson writes its JSON form).
    CONTENTS: ClassVar[list[tuple[str, StuffContent, bool]]] = [
        ("composite", CompositeContent.model_validate({"__class__": TextContent(text="hello")}), True),
        ("list", ListContent[TextContent](items=[TextContent(text="item")]), True),
        ("image", ImageContent(url="https://example.test/a.png"), True),
        ("html", HtmlContent(inner_html="<p>hello</p>", css_class="note"), True),
        ("json", JSONContent(json_obj={"__class__": "X", "__module__": "Y", "a": 1}), False),
        ("text", TextContent(text="hello"), False),
        ("number", NumberContent(number=7), False),
        ("yes_no", YesNoContent(yes_no=True), False),
        ("override_of_a_kajson_class", CompositeWithPlainJson.model_validate({"plain": TextContent(text="hello")}), False),
    ]
