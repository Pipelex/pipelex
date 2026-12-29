"""Rebuild a Pydantic class from the JSON schema of one, with `pydantic.create_model` and nothing else.

A structured-generation leaf hands the provider a class. In-process the caller's own class travels down beside the
assignment (see `object_class_resolution.resolve_object_class`) and this module is never reached. A worker that
received a serialized `ObjectAssignment` or `SearchObjectAssignment` holds only the class's JSON schema, so it rebuilds
the class here, and the rebuilt class's `model_json_schema()` is the schema it was rebuilt from: the provider is
constrained by the caller's schema, `Literal` fields hold their value, and constraints survive. An object of the rebuilt
class is dumped by alias and validated into the caller's class on the way back, so every object valid for the caller's
class survives that round trip.

The schema always comes from a pipelex class's own `model_json_schema()`, so the builder accepts exactly the subset
pydantic emits for the classes pipelex builds and ships:

- objects with `properties`, `required`, `title`, `description` and `additionalProperties` (`true` is `extra="allow"`,
  `false` is `extra="forbid"`), and, on a property, an object whose `additionalProperties` is a schema or `true`, which
  is a `dict` field, its `minProperties` and `maxProperties` as its least and most keys, and its `propertyNames`, when
  they are a string `enum` or `const`, as `Literal` keys;
- `$defs` with local `#/$defs/…` references, a root that is only a `$ref` included, and recursion through forward
  references resolved by one `model_rebuild` over the built classes; a definition is an object or an enumeration, and
  its class is named after its `$defs` key, its title set apart, so two definitions sharing a title keep their keys;
- `anyOf` as a union, `null` included, a single-member `allOf` as its member, and a `oneOf` of references with its
  `discriminator` as a discriminated union;
- an inline string, integer or boolean `enum` or `const` as a `Literal`, and an enumeration in `$defs` as an `Enum`
  class of that name whose members are its values;
- `string` (with the formats `date`, `time`, `duration`, `uuid1`, `uuid3`, `uuid4`, `uuid5` and `binary`, with its
  length, as their Python types), `integer`, `number`, `boolean` and `null`;
- a text stating a `pattern` or one of the standard's text formats (`email`, `uri`, `date-time`, `uuid`, `hostname`,
  `ipv4`, `ipv6`), rebuilt as the projection builds a text field stating them (`constrained_annotation`): a `str`, kept
  as written, its lengths pydantic's, its pattern and format asserted by a validator with the standard's judgment and
  restated in the schema, and its facts in its metadata for the dry run's mock factory. pydantic writes the same schema
  for `datetime`, `UUID`, `AnyUrl` and `HttpUrl`, so a value one of those accepts is kept too, and the caller's class
  decides on the way back. No format needs `email-validator`;
- the pair pydantic writes for a `Decimal`, a number or a string of digits, as a `Decimal`, with its `max_digits`,
  `decimal_places` and bounds;
- arrays, with `uniqueItems` as a set, and `prefixItems` of a fixed length as a tuple;
- on a property, `title`, `description`, `examples`, `default`, `deprecated` and the dry-run mock factory's
  `mock_format` hint, and a `title` or `examples` on any other type, such as a list's item type or the arm of a field
  that may hold nothing;
- the constraints `exclusiveMinimum`, `minimum`, `exclusiveMaximum`, `maximum`, `multipleOf`,
  `minLength`, `maxLength`, `minItems` and `maxItems` as the matching `Field` arguments, wherever a type sits.

A property whose name cannot be a field name, a Python keyword, a name that is no identifier or one led by an
underscore, is a field the builder names itself, `field_<n>`, under the property's name as its alias. A property the
schema shows as optional with no default had a default factory, which the schema does not describe: its field is left
out of every dump while the input leaves it out, so the caller's class runs its own factory on the way back. A default
the schema writes is validated into its field's type once every class is built, so a nested model's default holds the
rebuilt model, an enumeration's its member and a set's, which the schema writes sorted, a set; a default its own
field refuses is kept as the schema writes it, since the caller's class never validates its defaults either and
accepts an input that leaves the field out.

Anything else is refused with `UnsupportedSchemaError` naming where the schema left the subset: a shape outside it is a
pipelex defect to fix here, never a method author's. The builder carries its own guards, because the schema may cross
a process boundary: a cap on the number of nodes and on the nesting depth, checked before anything is built, and a cap
on how many definitions references chain into one another, which bounds the builder's own recursion, and a
`RecursionError` raised while building, by pydantic's recursion through the classes before that cap is met, refused as
a schema nesting too deep to rebuild; a property must not shadow pydantic's `model_…` API; types come from a fixed table and from the classes the
builder itself made from the schema's `$defs`, never from a module, an attribute or the class registry a title names,
so every class returned is a new one; and a forward reference is an alias the builder chose, never a name the schema
spelled, so no text of the schema is ever evaluated.
"""

import hashlib
import json
import keyword
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from inspect import cleandoc
from types import GenericAlias
from typing import Annotated, Any, ClassVar, ForwardRef, Literal, Union, cast
from uuid import UUID
from weakref import WeakValueDictionary

from pydantic import (
    UUID1,
    UUID3,
    UUID4,
    UUID5,
    AfterValidator,
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    PydanticUserError,
    TypeAdapter,
    ValidationError,
    create_model,
)
from pydantic.fields import FieldInfo
from pydantic_core import SchemaError

from pipelex.cogt.content_generation.exceptions import UnsupportedSchemaError
from pipelex.core.concepts.contract_fact_projection import ContractFactsMetadata
from pipelex.language.contract_facts import (
    ContractFactKey,
    PatternSearchBudget,
    ValueFormat,
    charging_pattern_searches_to,
    find_constraint_break,
    pattern_compile_error,
    shown_value,
    text_matches_format,
)

_LOCAL_REF_PREFIX = "#/$defs/"
# A forward reference the builder writes for a cycle: underscore-led, so no field name can shadow it.
_FORWARD_REF_PREFIX = "_schema_ref_"
# The name of a field whose property cannot be one, numbered until it names no property of its object.
_ALIASED_FIELD_PREFIX = "field_"

