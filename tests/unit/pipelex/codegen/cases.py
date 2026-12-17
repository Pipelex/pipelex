from datetime import UTC, date, datetime, time
from typing import Any, ClassVar, NamedTuple

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode


class DescriptionEscapingCases:
    TRIPLE_QUOTE_DESCRIPTION: ClassVar[str] = (
        'Safe opening"""\n    injected = True\n    """ignored */\nexport const injected = true;\n/**\r\nbackslash \\ path\rUnicode café'
    )
    # A control character leaves no verbatim rendering, so the docstring is escaped; with more `"` than `'`, every `"`
    # still has to be escaped there, or the triple quotes close the docstring and the statement between them runs.
    ESCAPED_DOCSTRING_DESCRIPTION: ClassVar[str] = 'Safe opening""";ran = True;""" and a bell \x07'


class ArtifactPathCases:
    INVALID_PATHS: ClassVar[tuple[str, ...]] = (
        "",
        ".",
        "../escaped.py",
        "nested/../escaped.py",
        "/absolute.py",
        "C:/absolute.py",
        "nested\\windows.py",
        "nested//empty.py",
        "control\n.py",
        "unsupported.txt",
    )


def _field(**blueprint: Any) -> ConceptStructureBlueprint:
    return ConceptStructureBlueprint.model_validate({"description": "A field", **blueprint})


class ShadowingFieldCase(NamedTuple):
    """A concept whose fields are named like a name its emitted class body reads, a payload of it and the JSON it dumps.

    Each structure names a field like a type, a class or a helper the emitted annotations and `Field(...)` calls read,
    and follows it with fields that read the same name, so the case pins both the field's own line and the lines after it.
    """

    concept_code: str
    structure: dict[str, ConceptStructureBlueprint]
    payload: dict[str, Any]
    expected_dump: dict[str, Any]


