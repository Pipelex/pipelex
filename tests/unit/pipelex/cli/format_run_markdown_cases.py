from typing import Any, ClassVar


class FormatRunMarkdownCases:
    # A run's main output as plain data whose own keys are named like the keys kajson reserves, an escape-entry-shaped
    # list included: the renderer shows it as it stands.
    PAYLOAD_WITH_KAJSON_KEY_NAMES: ClassVar[dict[str, Any]] = {
        "__class__": {"text": "named like the class key"},
        "__module__": {"number": 7},
        "__kajson_escaped__": [["__class__", "shaped like an escape entry"]],
        "plain": {"text": "ordinary"},
        "empty_entry": {"__kajson_escaped__": [], "name": "John"},
    }