_MODEL_KEYS = frozenset({"type", "properties", "required", "title", "description", "additionalProperties"})
_ENUM_DEF_KEYS = frozenset({"enum", "type", "title", "description"})
_PROPERTY_KEYS = frozenset({"title", "description", "default", "examples", "mock_format", "deprecated"})
_STRING_KEYS = frozenset({"type", "format", "minLength", "maxLength", "pattern"})
_BINARY_KEYS = frozenset({"type", "format", "minLength", "maxLength"})
_NUMBER_KEYS = frozenset({"type", "exclusiveMinimum", "minimum", "exclusiveMaximum", "maximum", "multipleOf"})
_ARRAY_KEYS = frozenset({"type", "items", "uniqueItems", "minItems", "maxItems"})
_TUPLE_KEYS = frozenset({"type", "prefixItems", "minItems", "maxItems"})
_DICT_KEYS = frozenset({"type", "additionalProperties", "propertyNames", "minProperties", "maxProperties"})
_LITERAL_KEYS = frozenset({"type"})
_DISCRIMINATED_UNION_KEYS = frozenset({"oneOf", "discriminator"})
_DISCRIMINATOR_KEYS = frozenset({"propertyName", "mapping"})

# The string formats that are no text format of the standard, each the Python type pydantic writes it for.
_FORMAT_TYPES: dict[str, Any] = {
    "date": date,
    "time": time,
    "duration": timedelta,
    "uuid1": UUID1,
    "uuid3": UUID3,
    "uuid4": UUID4,
    "uuid5": UUID5,
}
# The standard's text formats (`ValueFormat`), each of which rebuilds as a text, kept as written.
_TEXT_FORMATS = frozenset(ValueFormat)
# A text format pydantic also writes for a Python type, `datetime`, `UUID`, `AnyUrl` and `HttpUrl`, which accepts values
# the standard's judgment refuses, such as a date-time with no offset. The schema cannot tell which class it came from, so
# a value either accepts is kept: the caller's class validates it on the way back and decides.
_FORMAT_TWINS: dict[ValueFormat, TypeAdapter[Any]] = {
    ValueFormat.DATE_TIME: TypeAdapter(datetime),
    ValueFormat.UUID: TypeAdapter(UUID),
    ValueFormat.URI: TypeAdapter(AnyUrl),
}
_LITERAL_VALUE_TYPES: dict[type[Any], str] = {str: "string", int: "integer", bool: "boolean"}
_NUMERIC_CONSTRAINTS = {"exclusiveMinimum": "gt", "minimum": "ge", "exclusiveMaximum": "lt", "maximum": "le", "multipleOf": "multiple_of"}
_LENGTH_CONSTRAINTS = {"minLength": "min_length", "maxLength": "max_length"}
_LENGTH_FACT_KEYS = {"minLength": ContractFactKey.MIN_LENGTH, "maxLength": ContractFactKey.MAX_LENGTH}
_ITEM_CONSTRAINTS = {"minItems": "min_length", "maxItems": "max_length"}
_PROPERTY_COUNT_CONSTRAINTS = {"minProperties": "min_length", "maxProperties": "max_length"}

# The upper bounds of the repetitions in a `Decimal`'s pattern, from which its `max_digits` and `decimal_places` are read.
_DECIMAL_PATTERN_BOUNDS = re.compile(r"\{\d+,(\d+)\}")

# pydantic's own API on every model, which a field must not shadow: the builder calls `model_rebuild`, and every reader
# of a rebuilt class calls `model_json_schema`, `model_validate` or `model_dump`. pydantic v1's deprecated methods
# (`copy`, `dict`, `json`, `schema`, `validate` and the like) are not in it: a concept structure may name a field so, and
# pydantic lets a field shadow them, so the class rebuilt from that concept's schema has the field too.
_PYDANTIC_API_NAMES = frozenset(name for name in dir(BaseModel) if name.startswith("model_"))


class _Omission(Enum):
    """The value of a field the input left out, which the schema shows as optional with no default.

    The caller's class gave the field a default factory, which its schema cannot describe, so the rebuilt field holds
    this marker and every dump leaves the field out: the caller's class then runs its own factory on the way back. An
    `Enum` member, so a copy, deep or not, and a pickle all keep it the one marker.
    """

    OMITTED = "omitted"


def _omitted() -> _Omission:
    return _Omission.OMITTED


def _is_omitted(  # kw-only: ignore — pydantic calls a field's `exclude_if` with the value, positionally
    value: Any,
) -> bool:
    return isinstance(value, _Omission)


def _validated_type(*, field_info: FieldInfo) -> Any:
    """The type a field validates its values into: its annotation with the constraints and the discriminator pydantic set apart."""
    metadata: list[Any] = list(field_info.metadata)
    if field_info.discriminator is not None:
        metadata.append(Field(discriminator=field_info.discriminator))
    if not metadata:
        return field_info.annotation
    return Annotated[field_info.annotation, *metadata]


def _schema_default(*, default: Any) -> Any:
    """The default as pydantic writes it into a JSON schema, a set's members sorted, through pydantic's own encoding.

    A field annotated `Any` writes nothing of its own beside its default, so its schema is the encoded default alone.
    """
    return TypeAdapter(Annotated[Any, Field(default=default)]).json_schema()["default"]


def _is_equal_copy(*, value: Any, raw: Any) -> bool:
    """Whether a validated default is the raw JSON value again, of the same types throughout, so keeping it changes nothing.

    A model, an enumeration member, a set, a tuple or a `Decimal` validated from a JSON value is of another type than
    that value, even where it compares equal to it, as a `StrEnum` member does to its string.
    """
    if type(value) is not type(raw):
        return False
    if isinstance(raw, dict):
        raw_dict = cast("dict[Any, Any]", raw)
        value_dict = cast("dict[Any, Any]", value)
        return value_dict.keys() == raw_dict.keys() and all(_is_equal_copy(value=value_dict[key], raw=raw_dict[key]) for key in raw_dict)
    if isinstance(raw, list):
        raw_list = cast("list[Any]", raw)
        value_list = cast("list[Any]", value)
        return len(value_list) == len(raw_list) and all(
            _is_equal_copy(value=value_item, raw=raw_item) for value_item, raw_item in zip(value_list, raw_list, strict=True)
        )
    return bool(value == raw)


def _doc_reading_back_as(*, description: str) -> str:
    """The `__doc__` whose `inspect.cleandoc` is `description`, which pydantic writes as the schema's description.

    A description pydantic wrote came out of `cleandoc` already, so it reads back unchanged unless its first line is
    indented or the lines after the first share an indentation, which `cleandoc` would strip. Set between line breaks,
    it leaves `cleandoc` no first line to treat apart and no indentation the lines share, so it reads back as it is.

    This is `class_doc_value` of `pipelex.tools.misc.python_literals` without its normalization: that one renders
    authored text, whose trailing spaces a docstring loses, while this one restores a description pydantic already
    wrote, which has to come back byte for byte.
    """
    if cleandoc(description) == description:
        return description
    return f"\n{description}\n"


