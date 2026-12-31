from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import UUID1, UUID3, UUID4, UUID5, AnyUrl, BaseModel, ConfigDict, Field, HttpUrl, create_model, field_validator

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of


def _object(**properties: Any) -> dict[str, Any]:
    return {"title": "Refused", "type": "object", "properties": properties}


class _Inner(BaseModel):
    """A nested model with its own description."""

    value: int = Field(ge=0)


class _AllShapes(StructuredContent):
    """Every shape the rebuild supports, in one class.

    The second paragraph keeps its line.
    """

    text: str = Field(description="A text", min_length=1, max_length=40, pattern=r"^\w+$")
    count: int = Field(default=3, gt=0, lt=100, multiple_of=3)
    ratio: float | None = Field(default=None, ge=0, le=1)
    flag: bool = False
    when: date
    at: datetime | None = None
    clock: time | None = None
    link: AnyUrl | None = None
    web: HttpUrl | None = None
    kind: Literal["a", "b"] = "a"
    fixed: Literal["only"] = "only"
    tags: list[str] = Field(default_factory=list, min_length=0, max_length=5)
    unique: set[int] = Field(default_factory=set[int])
    scores: dict[str, float] = Field(default_factory=dict)
    blob: dict[str, Any] | None = None
    anything: Any = None
    inner: _Inner
    inners: list[_Inner] | None = None
    examples_field: str = Field(default="x", examples=["x", "y"])


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


class _Recursive(BaseModel):
    name: str
    parent: "_Recursive | None" = None


class Counter(BaseModel):
    """A nested model whose every field has a default."""

    count: int = 1


class Rank(IntEnum):
    FIRST = 1
    SECOND = 2


def _default_names() -> list[str]:
    return ["ok"]


class AliasedProperties(StructuredContent):
    """Properties no field can be named after, a keyword, names that are no identifier and one led by an underscore."""

    origin: str = Field(alias="from")
    first_name: str = Field(alias="first-name")
    kind: str = Field(alias="@type")
    identifier: str | None = Field(default=None, alias="_id")
    field_0: str = Field(description="A property named as the builder would name an aliased field")


class FactoryDefaults(StructuredContent):
    """Fields with a default factory, which the schema shows as optional with no default."""

    label: str
    counter: Counter = Field(default_factory=Counter)
    names: list[str] = Field(default_factory=_default_names, min_length=1)
    tags: list[str] = Field(default_factory=list)


class Decimals(StructuredContent):
    """Decimals, bare, optional, constrained, in a list and defaulted."""

    amount: Decimal
    maybe: Decimal | None = None
    price: Decimal = Field(default=Decimal("1.50"), max_digits=5, decimal_places=2)
    digits_only: Decimal = Field(default=Decimal(12), max_digits=4)
    places_only: Decimal = Field(default=Decimal("0.125"), decimal_places=3)
    bounded: Decimal = Field(default=Decimal(1), ge=0, lt=Decimal("9.5"), multiple_of=0.5)
    amounts: list[Decimal] = Field(default_factory=empty_list_factory_of(Decimal))


class Formats(StructuredContent):
    """The string formats of a UUID, of bytes and of a duration."""

    identifier: UUID
    payload: bytes
    elapsed: timedelta
    maybe_identifier: UUID | None = None


class Tuples(StructuredContent):
    """Tuples of a fixed length, nested and optional, and one of any length, which pydantic writes as an array."""

    pair: tuple[str, int]
    nested: tuple[int, tuple[str, str]] | None = None
    open_ended: tuple[str, ...] = Field(default=("a",), min_length=1)


class Cat(BaseModel):
    kind: Literal["cat"]
    lives: int


class Dog(BaseModel):
    kind: Literal["dog"]
    name: str


Pet = Annotated[Cat | Dog, Field(discriminator="kind")]


def _no_pets() -> list[Pet]:
    return []


class Pets(StructuredContent):
    """A discriminated union, bare, optional and in a list."""

    pet: Pet
    maybe_pet: Pet | None = None
    pets: list[Pet] = Field(default_factory=_no_pets)


