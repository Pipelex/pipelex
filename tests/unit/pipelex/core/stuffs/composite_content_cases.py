from typing import Any, ClassVar

from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.text_content import TextContent


class CompositeContentCases:
    # Components named like the keys kajson writes its class marker under, beside an ordinary one.
    # Each case is (id, components): the composite is built from the components directly.
    COMPONENTS_WITH_MARKER_NAMES: ClassVar[list[tuple[str, dict[str, Any]]]] = [
        (
            "class_name",
            {
                "__class__": TextContent(text="named like the class key"),
                "plain": TextContent(text="ordinary"),
            },
        ),
        (
            "module_name",
            {
                "__module__": NumberContent(number=7),
                "plain": TextContent(text="ordinary"),
            },
        ),
        (
            "both_names",
            {
                "__class__": TextContent(text="named like the class key"),
                "__module__": NumberContent(number=7),
                "plain": TextContent(text="ordinary"),
            },
        ),
        (
            "escape_entry_name",
            {
                "__kajson_escaped__": TextContent(text="named like the escape entry"),
                "plain": TextContent(text="ordinary"),
            },
        ),
    ]