def _decimal_pattern(*, max_digits: int | None, decimal_places: int | None) -> str:
    """The pattern pydantic writes for the string form of a `Decimal`, as `GenerateJsonSchema.decimal_schema` writes it."""
    pattern = r"^(?!^[-+.]*$)[+-]?0*"
    if max_digits is not None and decimal_places is not None:
        integer_places = max(0, max_digits - decimal_places)
        return pattern + rf"(?:\d{{0,{integer_places}}}|(?=[\d.]{{1,{max_digits + 1}}}0*$)\d{{0,{integer_places}}}\.\d{{0,{decimal_places}}}0*$)"
    if max_digits is not None:
        return pattern + rf"(?:\d{{0,{max_digits}}}|(?=[\d.]{{1,{max_digits + 1}}}0*$)\d*\.\d*0*$)"
    if decimal_places is not None:
        return pattern + rf"\d*\.?\d{{0,{decimal_places}}}0*$"
    return pattern + r"\d*\.?\d*$"


def _decimal_digits(*, pattern: str) -> tuple[int | None, int | None] | None:
    """The `max_digits` and `decimal_places` of the `Decimal` whose pattern `pattern` is, or None for any other pattern.

    The candidate is read from the pattern's repetition bounds, and kept only when it writes the very same pattern.
    """
    bounds = [int(bound) for bound in _DECIMAL_PATTERN_BOUNDS.findall(pattern)]
    candidate: tuple[int | None, int | None]
    match bounds:
        case []:
            candidate = (None, None)
        case [decimal_places]:
            candidate = (None, decimal_places)
        case [max_digits, _]:
            candidate = (max_digits, None)
        case [_, max_digits_plus_one, _, decimal_places]:
            candidate = (max_digits_plus_one - 1, decimal_places)
        case _:
            return None
    if _decimal_pattern(max_digits=candidate[0], decimal_places=candidate[1]) != pattern:
        return None
    return candidate


def _refuse_unknown_keys(*, node: dict[str, Any], allowed: frozenset[str], path: str) -> None:
    unknown = sorted(key for key in node if key not in allowed)
    if unknown:
        msg = f"The schema at '{path}' carries {unknown}, which a class rebuilt from a schema does not support."
        raise UnsupportedSchemaError(msg)


def _refuse(*, path: str, reason: str) -> UnsupportedSchemaError:
    return UnsupportedSchemaError(f"The schema at '{path}' cannot be rebuilt into a class: {reason}.")


def _is_plain_field_name(*, name: str) -> bool:
    """Whether a property can name its field itself: an identifier that is no keyword and is not led by an underscore."""
    return name.isidentifier() and not keyword.iskeyword(name) and not name.startswith("_")