class ModelDefaults(StructuredContent):
    """Defaults the schema writes in their JSON form: a nested model, an enumeration member and a discriminated union's member."""

    counter: Counter = Counter(count=2)
    rank: Rank = Rank.SECOND
    pet: Pet = Cat(kind="cat", lives=9)


class NestedModelDefaults(StructuredContent):
    """A class holding one whose defaults are models and enumeration members."""

    holder: ModelDefaults


class RingStart(BaseModel):
    """One of two classes holding one another, each with a nested model's default."""

    counter: Counter = Counter(count=5)
    after: "RingEnd | None" = None


class RingEnd(BaseModel):
    counter: Counter = Counter(count=6)
    start: RingStart | None = None


RingStart.model_rebuild()


class UnvalidatedDefaults(StructuredContent):
    """Defaults the class never validates: one its own constraint refuses, and `None` on a string a validator fills."""

    count: int = Field(default=-1, ge=0)
    # A default its own type refuses, which is the shape under test.
    name: str = Field(default=None)  # type: ignore[assignment]

    @field_validator("name", mode="before")
    @classmethod
    def _none_is_empty(cls, value: Any) -> Any:
        return "" if value is None else value


class SetDefaults(StructuredContent):
    """Sets with defaults, which the schema writes sorted, in another order than the validated set dumps in."""

    # A default and not a factory, so the schema writes it, which is the shape under test.
    tags: set[str] = Field(default={"zeta", "alpha", "mid", "beta", "q"})
    nums: frozenset[int] = frozenset({30, 1, 200, 7})
    single: set[str] = Field(default={"only"})


class PlainDefaults(StructuredContent):
    """Defaults that validate into equal copies of themselves, so keeping them changes nothing."""

    label: str = "plain"
    count: int = 3
    flag: bool = True
    nothing: str | None = None
    # Defaults and not factories, so the schema writes them, which is the shape under test.
    names: list[str] = Field(default=[])
    scores: dict[str, int] = Field(default={})
    nested: dict[str, list[int]] = Field(default={"a": [1, 2]})


class MoreFormats(StructuredContent):
    """Bytes with a length, and the UUID formats of a version."""

    payload: bytes = Field(min_length=1, max_length=8)
    version_1: UUID1
    version_3: UUID3 | None = None
    version_4: UUID4
    version_5: UUID5


class TwinFormats(StructuredContent):
    """The Python types pydantic writes a text format of the standard for, which rebuild as text that each still accepts."""

    at: datetime
    identifier: UUID
    link: AnyUrl
    web: HttpUrl | None = None


class DeprecatedFields(StructuredContent):
    """Deprecated fields, with a message and without, which the schema writes as `deprecated`."""

    current: str
    legacy: str | None = Field(default=None, deprecated=True)
    older: str = Field(default="kept", deprecated="Use `current` instead")


class TitledTypes(StructuredContent):
    """Titles on types that are no property's: a list's items, a reference and a union."""

    names: list[Annotated[str, Field(title="Name")]]
    counters: list[Annotated[Counter, Field(title="Entry")]] = Field(default_factory=empty_list_factory_of(Counter))
    maybe_numbers: list[Annotated[int | None, Field(title="Maybe")]] | None = None


def _no_kinds() -> dict[Literal["a", "b"], int]:
    return {}


class BoundedDicts(StructuredContent):
    """Dictionaries bounded in their number of keys, and dictionaries keyed by literal strings."""

    scores: dict[str, float] = Field(min_length=1, max_length=3)
    by_kind: dict[Literal["a", "b"], int] = Field(default_factory=_no_kinds)
    only_one: dict[Literal["only"], str] | None = None


def _chain_of_models(*, length: int) -> type[BaseModel]:
    """A chain of distinct classes, each requiring the next, `length` classes past the first."""
    links: list[type[BaseModel]] = [create_model(f"Link{length}", label=(str, ...))]
    for index_link in reversed(range(length)):
        links.append(create_model(f"Link{index_link}", label=(str, ...), next=(links[-1], ...)))
    return links[-1]


