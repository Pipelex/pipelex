from typing import Any, ClassVar

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent


class LocalRunReservedKeys:
    # Main outputs holding keys named like the keys kajson reserves, as their own data. Each case is (id, native concept,
    # content, the data a run shows for it): every key under its own name, nothing dropped and nothing added.
    MAIN_OUTPUTS: ClassVar[list[tuple[str, NativeConceptCode, StuffContent, Any]]] = [
        (
            "json_with_class_and_module_keys",
            NativeConceptCode.JSON,
            JSONContent(json_obj={"__class__": "X", "__module__": "Y", "a": 1}),
            {"__class__": "X", "__module__": "Y", "a": 1},
        ),
        (
            "json_with_an_escape_shaped_entry",
            NativeConceptCode.JSON,
            JSONContent(json_obj={"__kajson_escaped__": [["__class__", "X"]], "name": "John"}),
            {"__kajson_escaped__": [["__class__", "X"]], "name": "John"},
        ),
        (
            "json_with_an_empty_escape_shaped_entry",
            NativeConceptCode.JSON,
            JSONContent(json_obj={"__kajson_escaped__": [], "name": "John"}),
            {"__kajson_escaped__": [], "name": "John"},
        ),
        (
            "composite_with_a_class_component",
            NativeConceptCode.COMPOSITE,
            CompositeContent.model_validate({"__class__": TextContent(text="hello"), "plain": TextContent(text="kept")}),
            {"__class__": {"text": "hello"}, "plain": {"text": "kept"}},
        ),
        (
            "composite_with_class_and_module_components",
            NativeConceptCode.COMPOSITE,
            CompositeContent.model_validate(
                {"__class__": TextContent(text="hello"), "__module__": NumberContent(number=7), "plain": TextContent(text="kept")}
            ),
            {"__class__": {"text": "hello"}, "__module__": {"number": 7}, "plain": {"text": "kept"}},
        ),
    ]
