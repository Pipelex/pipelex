"""The view Rich prints of a value as indented JSON, its text measured as it is written."""

from typing import TYPE_CHECKING, Any

from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.misc.structured_text import indented_json

if TYPE_CHECKING:
    from rich.json import JSON


def make_json_view(*, data: Any) -> "JSON":
    """What `rich.json.JSON.from_data(data, indent=4)` gives, its text written through the work policy.

    Raises:
        WorkRefusedError: The work policy refuses a text this long.
    """
    require_rich_for_rendering()
    from rich.highlighter import JSONHighlighter
    from rich.json import JSON

    text = JSONHighlighter()(indented_json(data, indent=4, ensure_ascii=False))
    text.no_wrap = True
    text.overflow = None
    json_view = JSON("null")
    json_view.text = text
    return json_view
