"""Which way a content writes its JSON form: through kajson, or as plain JSON.

`StuffContent.rendered_json` writes kajson's JSON of the content's `smart_dump()`, and `HtmlContent` writes kajson's JSON of
its value form, while the natives with a JSON form of their own (`JSONContent`, `TextContent`, `NumberContent` and the
other fixed-field contents) write plain JSON with `json.dumps`. kajson marks some objects it writes with `__class__` and
`__module__` and moves a dict's own keys of those names, and its `__kajson_escaped__` key, into one escape entry, so the
data a kajson-written form holds is read back with `pipelex.tools.misc.json_utils.plain_data_from_kajson_json`, while a
plain form is its data as it stands: the same reading of a plain form would take a `JSON` content's own keys for kajson's.
"""

from typing import Final

from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.stuff_content import StuffContent

#: The implementations of `rendered_json` that write kajson's JSON. A content class with any other implementation, or
#: with its own `rendered_json_async`, is read as writing plain JSON, which shows its form as it stands.
_KAJSON_RENDERED_JSON_IMPLEMENTATIONS: Final = (StuffContent.rendered_json, HtmlContent.rendered_json)


def is_rendered_json_kajson(*, content: StuffContent) -> bool:
    """Whether the JSON form `content.rendered_json_async()` returns is written by kajson, decided by the implementation its class runs."""
    content_class = type(content)
    if content_class.rendered_json_async is not StuffContent.rendered_json_async:
        return False
    return any(content_class.rendered_json is implementation for implementation in _KAJSON_RENDERED_JSON_IMPLEMENTATIONS)