def _chain_values(*, length: int) -> dict[str, Any]:
    """The values of a chain of `length` classes past the first, each link labelled with its index."""
    values: dict[str, Any] = {"label": str(length)}
    for index_link in reversed(range(length)):
        values = {"label": str(index_link), "next": values}
    return values


# Deep enough to prove that classes chain well past a handful of levels, and short enough to leave Python's stack
# comfortable headroom on every supported interpreter under a pytest-xdist worker: pydantic recurses through the chain
# when it builds the classes, writes their schema and validates the round trip, at a cost per class that grows with
# the interpreter's frame size, and a chain tuned to one interpreter's budget fails on another. The plain reference is
# the shape whose classes cost Python's stack the least.
MODEL_CHAIN_LENGTH = 24
ModelChain = _chain_of_models(length=MODEL_CHAIN_LENGTH)
MODEL_CHAIN_VALUES = _chain_values(length=MODEL_CHAIN_LENGTH)


# Two definitions titled `Item`, from two modules, which pydantic keys apart in `$defs`.
_ItemOfA = create_model("Item", __module__="module_a", number=(int, ...))
_ItemOfB = create_model("Item", __module__="module_b", text=(str, ...))
SharedTitles = create_model("SharedTitles", first=(_ItemOfA, ...), second=(_ItemOfB, ...))


def _field(**blueprint: Any) -> ConceptStructureBlueprint:
    return ConceptStructureBlueprint.model_validate({"description": "A field", **blueprint})


class ModelWithIndentedDescription(BaseModel):
    # Assigned rather than written as a docstring, which the formatter would reflow.
    __doc__ = "\n    Indented first line.\nThen a line that is not.\n"

    note: str