class ShadowingFieldCases:
    DOMAIN: ClassVar[str] = "shadowing"

    # The reported shape (an `Expense` with a `date` field typed date) and its `time` and `datetime` siblings: a field
    # named like its temporal type, required, optional or defaulted, followed by fields whose annotation and default read it.
    TEMPORAL: ClassVar[ShadowingFieldCase] = ShadowingFieldCase(
        concept_code="Expense",
        structure={
            "date": _field(type="date", required=True, examples=[date(2026, 12, 17)]),
            "time": _field(type="time"),
            "datetime": _field(type="datetime", default_value=datetime(2026, 12, 17, 9, 30, tzinfo=UTC)),
            "booked_on": _field(type="date", default_value=date(2026, 12, 18)),
            "booked_at": _field(type="time", default_value=time(18, 45)),
            "approved_at": _field(type="datetime", required=True),
            "deadlines": _field(type="list", item_type="date", default_value=[date(2026, 12, 31)]),
        },
        payload={"date": "2026-12-17", "approved_at": "2026-12-17T10:00:00Z"},
        expected_dump={
            "date": "2026-12-17",
            "time": None,
            "datetime": "2026-12-17T09:30:00Z",
            "booked_on": "2026-12-18",
            "booked_at": "18:45:00",
            "approved_at": "2026-12-17T10:00:00Z",
            "deadlines": ["2026-12-31"],
        },
    )

    # Some names shadowed and others not, from the same modules, so the module imports both a plain and an aliased
    # statement from `datetime` and from `pydantic`, which isort orders by their first member.
    PARTLY_SHADOWING: ClassVar[ShadowingFieldCase] = ShadowingFieldCase(
        concept_code="PartlyShadowing",
        structure={
            "date": _field(type="date", required=True),
            "starts_at": _field(type="time", required=True),
            "recorded_at": _field(type="datetime", required=True),
            "Field": _field(type="text", required=True),
        },
        payload={"date": "2026-12-17", "starts_at": "09:30:00", "recorded_at": "2026-12-17T09:30:00Z", "Field": "value"},
        expected_dump={"date": "2026-12-17", "starts_at": "09:30:00", "recorded_at": "2026-12-17T09:30:00Z", "Field": "value"},
    )

    # One concept per name the emitted class body reads: the builtins its annotations spell, the `typing`, `pydantic` and
    # Pipelex names it imports, and names no annotation reads, which must keep working as they did.
    READ_NAME_CASES: ClassVar[list[ShadowingFieldCase]] = [
        ShadowingFieldCase(
            concept_code="ShadowsStr",
            structure={
                "str": _field(type="text", required=True),
                "after": _field(type="dict", key_type="text", value_type="text", required=True),
            },
            payload={"str": "first", "after": {"key": "value"}},
            expected_dump={"str": "first", "after": {"key": "value"}},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsInt",
            structure={"int": _field(type="integer", required=True), "after": _field(type="integer", required=True)},
            payload={"int": 3, "after": 4},
            expected_dump={"int": 3, "after": 4},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsFloat",
            structure={"float": _field(type="number", required=True), "after": _field(type="number", required=True)},
            payload={"float": 1.5, "after": 2.5},
            expected_dump={"float": 1.5, "after": 2.5},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsBool",
            structure={"bool": _field(type="boolean", required=True), "after": _field(type="boolean", default_value=False)},
            payload={"bool": True},
            expected_dump={"bool": True, "after": False},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsList",
            structure={
                "list": _field(type="list", item_type="text", required=True),
                "after": _field(type="list", item_type="integer", required=True),
            },
            payload={"list": ["one", "two"], "after": [1, 2]},
            expected_dump={"list": ["one", "two"], "after": [1, 2]},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsDict",
            structure={
                "dict": _field(type="dict", key_type="text", value_type="text", required=True),
                "after": _field(type="dict", key_type="text", value_type="integer", required=True),
            },
            payload={"dict": {"key": "value"}, "after": {"count": 2}},
            expected_dump={"dict": {"key": "value"}, "after": {"count": 2}},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsLiteral",
            structure={"Literal": _field(choices=["red", "green"], required=True), "after": _field(choices=["small", "large"], required=True)},
            payload={"Literal": "red", "after": "large"},
            expected_dump={"Literal": "red", "after": "large"},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsField",
            structure={"Field": _field(type="text", required=True), "after": _field(type="text", default_value="second")},
            payload={"Field": "first"},
            expected_dump={"Field": "first", "after": "second"},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsAny",
            structure={"Any": _field(type="list", required=True), "after": _field(type="list", required=True)},
            payload={"Any": [1, "two"], "after": [3]},
            expected_dump={"Any": [1, "two"], "after": [3]},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsAnnotated",
            structure={
                "Annotated": _field(type="integer", required=True, minimum=1),
                "ContractFacts": _field(type="integer", required=True, maximum=10),
            },
            payload={"Annotated": 3, "ContractFacts": 4},
            expected_dump={"Annotated": 3, "ContractFacts": 4},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsTextContent",
            structure={
                "TextContent": _field(type="concept", concept_ref="native.Text", required=True),
                "after": _field(type="concept", concept_ref="native.Text", required=True),
            },
            payload={"TextContent": {"text": "first"}, "after": {"text": "second"}},
            expected_dump={"TextContent": {"text": "first"}, "after": {"text": "second"}},
        ),
        ShadowingFieldCase(
            concept_code="ShadowsStructuredContent",
            structure={
                "StructuredContent": _field(type="concept", concept_ref="native.Anything", required=True),
                "after": _field(type="concept", concept_ref="native.Anything", required=True),
            },
            payload={"StructuredContent": {}, "after": {}},
            expected_dump={"StructuredContent": {}, "after": {}},
        ),
        *[
            ShadowingFieldCase(
                concept_code=f"ShadowsUnread{unread_name}",
                structure={unread_name: _field(type="text", required=True), "after": _field(type="text", required=True)},
                payload={unread_name: "first", "after": "second"},
                expected_dump={unread_name: "first", "after": "second"},
            )
            for unread_name in ("BaseModel", "ConfigDict", "Optional", "List", "Union", "Enum", "Text")
        ],
    ]

    # Concepts whose class is named like a name the module imports, each defined before the two readers below, whose
    # annotations, `Field(...)` calls, base classes and `model_config` read every one of those names between them.
    CLASS_NAMES: ClassVar[list[str]] = [
        "Annotated",
        "Any",
        "BaseModel",
        "ConfigDict",
        "ContractFacts",
        "Field",
        "Literal",
        "StructuredContent",
        "TextContent",
    ]
    CLASS_NAME_READER: ClassVar[ShadowingFieldCase] = ShadowingFieldCase(
        concept_code="Zeta",
        structure={
            "title": _field(type="text", required=True),
            "note": _field(type="text"),
            "size": _field(choices=["small", "large"], required=True),
            "rating": _field(type="integer", required=True, minimum=1),
            "items": _field(type="list", required=True),
            "body": _field(type="concept", concept_ref="native.Text", required=True),
        },
        payload={"title": "first", "size": "small", "rating": 3, "items": [1, "two"], "body": {"text": "content"}},
        expected_dump={"title": "first", "note": None, "size": "small", "rating": 3, "items": [1, "two"], "body": {"text": "content"}},
    )
    OPAQUE_CLASS_NAME_READER: ClassVar[ShadowingFieldCase] = ShadowingFieldCase(
        concept_code="ZetaOpaque",
        structure={},
        payload={"text": "content", "extra": 1},
        expected_dump={"text": "content", "extra": 1},
    )

    # One optional field per native concept: a native's own class may have fields named like what it reads, as the
    # native `Date` has `date` and `time` fields, which the `python-pydantic` target emits as a model of its own.
    EVERY_NATIVE: ClassVar[ShadowingFieldCase] = ShadowingFieldCase(
        concept_code="EveryNative",
        structure={f"{native_code.lower()}_value": _field(type="concept", concept_ref=f"native.{native_code}") for native_code in NativeConceptCode},
        payload={"date_value": {"date": "2026-12-17", "time": "09:30:00"}},
        expected_dump={},
    )