def _is_number(*, value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_count(*, value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _text_assertion(*, pattern: str | None, text_format: ValueFormat | None) -> Callable[[str], str]:
    """The validator of a rebuilt text: its pattern, then its format, or the format's twin type (`_FORMAT_TWINS`)."""

    def assert_text(  # kw-only: ignore (pydantic calls an AfterValidator positionally)
        value: str,
    ) -> str:
        if pattern is not None:
            found = find_constraint_break(value=value, facts={ContractFactKey.PATTERN: pattern}, pattern_budget=None)
            if found is not None:
                raise ValueError(found.message) from found.work_refusal
        if (
            text_format is not None
            and not text_matches_format(text=value, text_format=text_format)
            and not _twin_accepts(text_format=text_format, value=value)
        ):
            message = f"{shown_value(value=value)} is not well-formed as {text_format}"
            raise ValueError(message)
        return value

    return assert_text


def _twin_accepts(*, text_format: ValueFormat, value: str) -> bool:
    twin = _FORMAT_TWINS.get(text_format)
    if twin is None:
        return False
    try:
        twin.validate_python(value)
    except ValidationError:
        return False
    return True


class _SchemaModelBuilder:
    """One rebuild of one schema: the classes made from its `$defs`, and the forward references of its cycles."""

    MAX_NODES: ClassVar[int] = 10_000
    MAX_DEPTH: ClassVar[int] = 100
    # The size check bounds how deep the schema nests in itself; references can still chain definitions deeper, and
    # this cap bounds how deep they take the builder's own recursion. It does not keep pydantic within Python's: pydantic
    # recurses through a chain of classes when it builds them and when it writes their schema, at a cost per class that
    # depends on the interpreter and on the stack already in use, and it may run out before the cap is met. The cap is
    # left above that point rather than tuned to one interpreter's stack: pydantic runs out the same way writing the
    # caller's own class's schema, so a chain that long never comes from a pipelex class, and the `RecursionError`
    # backstop in `SchemaToModelFactory._build` refuses whatever pydantic cannot build below the cap.
    MAX_DEFINITION_CHAIN: ClassVar[int] = 100

    def __init__(self, *, schema: dict[str, Any]) -> None:
        defs = schema.get("$defs", {})
        if not isinstance(defs, dict):
            raise _refuse(path="#/$defs", reason="it is not an object")
        self._schema = schema
        self._defs = cast("dict[str, Any]", defs)
        self._built: dict[str, Any] = {}
        self._forward_refs: dict[str, str] = {}
        self._in_progress: set[str] = set()
        self._namespace: dict[str, Any] = {}
        self._models: list[type[BaseModel]] = []
        # The fields whose property carries a default, by the class that holds them, validated once every class is built.
        self._defaulted_fields: list[tuple[type[BaseModel], str]] = []

    @classmethod
    def check_size(cls, *, schema: Any) -> None:
        """Refuse a schema past the node cap or the depth cap, walking it without recursion before anything reads it."""
        stack: list[tuple[Any, int]] = [(schema, 1)]
        node_count = 0
        while stack:
            node, depth = stack.pop()
            node_count += 1
            if node_count > cls.MAX_NODES:
                msg = f"The schema holds more than {cls.MAX_NODES} nodes, the most a class rebuilt from a schema may hold."
                raise UnsupportedSchemaError(msg)
            if depth > cls.MAX_DEPTH:
                raise cls.too_deep()
            if isinstance(node, dict):
                stack.extend((child, depth + 1) for child in cast("dict[str, Any]", node).values())
            elif isinstance(node, list):
                stack.extend((child, depth + 1) for child in cast("list[Any]", node))

    @classmethod
    def too_deep(cls) -> UnsupportedSchemaError:
        return UnsupportedSchemaError(f"The schema nests deeper than {cls.MAX_DEPTH} levels, the most a class rebuilt from a schema may nest.")

    @classmethod
    def too_long_a_chain(cls, *, path: str) -> UnsupportedSchemaError:
        return _refuse(path=path, reason=f"its references chain deeper than {cls.MAX_DEFINITION_CHAIN} definitions")

    @staticmethod
    def too_deep_to_generate() -> UnsupportedSchemaError:
        msg = "The schema nests too deep for its class to be rebuilt within Python's recursion limit."
        return UnsupportedSchemaError(msg)

    def build(self, *, class_name: str) -> type[BaseModel]:
        """Build the schema's class, named `class_name` when its root carries no title."""
        schema = self._schema
        root: type[BaseModel]
        if "$ref" in schema:
            _refuse_unknown_keys(node=schema, allowed=frozenset({"$ref", "$defs"}), path="#")
            referenced = self._reference(ref=schema["$ref"], path="#/$ref")
            if not (isinstance(referenced, type) and issubclass(referenced, BaseModel)):
                raise _refuse(path="#/$ref", reason="the root references no object")
            root = referenced
        else:
            title = schema.get("title")
            root_name = title if isinstance(title, str) and title else class_name
            root = self._model(node=schema, class_name=root_name, path="#", allowed_keys=_MODEL_KEYS | {"$defs"})
        self._rebuild(models=[model for model in self._models if not model.__pydantic_complete__], force=False)
        if self._validate_defaults():
            # A class's validator embeds those of the classes its fields hold, cycles included, and pydantic reuses each
            # class's cached core schema when it builds another: every cache is dropped first, so that each class is built
            # afresh from fields holding the validated defaults, and none embeds a class's validator from before.
            for model in self._models:
                if "__pydantic_core_schema__" in model.__dict__:
                    del model.__pydantic_core_schema__
            self._rebuild(models=self._models, force=True)
        return root

    def _rebuild(self, *, models: list[type[BaseModel]], force: bool) -> None:
        for model in models:
            try:
                model.model_rebuild(force=force, _types_namespace=self._namespace)
            except (PydanticUserError, SchemaError) as exc:
                msg = f"The class '{model.__name__}' rebuilt from the schema did not resolve its references: {exc}"
                raise UnsupportedSchemaError(msg) from exc

    def _validate_defaults(self) -> bool:
        """Validate each default the schema writes, in its JSON form, into its field's type, where it holds; whether any did.

        The caller's class never validates its defaults, so a default its own field refuses, such as `-1` under `ge=0`,
        or `None` on a string a `mode="before"` validator of the caller fills, stays as the schema writes it, and an
        input that leaves the field out is accepted as the caller's class accepts it. A default that validates holds
        the rebuilt model, enumeration member or set, not the raw value, and is kept only when pydantic writes it into
        a schema as the raw value, so the rebuilt class's schema writes the very same default. A validated default that
        is only an equal copy of the raw value changes nothing and is not kept, so a class whose defaults are all plain
        values is not built twice.

        The pattern searches the defaults ask for share one budget, as those of an output do, and a default repeated on
        several fields is searched once. The objects and lists come first, then each default by its class and field, so
        that the order in which a schema writes its fields decides nothing. Once the budget is spent, a text left unchecked
        stays as written, as a checked one would, while an object or a list refuses the schema: kept as written, it would
        hold raw values where the class holds models.

        Raises:
            UnsupportedSchemaError: The spent budget stopped a search in a default holding an object or a list.
        """
        budget = PatternSearchBudget.for_output()
        is_any_validated = False

        # The objects and lists first, then by class and field.
        checked_fields = sorted(
            self._defaulted_fields,
            key=lambda defaulted: (
                not isinstance(defaulted[0].model_fields[defaulted[1]].default, (dict, list)),
                defaulted[0].__name__,
                defaulted[1],
            ),
        )
        for model, field_name in checked_fields:
            field_info = model.model_fields[field_name]
            raw_default = field_info.default
            adapter: TypeAdapter[Any] = TypeAdapter(_validated_type(field_info=field_info))
            try:
                with charging_pattern_searches_to(budget=budget):
                    validated_default = adapter.validate_python(raw_default)
            except ValidationError as exc:
                is_stopped = budget.is_spent and any(budget.holder in error["msg"] for error in exc.errors())
                if is_stopped and isinstance(raw_default, (dict, list)):
                    msg = f"The default of '{field_name}', in the class '{model.__name__}' rebuilt from the schema, could not be checked: {exc}"
                    raise UnsupportedSchemaError(msg) from exc
                continue
            if _is_equal_copy(value=validated_default, raw=raw_default) or _schema_default(default=validated_default) != raw_default:
                continue
            field_info.default = validated_default
            is_any_validated = True
        return is_any_validated

    def _model(self, *, node: Any, class_name: str, path: str, allowed_keys: frozenset[str] = _MODEL_KEYS) -> type[BaseModel]:
        """Build the class of an object, named `class_name`, its schema's title set through its config."""
        if not isinstance(node, dict):
            raise _refuse(path=path, reason="it is not an object")
        model_node = cast("dict[str, Any]", node)
        _refuse_unknown_keys(node=model_node, allowed=allowed_keys, path=path)
        if model_node.get("type") != "object":
            raise _refuse(path=path, reason="a definition is an object or an enumeration")
        title = model_node.get("title")
        description = model_node.get("description")
        properties = model_node.get("properties", {})
        required = model_node.get("required", [])
        if title is not None and (not isinstance(title, str) or not title):
            raise _refuse(path=f"{path}/title", reason="the title is not a string")
        if description is not None and not isinstance(description, str):
            raise _refuse(path=f"{path}/description", reason="the description is not a string")
        if not isinstance(properties, dict):
            raise _refuse(path=f"{path}/properties", reason="the properties are not an object")
        properties = cast("dict[str, Any]", properties)
        if not isinstance(required, list) or any(name not in properties for name in cast("list[Any]", required)):
            raise _refuse(path=f"{path}/required", reason="the required names are not a list of its properties")
        required_names = set(cast("list[str]", required))

        config = ConfigDict()
        if title is not None:
            config["title"] = title
        match model_node.get("additionalProperties"):
            case None:
                pass
            case True:
                config["extra"] = "allow"
            case False:
                config["extra"] = "forbid"
            case _:
                raise _refuse(path=f"{path}/additionalProperties", reason="an object's extra properties are allowed or forbidden, never typed")

        field_names = self._field_names(properties=properties, path=path)
        fields: dict[str, Any] = {}
        for property_name, field_name in field_names.items():
            fields[field_name] = self._field(
                node=properties[property_name],
                is_required=property_name in required_names,
                alias=None if field_name == property_name else property_name,
                path=f"{path}/properties/{property_name}",
            )

        try:
            model = create_model(
                class_name,
                __config__=config,
                __doc__=_doc_reading_back_as(description=description) if description else None,
                __module__="builtins",
                **fields,
            )
        except (PydanticUserError, SchemaError, TypeError) as exc:
            msg = f"The schema at '{path}' did not build into a class: {exc}"
            raise UnsupportedSchemaError(msg) from exc
        self._models.append(model)
        for property_name, field_name in field_names.items():
            if "default" in properties[property_name]:
                self._defaulted_fields.append((model, field_name))
        return model

    def _field_names(self, *, properties: dict[str, Any], path: str) -> dict[str, str]:
        """The name of each property's field: the property's own, or one the builder picks that names no other property."""
        taken_names: set[str] = set(properties)
        field_names: dict[str, str] = {}
        next_index = 0
        for property_name in properties:
            if property_name in _PYDANTIC_API_NAMES:
                msg = (
                    f"The schema at '{path}/properties/{property_name}' names a property {property_name!r}, "
                    "which cannot be a field name: it would shadow a method of every pydantic model."
                )
                raise UnsupportedSchemaError(msg)
            if _is_plain_field_name(name=property_name):
                field_names[property_name] = property_name
                continue
            while f"{_ALIASED_FIELD_PREFIX}{next_index}" in taken_names:
                next_index += 1
            field_name = f"{_ALIASED_FIELD_PREFIX}{next_index}"
            taken_names.add(field_name)
            field_names[property_name] = field_name
        return field_names

    def _field(self, *, node: Any, is_required: bool, alias: str | None, path: str) -> tuple[Any, FieldInfo]:
        if not isinstance(node, dict):
            raise _refuse(path=path, reason="the property is not an object")
        field_node = cast("dict[str, Any]", node)
        type_node = {key: value for key, value in field_node.items() if key not in _PROPERTY_KEYS}
        annotation = self._annotation(node=type_node, path=path)
        field_kwargs: dict[str, Any] = {}
        if alias is not None:
            field_kwargs["alias"] = alias
        for key in ("title", "description"):
            if key in field_node:
                if not isinstance(field_node[key], str):
                    raise _refuse(path=f"{path}/{key}", reason=f"the {key} is not a string")
                field_kwargs[key] = field_node[key]
        if "examples" in field_node:
            if not isinstance(field_node["examples"], list):
                raise _refuse(path=f"{path}/examples", reason="the examples are not a list")
            field_kwargs["examples"] = field_node["examples"]
        if "mock_format" in field_node:
            # The dry-run mock factory's hint, which pydantic writes from `json_schema_extra`; the factory reads it back.
            if not isinstance(field_node["mock_format"], str):
                raise _refuse(path=f"{path}/mock_format", reason="the mock format is not a string")
            field_kwargs["json_schema_extra"] = {"mock_format": field_node["mock_format"]}
        if "deprecated" in field_node:
            # pydantic writes a deprecated field as `true`, whatever message the caller's class gave it.
            if field_node["deprecated"] is not True:
                raise _refuse(path=f"{path}/deprecated", reason="a field is deprecated as `true`")
            field_kwargs["deprecated"] = True
        if "default" in field_node:
            # The schema writes a default in its JSON form, which `_validate_defaults` validates once every class is built.
            return annotation, Field(default=field_node["default"], **field_kwargs)
        if is_required:
            return annotation, Field(**field_kwargs)
        # Optional with no default: the caller's class has a default factory, which the schema does not describe. The
        # field is left out of every dump while the input leaves it out, so the caller's class runs its own factory.
        # A default factory, unlike a default, writes nothing into the schema.
        return annotation, Field(default_factory=_omitted, exclude_if=_is_omitted, **field_kwargs)

    def _annotation(self, *, node: Any, path: str) -> Any:
        if not isinstance(node, dict):
            raise _refuse(path=path, reason="a type is described by an object")
        type_node = cast("dict[str, Any]", node)
        if "title" in type_node:
            # A title on a type that is no property's, such as a list's item type, which pydantic writes from a `Field`.
            title = type_node["title"]
            if not isinstance(title, str):
                raise _refuse(path=f"{path}/title", reason="the title is not a string")
            untitled_node = {key: value for key, value in type_node.items() if key != "title"}
            return Annotated[self._annotation(node=untitled_node, path=path), Field(title=title)]
        if "examples" in type_node:
            # Examples on a type that is no property's, such as the arm of a field that may hold nothing, where the
            # projection's `Field` writes a constrained field's examples.
            examples = type_node["examples"]
            if not isinstance(examples, list):
                raise _refuse(path=f"{path}/examples", reason="the examples are a list")
            unexampled_node = {key: value for key, value in type_node.items() if key != "examples"}
            return Annotated[self._annotation(node=unexampled_node, path=path), Field(examples=cast("list[Any]", examples))]
        if "$ref" in type_node:
            _refuse_unknown_keys(node=type_node, allowed=frozenset({"$ref"}), path=path)
            return self._reference(ref=type_node["$ref"], path=f"{path}/$ref")
        if "anyOf" in type_node:
            return self._union(node=type_node, path=path)
        if "oneOf" in type_node:
            return self._discriminated_union(node=type_node, path=path)
        if "allOf" in type_node:
            _refuse_unknown_keys(node=type_node, allowed=frozenset({"allOf"}), path=path)
            members = type_node["allOf"]
            if not isinstance(members, list) or len(cast("list[Any]", members)) != 1:
                raise _refuse(path=f"{path}/allOf", reason="only an allOf of one member is supported")
            return self._annotation(node=cast("list[Any]", members)[0], path=f"{path}/allOf/0")
        if "const" in type_node:
            _refuse_unknown_keys(node=type_node, allowed=_LITERAL_KEYS | {"const"}, path=path)
            return Literal[self._literal_values(values=[type_node["const"]], node=type_node, path=path)]
        if "enum" in type_node:
            _refuse_unknown_keys(node=type_node, allowed=_LITERAL_KEYS | {"enum"}, path=path)
            return Literal[self._literal_values(values=type_node["enum"], node=type_node, path=path)]

        match type_node.get("type"):
            case None:
                _refuse_unknown_keys(node=type_node, allowed=frozenset(), path=path)
                return Any
            case "string":
                return self._string(node=type_node, path=path)
            case "integer":
                return self._constrained(base=int, node=type_node, keys=_NUMBER_KEYS, path=path)
            case "number":
                return self._constrained(base=float, node=type_node, keys=_NUMBER_KEYS, path=path)
            case "boolean":
                _refuse_unknown_keys(node=type_node, allowed=frozenset({"type"}), path=path)
                return bool
            case "null":
                _refuse_unknown_keys(node=type_node, allowed=frozenset({"type"}), path=path)
                return None
            case "array":
                return self._array(node=type_node, path=path)
            case "object":
                return self._dict(node=type_node, path=path)
            case other_type:
                raise _refuse(path=f"{path}/type", reason=f"the type {other_type!r} is not supported")

    def _union(self, *, node: dict[str, Any], path: str) -> Any:
        """A union of its members, where the number and the string of digits pydantic writes for a `Decimal` are one."""
        _refuse_unknown_keys(node=node, allowed=frozenset({"anyOf"}), path=path)
        members = node["anyOf"]
        if not isinstance(members, list) or not members:
            raise _refuse(path=f"{path}/anyOf", reason="a union lists its members")
        member_nodes = cast("list[Any]", members)
        member_types: list[Any] = []
        index_member = 0
        while index_member < len(member_nodes):
            # pydantic flattens a union holding a `Decimal`, so its pair sits among the other members.
            if index_member + 1 < len(member_nodes):
                decimal_type = self._decimal(number_node=member_nodes[index_member], string_node=member_nodes[index_member + 1])
                if decimal_type is not None:
                    member_types.append(decimal_type)
                    index_member += 2
                    continue
            member_types.append(self._annotation(node=member_nodes[index_member], path=f"{path}/anyOf/{index_member}"))
            index_member += 1
        return Union[tuple(member_types)]

    def _decimal(self, *, number_node: Any, string_node: Any) -> Any:
        """The `Decimal` whose schema is this number and this string of digits, or None when they are no `Decimal`'s."""
        if not isinstance(number_node, dict) or not isinstance(string_node, dict):
            return None
        number_schema = cast("dict[str, Any]", number_node)
        string_schema = cast("dict[str, Any]", string_node)
        if number_schema.get("type") != "number" or any(key not in _NUMBER_KEYS for key in number_schema):
            return None
        if set(string_schema) != {"type", "pattern"} or string_schema["type"] != "string" or not isinstance(string_schema["pattern"], str):
            return None
        digits = _decimal_digits(pattern=string_schema["pattern"])
        if digits is None:
            return None
        max_digits, decimal_places = digits
        constraints: dict[str, Any] = {}
        if max_digits is not None:
            constraints["max_digits"] = max_digits
        if decimal_places is not None:
            constraints["decimal_places"] = decimal_places
        for key, argument in _NUMERIC_CONSTRAINTS.items():
            if key in number_schema:
                if not _is_number(value=number_schema[key]):
                    return None
                # pydantic writes a `Decimal`'s bound as a float; read back through its text, it writes the same float.
                constraints[argument] = Decimal(str(number_schema[key]))
        if not constraints:
            return Decimal
        return Annotated[Decimal, Field(**constraints)]

    def _discriminated_union(self, *, node: dict[str, Any], path: str) -> Any:
        """A `oneOf` of references with its discriminator, which is what pydantic writes for a discriminated union."""
        _refuse_unknown_keys(node=node, allowed=_DISCRIMINATED_UNION_KEYS, path=path)
        discriminator = node.get("discriminator")
        if not isinstance(discriminator, dict):
            raise _refuse(path=path, reason="a oneOf is supported only as a discriminated union, with its discriminator")
        discriminator_node = cast("dict[str, Any]", discriminator)
        _refuse_unknown_keys(node=discriminator_node, allowed=_DISCRIMINATOR_KEYS, path=f"{path}/discriminator")
        property_name = discriminator_node.get("propertyName")
        if not isinstance(property_name, str) or not _is_plain_field_name(name=property_name):
            raise _refuse(path=f"{path}/discriminator/propertyName", reason="the discriminator names a property that is its own field name")
        mapping = discriminator_node.get("mapping")
        if not isinstance(mapping, dict) or not mapping:
            raise _refuse(path=f"{path}/discriminator/mapping", reason="the discriminator maps its values to the members")
        members = node["oneOf"]
        if not isinstance(members, list) or not members:
            raise _refuse(path=f"{path}/oneOf", reason="a union lists its members")
        member_refs: list[Any] = []
        for index_member, member in enumerate(cast("list[Any]", members)):
            if not isinstance(member, dict) or set(cast("dict[str, Any]", member)) != {"$ref"}:
                raise _refuse(path=f"{path}/oneOf/{index_member}", reason="a member of a discriminated union is a reference")
            member_refs.append(cast("dict[str, Any]", member)["$ref"])
        mapped_refs = cast("dict[Any, Any]", mapping).values()
        if len(set(member_refs)) != len(member_refs) or set(mapped_refs) != set(member_refs):
            raise _refuse(path=f"{path}/discriminator/mapping", reason="the discriminator maps its values to exactly the members")
        member_types = tuple(
            self._reference(ref=member_ref, path=f"{path}/oneOf/{index_member}/$ref") for index_member, member_ref in enumerate(member_refs)
        )
        return Annotated[Union[member_types], Field(discriminator=property_name)]

    def _literal_values(self, *, values: Any, node: dict[str, Any], path: str) -> tuple[Any, ...]:
        if not isinstance(values, list) or not values:
            raise _refuse(path=path, reason="an enumeration lists its values")
        literal_values = tuple(cast("list[Any]", values))
        value_types: set[type[Any]] = {type(value) for value in literal_values}
        if not value_types <= set(_LITERAL_VALUE_TYPES):
            raise _refuse(path=path, reason="the values of an enumeration are strings, integers or booleans")
        declared_type = node.get("type")
        if declared_type is not None and (len(value_types) != 1 or _LITERAL_VALUE_TYPES[value_types.pop()] != declared_type):
            raise _refuse(path=f"{path}/type", reason="the declared type is not the type of the values")
        return literal_values

    def _string(self, *, node: dict[str, Any], path: str) -> Any:
        _refuse_unknown_keys(node=node, allowed=_STRING_KEYS, path=path)
        string_format = node.get("format")
        if string_format is not None and not isinstance(string_format, str):
            raise _refuse(path=f"{path}/format", reason="a format is a string")
        if string_format is None and "pattern" not in node:
            return self._constrained(base=str, node=node, keys=_STRING_KEYS, path=path)
        if string_format is None or string_format in _TEXT_FORMATS:
            return self._asserted_text(node=node, text_format=string_format, path=path)
        if string_format in _FORMAT_TYPES:
            _refuse_unknown_keys(node=node, allowed=frozenset({"type", "format"}), path=path)
            return _FORMAT_TYPES[string_format]
        if string_format == "binary":
            # pydantic writes the length constraints of `bytes` beside its format.
            return self._constrained(base=bytes, node=node, keys=_BINARY_KEYS, path=path)
        raise _refuse(path=f"{path}/format", reason=f"the format {string_format!r} is not supported")

    def _asserted_text(self, *, node: dict[str, Any], text_format: str | None, path: str) -> Any:
        """A text with a `pattern` or a format of the standard, built as the projection builds a text field stating them.

        The lengths are pydantic's own; the pattern and the format are asserted by a validator with the judgment the
        projection's validator applies (`find_constraint_break`), and restated in the schema. The pattern is searched
        with the engine the projection searches it with, which reads constructs pydantic's own `pattern` cannot, such as a
        look-ahead or a back-reference. The value stays the text it was, never a `datetime`, a `UUID` or a URL, and the
        facts ride the annotation's metadata, so the dry run's mock factory makes a value that honours them.
        """
        facts: dict[str, Any] = {}
        native_constraints: dict[str, Any] = {}
        for key, argument in _LENGTH_CONSTRAINTS.items():
            if key in node:
                if not _is_count(value=node[key]):
                    raise _refuse(path=f"{path}/{key}", reason="a length is a count")
                native_constraints[argument] = node[key]
                facts[_LENGTH_FACT_KEYS[key]] = node[key]
        stated_keywords: dict[str, Any] = {}
        pattern = node.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str):
                raise _refuse(path=f"{path}/pattern", reason="a pattern is a string")
            if pattern_compile_error(pattern=pattern) is None:
                facts[ContractFactKey.PATTERN] = pattern
                stated_keywords["pattern"] = pattern
            else:
                # A pattern the standard's engines refuse, such as `\p{L}` or a `(?<name>…)` group, was written by a Python
                # class's own `Field(pattern=...)`, never by the projection, so pydantic's engine searches it, as it did there.
                native_constraints["pattern"] = pattern
                pattern = None
        if pattern is None and text_format is None:
            return Annotated[str, Field(**native_constraints)]
        if text_format is not None:
            facts[ContractFactKey.FORMAT] = text_format
            stated_keywords["format"] = text_format
        return Annotated[
            str,
            Field(**native_constraints),
            AfterValidator(_text_assertion(pattern=pattern, text_format=ValueFormat(text_format) if text_format is not None else None)),
            Field(json_schema_extra=stated_keywords),
            ContractFactsMetadata(facts=facts),
        ]

    def _constrained(self, *, base: Any, node: dict[str, Any], keys: frozenset[str], path: str) -> Any:
        _refuse_unknown_keys(node=node, allowed=keys, path=path)
        constraints: dict[str, Any] = {}
        for key, argument in _NUMERIC_CONSTRAINTS.items():
            if key in node:
                if not _is_number(value=node[key]):
                    raise _refuse(path=f"{path}/{key}", reason="a bound is a number")
                constraints[argument] = node[key]
        for key, argument in _LENGTH_CONSTRAINTS.items():
            if key in node:
                if not _is_count(value=node[key]):
                    raise _refuse(path=f"{path}/{key}", reason="a length is a count")
                constraints[argument] = node[key]
        if not constraints:
            return base
        return Annotated[base, Field(**constraints)]

    def _array(self, *, node: dict[str, Any], path: str) -> Any:
        if "prefixItems" in node:
            return self._tuple(node=node, path=path)
        _refuse_unknown_keys(node=node, allowed=_ARRAY_KEYS, path=path)
        item_type = self._annotation(node=node["items"], path=f"{path}/items") if "items" in node else Any
        unique_items = node.get("uniqueItems", False)
        if not isinstance(unique_items, bool):
            raise _refuse(path=f"{path}/uniqueItems", reason="uniqueItems is a boolean")
        # A type computed at runtime is subscripted through `GenericAlias`, which is what `list[...]` builds.
        container = GenericAlias(set if unique_items else list, (item_type,))
        constraints: dict[str, Any] = {}
        for key, argument in _ITEM_CONSTRAINTS.items():
            if key in node:
                if not _is_count(value=node[key]):
                    raise _refuse(path=f"{path}/{key}", reason="a length is a count")
                constraints[argument] = node[key]
        if not constraints:
            return container
        return Annotated[container, Field(**constraints)]

    def _tuple(self, *, node: dict[str, Any], path: str) -> Any:
        """A tuple of fixed length, which pydantic writes as its items in order, its length both the least and the most."""
        _refuse_unknown_keys(node=node, allowed=_TUPLE_KEYS, path=path)
        prefix_items = node["prefixItems"]
        if not isinstance(prefix_items, list) or not prefix_items:
            raise _refuse(path=f"{path}/prefixItems", reason="a tuple lists its items")
        item_nodes = cast("list[Any]", prefix_items)
        if node.get("minItems") != len(item_nodes) or node.get("maxItems") != len(item_nodes):
            raise _refuse(path=path, reason="a tuple's least and most items are its number of items")
        item_types = tuple(
            self._annotation(node=item_node, path=f"{path}/prefixItems/{index_item}") for index_item, item_node in enumerate(item_nodes)
        )
        return GenericAlias(tuple, item_types)

    def _dict(self, *, node: dict[str, Any], path: str) -> Any:
        if "properties" in node:
            raise _refuse(path=path, reason="an inline object is not supported, only one in '$defs'")
        _refuse_unknown_keys(node=node, allowed=_DICT_KEYS, path=path)
        value_node = node.get("additionalProperties", True)
        value_type = Any if value_node is True else self._annotation(node=value_node, path=f"{path}/additionalProperties")
        key_type = self._dict_keys(node=node["propertyNames"], path=f"{path}/propertyNames") if "propertyNames" in node else str
        container = GenericAlias(dict, (key_type, value_type))
        constraints: dict[str, Any] = {}
        for key, argument in _PROPERTY_COUNT_CONSTRAINTS.items():
            if key in node:
                if not _is_count(value=node[key]):
                    raise _refuse(path=f"{path}/{key}", reason="a length is a count")
                constraints[argument] = node[key]
        if not constraints:
            return container
        return Annotated[container, Field(**constraints)]

    def _dict_keys(self, *, node: Any, path: str) -> Any:
        """The keys of a dictionary whose property names are an enumeration of strings, which pydantic writes for `Literal` keys."""
        if not isinstance(node, dict):
            raise _refuse(path=path, reason="a type is described by an object")
        keys_node = cast("dict[str, Any]", node)
        values: Any
        if "const" in keys_node:
            _refuse_unknown_keys(node=keys_node, allowed=_LITERAL_KEYS | {"const"}, path=path)
            values = [keys_node["const"]]
        elif "enum" in keys_node:
            _refuse_unknown_keys(node=keys_node, allowed=_LITERAL_KEYS | {"enum"}, path=path)
            values = keys_node["enum"]
        else:
            raise _refuse(path=path, reason="a dictionary's keys are constrained only to an enumeration of strings")
        literal_values = self._literal_values(values=values, node=keys_node, path=path)
        if any(not isinstance(value, str) for value in literal_values):
            raise _refuse(path=path, reason="a dictionary's keys are constrained only to an enumeration of strings")
        return Literal[literal_values]

    def _reference(self, *, ref: Any, path: str) -> Any:
        if not isinstance(ref, str) or not ref.startswith(_LOCAL_REF_PREFIX):
            raise _refuse(path=path, reason=f"only a local '{_LOCAL_REF_PREFIX}…' reference is supported, not {ref!r}")
        def_name = ref.removeprefix(_LOCAL_REF_PREFIX)
        if def_name not in self._defs:
            raise _refuse(path=path, reason=f"it references '{def_name}', which '$defs' does not define")
        if def_name in self._built:
            return self._built[def_name]
        if def_name in self._in_progress:
            return ForwardRef(self._forward_refs[def_name])
        if len(self._in_progress) >= self.MAX_DEFINITION_CHAIN:
            raise self.too_long_a_chain(path=path)

        def_path = f"#/$defs/{def_name}"
        def_node = self._defs[def_name]
        built: Any
        if isinstance(def_node, dict) and "enum" in def_node:
            built = self._enum(node=cast("dict[str, Any]", def_node), def_name=def_name, path=def_path)
        else:
            self._forward_refs[def_name] = f"{_FORWARD_REF_PREFIX}{len(self._forward_refs)}"
            self._in_progress.add(def_name)
            built = self._model(node=def_node, class_name=def_name, path=def_path)
            self._in_progress.discard(def_name)
            self._namespace[self._forward_refs[def_name]] = built
        self._built[def_name] = built
        return built

    def _enum(self, *, node: dict[str, Any], def_name: str, path: str) -> type[Enum]:
        _refuse_unknown_keys(node=node, allowed=_ENUM_DEF_KEYS, path=path)
        title = node.get("title", def_name)
        description = node.get("description")
        if not isinstance(title, str) or not title:
            raise _refuse(path=f"{path}/title", reason="the title is not a string")
        if description is not None and not isinstance(description, str):
            raise _refuse(path=f"{path}/description", reason="the description is not a string")
        values = self._literal_values(values=node["enum"], node=node, path=path)
        value_types: set[type[Any]] = {type(value) for value in values}
        if value_types not in ({str}, {int}):
            raise _refuse(path=path, reason="an enumeration class holds strings or integers")
        # The member names are not in the schema; the mixed-in value type keeps a member equal to its value. pydantic
        # writes an enumeration's title from its name and keys its definition by its qualified name, so the title names
        # the class and the `$defs` key qualifies it.
        members = [(f"member_{index_value}", value) for index_value, value in enumerate(values)]
        enum_class = cast("type[Enum]", Enum(title, members, type=value_types.pop(), module="builtins", qualname=def_name))
        enum_class.__doc__ = _doc_reading_back_as(description=description) if description else None
        return enum_class


class SchemaToModelFactory:
    """Rebuild Pydantic BaseModel classes from JSON schemas; see the module docstring for the subset and the guards."""

    _SCHEMA_CACHE_MAX_SIZE: ClassVar[int] = 1024

    _schema_cache: ClassVar[OrderedDict[str, type[BaseModel]]] = OrderedDict()
    _cache_lock: ClassVar[threading.Lock] = threading.Lock()
    # One lock per schema being rebuilt, shared by the threads asking for it and gone once none holds it.
    _build_locks: ClassVar[WeakValueDictionary[str, threading.Lock]] = WeakValueDictionary()

    @classmethod
    def make_from_json_schema(cls, schema: dict[str, Any], *, class_name: str) -> type[BaseModel]:
        """Rebuild a BaseModel class from a JSON schema dict.

        Args:
            schema: The JSON schema as returned by SomeModel.model_json_schema().
            class_name: The class's name, used when the schema's root carries no title.

        Returns:
            A new BaseModel subclass whose `model_json_schema()` is `schema`.

        Raises:
            UnsupportedSchemaError: The schema leaves the supported subset or exceeds a guard.
        """
        cache_key = cls._cache_key(schema=schema, class_name=class_name)

        with cls._cache_lock:
            cached_class = cls._cached_class(cache_key=cache_key)
            if cached_class is not None:
                return cached_class
            build_lock = cls._build_locks.setdefault(cache_key, threading.Lock())

        # Concurrent first misses on one schema wait for the thread rebuilding it, then read its class from the cache. The
        # cache's own lock is held for lookups alone, never while a schema is rebuilt, which takes as long as its size
        # and its defaults make it: a rebuild makes no other schema wait.
        with build_lock:
            with cls._cache_lock:
                cached_class = cls._cached_class(cache_key=cache_key)
                if cached_class is not None:
                    return cached_class
            rebuilt_class = cls._build(schema=schema, class_name=class_name)
            with cls._cache_lock:
                if len(cls._schema_cache) >= cls._SCHEMA_CACHE_MAX_SIZE:
                    cls._schema_cache.popitem(last=False)
                cls._schema_cache[cache_key] = rebuilt_class

        return rebuilt_class

    @classmethod
    def _cached_class(cls, *, cache_key: str) -> type[BaseModel] | None:
        """The class kept for a rebuild, marked as the most recently used, or `None`. Called with the cache's lock held."""
        cached_class = cls._schema_cache.get(cache_key)
        if cached_class is not None:
            cls._schema_cache.move_to_end(cache_key)
        return cached_class

    @classmethod
    def _cache_key(cls, *, schema: dict[str, Any], class_name: str) -> str:
        """The cache key of a rebuild: the schema and the class name, which names a root that carries no title."""
        try:
            serialized = json.dumps({"class_name": class_name, "schema": schema}, sort_keys=True)
        except RecursionError as exc:
            # Only a schema nesting far past the depth cap exhausts the encoder's recursion, so it is refused as one.
            raise _SchemaModelBuilder.too_deep() from exc
        return hashlib.sha256(serialized.encode()).hexdigest()

    @classmethod
    def _build(cls, *, schema: dict[str, Any], class_name: str) -> type[BaseModel]:
        """Build the class of one schema the cache does not hold, once its size is checked."""
        _SchemaModelBuilder.check_size(schema=schema)
        try:
            return _SchemaModelBuilder(schema=schema).build(class_name=class_name)
        except RecursionError as exc:
            # pydantic recurses through chained classes as it builds them and writes their schema, and may exhaust
            # Python's recursion before the definition cap is met: the schema is refused as nesting too deep, naming no
            # count of definitions or levels, since none was counted.
            raise _SchemaModelBuilder.too_deep_to_generate() from exc