class SchemaRebuildCases:
    # Shapes outside the subset and names no field can take, each with a fragment its refusal names.
    REFUSED_SCHEMAS: ClassVar[list[tuple[str, dict[str, Any], str]]] = [
        ("unknown root keyword", {**_object(), "x-python-import": {"module": "os", "name": "system"}}, "x-python-import"),
        (
            "code generator extension in a definition",
            {
                **_object(hit={"$ref": "#/$defs/Run"}),
                "$defs": {"Run": {"type": "object", "properties": {}, "x-python-import": {"module": "subprocess", "name": "run"}}},
            },
            "x-python-import",
        ),
        ("code generator extension on a property", _object(x={"type": "integer", "x-python-type": "subprocess.Popen"}), "x-python-type"),
        ("non-local reference", _object(x={"$ref": "https://example.com/schema.json"}), "only a local"),
        ("reference to a nested pointer", _object(x={"$ref": "#/properties/y"}), "only a local"),
        ("dangling reference", _object(x={"$ref": "#/$defs/Missing"}), "does not define"),
        ("inline object", _object(x={"type": "object", "properties": {"y": {"type": "string"}}}), "inline object"),
        ("allOf of two members", _object(x={"allOf": [{"type": "string"}, {"type": "integer"}]}), "allOf of one member"),
        ("oneOf without a discriminator", _object(x={"oneOf": [{"type": "string"}, {"type": "integer"}]}), "only as a discriminated union"),
        (
            "discriminated union of inline members",
            _object(x={"oneOf": [{"type": "string"}], "discriminator": {"propertyName": "kind", "mapping": {"a": "#/$defs/A"}}}),
            "member of a discriminated union is a reference",
        ),
        (
            "discriminator mapping to a definition that is no member",
            {
                **_object(x={"oneOf": [{"$ref": "#/$defs/A"}], "discriminator": {"propertyName": "kind", "mapping": {"a": "#/$defs/B"}}}),
                "$defs": {"A": {"type": "object", "properties": {"kind": {"const": "a", "type": "string"}}}},
            },
            "exactly the members",
        ),
        (
            "discriminator on a keyword property",
            _object(x={"oneOf": [{"$ref": "#/$defs/A"}], "discriminator": {"propertyName": "class", "mapping": {"a": "#/$defs/A"}}}),
            "its own field name",
        ),
        ("discriminator on an anyOf", _object(x={"anyOf": [{"type": "string"}], "discriminator": {"propertyName": "kind"}}), "discriminator"),
        ("unknown string format", _object(x={"type": "string", "format": "phone"}), "format 'phone'"),
        ("unknown type", _object(x={"type": "decimal"}), "type 'decimal'"),
        ("list of types", _object(x={"type": ["string", "null"]}), "type ['string', 'null']"),
        ("tuple without a fixed length", _object(x={"type": "array", "prefixItems": [{"type": "string"}]}), "least and most items"),
        (
            "tuple with a variadic tail",
            _object(x={"type": "array", "prefixItems": [{"type": "string"}], "items": {"type": "integer"}, "minItems": 1}),
            "['items']",
        ),
        ("enumeration of floats", _object(x={"enum": [1.5, 2.5]}), "strings, integers or booleans"),
        ("enumeration whose type is not its values'", _object(x={"enum": ["a"], "type": "integer"}), "declared type"),
        ("typed extra properties on an object", {**_object(), "additionalProperties": {"type": "string"}}, "never typed"),
        ("constrained dictionary keys", _object(x={"type": "object", "propertyNames": {"pattern": "^a"}}), "enumeration of strings"),
        ("dictionary keyed by integers", _object(x={"type": "object", "propertyNames": {"enum": [1, 2]}}), "enumeration of strings"),
        (
            "dictionary keyed by an enumeration class",
            {**_object(x={"type": "object", "propertyNames": {"$ref": "#/$defs/Kind"}}), "$defs": {"Kind": {"enum": ["a"], "type": "string"}}},
            "enumeration of strings",
        ),
        ("dictionary with a negative key count", _object(x={"type": "object", "minProperties": -1}), "a length is a count"),
        ("deprecation that is not true", _object(x={"type": "string", "deprecated": "soon"}), "deprecated as `true`"),
        ("schema extension on a property", _object(x={"type": "string", "x-unit": "cm"}), "x-unit"),
        ("secret string", _object(x={"type": "string", "format": "password", "writeOnly": True}), "writeOnly"),
        ("secret string without its write-only flag", _object(x={"type": "string", "format": "password"}), "format 'password'"),
        ("path", _object(x={"type": "string", "format": "path"}), "format 'path'"),
        ("IP address", _object(x={"type": "string", "format": "ipvanyaddress"}), "format 'ipvanyaddress'"),
        ("JSON string", _object(x={"type": "string", "contentMediaType": "application/json", "contentSchema": {}}), "contentMediaType"),
        ("binary with a pattern", _object(x={"type": "string", "format": "binary", "pattern": "^a"}), "pattern"),
        ("title that is not a string", _object(x={"type": "array", "items": {"type": "string", "title": 1}}), "the title is not a string"),
        ("constraint on a boolean", _object(x={"type": "boolean", "minimum": 1}), "minimum"),
        ("bound that is not a number", _object(x={"type": "integer", "minimum": "1"}), "a bound is a number"),
        ("pattern that does not compile", _object(x={"type": "string", "pattern": "("}), "did not build into a class"),
        (
            "pattern beside a format that does not compile",
            _object(x={"type": "string", "format": "uri", "pattern": "("}),
            "did not build into a class",
        ),
        ("pattern that is not a string", _object(x={"type": "string", "pattern": 1}), "a pattern is a string"),
        ("format that is not a string", _object(x={"type": "string", "format": ["uri"]}), "a format is a string"),
        ("examples on a type that are no list", _object(x={"anyOf": [{"type": "string", "examples": "a"}, {"type": "null"}]}), "examples are a list"),
        (
            "definition that is not an object",
            {**_object(x={"$ref": "#/$defs/Str"}), "$defs": {"Str": {"type": "string"}}},
            "object or an enumeration",
        ),
        ("required name that is no property", {**_object(), "required": ["ghost"]}, "required names"),
        ("root that is no object", {"title": "Refused", "type": "string"}, "object or an enumeration"),
        ("field name of a pydantic method", _object(model_json_schema={"type": "string"}), "shadow a method"),
        ("field name of pydantic's config", _object(model_config={"type": "string"}), "shadow a method"),
    ]

    # Classes whose schema the rebuild must reproduce exactly, beside the native content classes.
    MODEL_CLASSES: ClassVar[list[type[BaseModel]]] = [
        _AllShapes,
        _Inner,
        _Open,
        _Closed,
        _Recursive,
        AliasedProperties,
        FactoryDefaults,
        Decimals,
        Formats,
        Tuples,
        Pets,
        ModelDefaults,
        NestedModelDefaults,
        RingEnd,
        UnvalidatedDefaults,
        SetDefaults,
        PlainDefaults,
        MoreFormats,
        TwinFormats,
        DeprecatedFields,
        TitledTypes,
        BoundedDicts,
        ModelChain,
        SharedTitles,
        ModelWithIndentedDescription,
    ]

    # Classes and values valid for them, which must survive the boundary's rebuild, by-alias dump and validation.
    ROUND_TRIP_CASES: ClassVar[list[tuple[type[BaseModel], dict[str, Any]]]] = [
        (AliasedProperties, {"from": "Paris", "first-name": "Ada", "@type": "Person", "_id": "p-1", "field_0": "kept"}),
        (AliasedProperties, {"from": "Paris", "first-name": "Ada", "@type": "Person", "field_0": "kept"}),
        (FactoryDefaults, {"label": "only the required field"}),
        (FactoryDefaults, {"label": "every field", "counter": {"count": 7}, "names": ["a", "b"], "tags": ["t"]}),
        (Decimals, {"amount": "12.345"}),
        (
            Decimals,
            {"amount": 3, "maybe": "0.1", "price": "999.99", "digits_only": "1234", "places_only": "1.5", "bounded": 9, "amounts": ["1", 2.5]},
        ),
        (Formats, {"identifier": "12345678-1234-5678-1234-567812345678", "payload": "bytes", "elapsed": "PT1H30M"}),
        (Tuples, {"pair": ["a", 1], "nested": [1, ["b", "c"]], "open_ended": ["x", "y"]}),
        (Tuples, {"pair": ["a", 1]}),
        (Pets, {"pet": {"kind": "cat", "lives": 9}, "maybe_pet": {"kind": "dog", "name": "Rex"}, "pets": [{"kind": "dog", "name": "Fido"}]}),
        (Pets, {"pet": {"kind": "dog", "name": "Rex"}}),
        (ModelDefaults, {}),
        (ModelDefaults, {"counter": {"count": 3}, "rank": 1, "pet": {"kind": "dog", "name": "Rex"}}),
        (NestedModelDefaults, {"holder": {}}),
        (RingEnd, {"start": {"after": {"start": {"after": {}}}}}),
        (UnvalidatedDefaults, {"count": 3, "name": "named"}),
        (SetDefaults, {}),
        (SetDefaults, {"tags": ["b", "a"], "nums": [2, 1], "single": []}),
        (PlainDefaults, {}),
        (
            MoreFormats,
            {
                "payload": "bytes",
                "version_1": "15510910-e41c-11f1-8001-000000000001",
                "version_3": "6fa459ea-ee8a-3ca4-894e-db77e160355e",
                "version_4": "12345678-1234-4678-9234-567812345678",
                "version_5": "886313e1-3b8a-5372-9b90-0c9aee199e5d",
            },
        ),
        (TwinFormats, {"at": "2026-01-01T09:00:00+02:00", "identifier": "12345678-1234-5678-1234-567812345678", "link": "https://example.com/a"}),
        # A date-time with no offset and a UUID with no hyphens break the standard's formats, and `datetime` and `UUID` accept them.
        (
            TwinFormats,
            {
                "at": "2026-01-01T09:00:00",
                "identifier": "12345678123456781234567812345678",
                "link": "https://example.com",
                "web": "https://example.com",
            },
        ),
        (DeprecatedFields, {"current": "now", "legacy": "then", "older": "before"}),
        (DeprecatedFields, {"current": "now"}),
        (TitledTypes, {"names": ["a"], "counters": [{"count": 4}], "maybe_numbers": [1, None]}),
        (BoundedDicts, {"scores": {"x": 1.5}, "by_kind": {"a": 1, "b": 2}, "only_one": {"only": "one"}}),
        (BoundedDicts, {"scores": {"x": 1.5, "y": 2}}),
        (ModelChain, MODEL_CHAIN_VALUES),
    ]

    # Concept structures as a method declares them, built into their classes by the concept factory.
    STRUCTURE_BLUEPRINTS: ClassVar[list[tuple[str, ConceptBlueprint]]] = [
        (
            "Invoice",
            ConceptBlueprint(
                description="An invoice\n    with an indented second line",
                structure={
                    "number": _field(type="text", required=True),
                    "total": _field(type="number", required=True),
                    "lines": _field(type="integer", default_value=1),
                    "paid": _field(type="boolean", default_value=False),
                    "issued": _field(type="date"),
                    "sent_at": _field(type="datetime"),
                    "cutoff": _field(type="time"),
                    "status": _field(type="text", choices=["draft", "sent", "paid"], required=True),
                    "notes": _field(type="list", item_type="text"),
                    "amounts": _field(type="dict", key_type="text", value_type="number"),
                    "metadata": _field(type="dict", key_type="text", value_type="Any"),
                    "logo": _field(type="concept", concept_ref="native.Image"),
                    "attachments": _field(type="list", item_type="concept", item_concept_ref="native.Document"),
                    "summary": "A plain text field described in one string",
                },
            ),
        ),
        (
            "Shadowing",
            ConceptBlueprint(
                description="Field names that shadow pydantic v1 methods",
                structure={
                    "copy": _field(type="text", required=True),
                    "dict": _field(type="list", item_type="integer"),
                    "json": _field(type="text"),
                    "schema": _field(type="text", default_value="kept"),
                    "model_year": _field(type="integer"),
                },
            ),
        ),
        (
            "Contact",
            ConceptBlueprint(
                description="Text fields stating each format of the standard, and patterns pydantic's own engine cannot read",
                structure={
                    "email": _field(type="text", format="email", required=True),
                    "site": _field(type="text", format="uri", required=True),
                    "short_site": _field(type="text", format="uri", min_length=1, max_length=40),
                    "seen_at": _field(type="text", format="date-time"),
                    "identifier": _field(type="text", format="uuid"),
                    "host": _field(type="text", format="hostname"),
                    "address_v4": _field(type="text", format="ipv4"),
                    "address_v6": _field(type="text", format="ipv6"),
                    "work_email": _field(type="text", format="email", pattern=r"@example\.com$"),
                    "code": _field(type="text", pattern=r"^(?!x)[a-z]+$", max_length=8),
                    "pair": _field(type="text", pattern=r"^(\w)\1$"),
                },
            ),
        ),
        (
            "Sampled",
            ConceptBlueprint(
                description="Fields that may hold nothing, with examples, which the schema writes on the arm that holds a value",
                structure={
                    "label": _field(type="text", examples=["Market day"]),
                    "count": _field(type="integer", minimum=0, examples=[3]),
                    "ratio": _field(type="number", examples=[0.5]),
                    "when": _field(type="date", examples=[date(2026, 7, 7)]),
                    "site": _field(type="text", format="uri", examples=["https://mthds.org/"]),
                },
            ),
        ),
        ("Refined", ConceptBlueprint(description="A refinement of a native concept", refines="native.Image")),
        ("Described", ConceptBlueprint(description="A concept described only")),
    ]
