from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, TypeAlias, TypeVar, cast, get_args, runtime_checkable
from weakref import WeakKeyDictionary

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_core import PydanticKnownError, SchemaError, SchemaValidator
from pydantic_core.core_schema import CoreSchema, ErrorType
from typing_extensions import override

from pipelex.tools.misc.attribute_utils import AttributePolisher
from pipelex.tools.typing.validation_exceptions import InputFreeValueError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from pydantic.fields import FieldInfo
    from pydantic_core import ErrorDetails
    from rich.repr import Result as RichReprResult

BaseModelTypeVar = TypeVar("BaseModelTypeVar", bound=BaseModel)

T = TypeVar("T")
K = TypeVar("K")
V = TypeVar("V")


def empty_list_factory_of(_: type[T]) -> Callable[[], list[T]]:
    def _factory() -> list[T]:
        return []

    return _factory


def empty_dict_factory_of(_key: type[K], *, _val: type[V] | None = None) -> Callable[[], dict[K, Any]]:
    """Create a typed empty dict factory.

    Args:
        _key: The key type (used for type inference)
        _val: The value type (optional, used for type inference)

    Returns:
        A callable that returns an empty dict

    """

    def _factory() -> dict[K, Any]:
        return {}

    return _factory


class PydanticValidationErrorAnalysis(BaseModel):
    error_msg: str

    missing_fields: list[str]
    extra_fields: list[str]
    type_errors: list[str]
    value_errors: list[str]
    enum_errors: list[str]
    literal_errors: list[str]
    union_tag_errors: list[str]
    model_type_errors: list[str]
    other_errors: list[str]


# The error kinds the analysis lists under a heading of its own; every other kind is listed under
# "Other validation errors", so no error is left out of the message because another kind is present.
_LISTED_ERROR_KINDS = frozenset(
    {"missing", "extra_forbidden", "type_error", "value_error", "enum", "literal_error", "union_tag_not_found", "model_type"}
)


def analyze_pydantic_validation_error(exc: ValidationError) -> PydanticValidationErrorAnalysis:
    """Analyze a Pydantic ValidationError into a readable string with detailed error information.

    Every error is rendered: the kinds it lists get their own heading, and all the others (an
    ``int_parsing`` or ``string_type`` error, say) are rendered under "Other validation errors",
    whatever else is present.

    Args:
        exc: The Pydantic ValidationError exception

    Returns:
        A PydanticValidationErrorAnalysis object containing categorized validation errors

    """
    error_msg = "Validation error(s):"

    # Collect different types of validation errors
    missing_fields = [f"'{'.'.join(map(str, err['loc']))}'" for err in exc.errors() if err["type"] == "missing"]
    extra_fields = [f"'{'.'.join(map(str, err['loc']))}'" for err in exc.errors() if err["type"] == "extra_forbidden"]
    type_errors = [f"'{'.'.join(map(str, err['loc']))}': expected {err['type']}" for err in exc.errors() if err["type"] == "type_error"]
    value_errors = [f"'{'.'.join(map(str, err['loc']))}': {err['msg']}" for err in exc.errors() if err["type"] == "value_error"]
    enum_errors: list[str] = []
    for err in exc.errors():
        if err["type"] == "enum":
            field_path = ".".join(map(str, err["loc"]))
            expected = err.get("ctx", {}).get("expected", "unknown")
            enum_errors.append(f"'{field_path}': invalid enum value '{err.get('input', 'unknown')}', expected {expected}")
    literal_errors: list[str] = []
    for err in exc.errors():
        if err["type"] == "literal_error":
            field_path = ".".join(map(str, err["loc"]))
            actual_input = err.get("input", "unknown")
            expected = err.get("ctx", {}).get("expected", "unknown")
            literal_errors.append(f"'{field_path}': got '{actual_input}', expected one of {expected}")

    union_tag_errors: list[str] = []
    for err in exc.errors():
        if err["type"] == "union_tag_not_found":
            field_path = ".".join(map(str, err["loc"]))
            # Extract discriminator field name from context
            discriminator = err.get("ctx", {}).get("discriminator", "type")
            union_tag_errors.append(f"'{field_path}': missing required discriminator field '{discriminator}'")

    model_type_errors: list[str] = []
    for err in exc.errors():
        if err["type"] == "model_type":
            field_path = ".".join(map(str, err["loc"]))
            # Extract expected type from context if available
            expected_type = err.get("ctx", {}).get("class_name", "unknown model type")
            actual_input = err.get("input", "unknown")
            actual_type = type(actual_input).__name__ if actual_input != "unknown" else "unknown"
            model_type_errors.append(f"'{field_path}': expected {expected_type}, got {actual_type}")

    # Add each type of error to the message if present
    if missing_fields:
        error_msg += f"\n\nMissing required fields: {', '.join(missing_fields)}"
    if extra_fields:
        error_msg += f"\n\nExtra forbidden fields: {', '.join(extra_fields)}"
    if type_errors:
        error_msg += f"\n\nType errors: {', '.join(type_errors)}"
    if value_errors:
        error_msg += f"\n\nValue errors: {', '.join(value_errors)}"
    if enum_errors:
        error_msg += f"\n\nEnum errors: {', '.join(enum_errors)}"
    if literal_errors:
        error_msg += f"\n\nInvalid choice errors: {', '.join(literal_errors)}"
    if union_tag_errors:
        error_msg += f"\n\nUnion discriminator errors: {', '.join(union_tag_errors)}"
    if model_type_errors:
        error_msg += f"\n\nModel type errors: {', '.join(model_type_errors)}"

    # Every kind without a heading of its own, rendered whatever else is present.
    other_errors = [
        f"{'.'.join(map(str, err['loc']))}: {err['type']}: {err['msg']}" for err in exc.errors() if err["type"] not in _LISTED_ERROR_KINDS
    ]
    if other_errors:
        error_msg += "\n\nOther validation errors:"
        for other_error in other_errors:
            error_msg += f"\n{other_error}"

    return PydanticValidationErrorAnalysis(
        error_msg=error_msg,
        missing_fields=missing_fields,
        extra_fields=extra_fields,
        type_errors=type_errors,
        value_errors=value_errors,
        enum_errors=enum_errors,
        literal_errors=literal_errors,
        union_tag_errors=union_tag_errors,
        model_type_errors=model_type_errors,
        other_errors=other_errors,
    )


def format_pydantic_validation_error(exc: ValidationError) -> str:
    """Format a Pydantic ValidationError into a readable string with detailed error information.

    The text quotes the values pydantic refused, an invalid enum value or a literal it did not expect, so it is for a
    document whose author reads it: the caller's own method or the operator's configuration. A run's data, its inputs,
    a model's answer or a value a pipe built, is never refused through it: `format_validation_error_without_input`
    renders that refusal without the data.

    Args:
        exc: The Pydantic ValidationError exception

    Returns:
        A formatted string containing categorized validation errors

    """
    return analyze_pydantic_validation_error(exc).error_msg


#: The keys of a pydantic error's context whose values come from the schema, never from the input: the bounds a field
#: declares, the values, tags, schemes or version it expects, a discriminator's name, a pattern, and the class or the kind
#: of collection it validates into. A context holding any other key, the input's own tag, its length, or a parser's or
#: a validator's ``error`` text, which can quote the input, keeps its message out of the rendering.
SCHEMA_CONTEXT_KEYS = frozenset(
    {
        "gt",
        "ge",
        "lt",
        "le",
        "multiple_of",
        "min_length",
        "max_length",
        "max_digits",
        "decimal_places",
        "whole_digits",
        "expected",
        "expected_tags",
        "expected_schemes",
        "expected_version",
        "discriminator",
        "pattern",
        "class_name",
        "class",
        "field_type",
        "method_name",
        "tz_expected",
        "encoding",
    }
)

#: The error type of a key the model forbids, whose last location component is that key, as the caller sent it.
EXTRA_FORBIDDEN_ERROR_TYPE = "extra_forbidden"

#: The error type pydantic gives a validator's ``ValueError``, whose message is the validator's own text.
VALUE_ERROR_TYPE = "value_error"

#: Every error type pydantic itself knows how to word.
_PYDANTIC_ERROR_TYPES: frozenset[str] = frozenset(get_args(ErrorType))


def _pydantic_own_reason(*, error: ErrorDetails) -> str | None:
    """The error's message when nothing in it came from the input, or ``None`` when any of it may have.

    A validator's ``InputFreeValueError`` keeps its message, which declares it holds nothing of the value. Any other
    type pydantic does not know is a ``PydanticCustomError``'s, whose message the validator wrote. A known type is
    kept only when every key of its context is in ``SCHEMA_CONTEXT_KEYS``, so that its template is filled from the
    schema alone, and when its message is exactly the one pydantic renders for it, which a ``PydanticCustomError``
    reusing a built-in type's name with a message of its own is not.
    """
    error_type = error["type"]
    context = error.get("ctx")
    if error_type == VALUE_ERROR_TYPE and context is not None and isinstance(context.get("error"), InputFreeValueError):
        # A validator's refusal that declares its message holds nothing of the value: pydantic's "Value error, " prefix
        # and the validator's own sentence.
        return error["msg"]
    if error_type not in _PYDANTIC_ERROR_TYPES:
        # A type pydantic does not know, and so a `PydanticCustomError`'s, worded by the validator.
        return None
    if context is not None and not SCHEMA_CONTEXT_KEYS.issuperset(context):
        # A value of the context may come from the input, or be a validator's or a parser's own text.
        return None
    try:
        own_message = PydanticKnownError(cast("ErrorType", error_type), context).message()
    except (KeyError, TypeError, ValueError):
        # Not with the context its template needs: the message is not pydantic's.
        return None
    if own_message != error["msg"]:
        return None
    return own_message


def refusal_reason_without_input(*, error: ErrorDetails) -> str:
    """One error's reason, never anything of the input it refused: pydantic's own message, or else the error's type."""
    return _pydantic_own_reason(error=error) or error["type"]


#: What a location writes in place of a component the schema does not name: a key of a dict, a key the model does not
#: declare, or anything below a point the schema no longer describes. Such a key is the caller's own text, the run's data.
PAYLOAD_KEY_PLACEHOLDER = "<key>"

#: The component pydantic appends to a dict key's location when it refuses the key itself, rather than its value.
_DICT_KEY_MARKER = "[key]"

#: The schemas that wrap one inner schema without adding a component to a location.
_WRAPPING_SCHEMA_TYPES = frozenset({"default", "nullable", "function-after", "function-before", "function-wrap", "json", "model", "dataclass"})

#: The schemas whose components are positions, which say where an item is and nothing of what it holds.
_SEQUENCE_SCHEMA_TYPES = frozenset({"list", "set", "frozenset", "generator"})

#: The schemas whose components are the names of their fields.
_FIELDS_SCHEMA_TYPES = frozenset({"model-fields", "typed-dict"})


def _schema_node(*, value: object) -> dict[str, Any] | None:
    """A core schema node, or ``None`` when ``value`` is not one, which leaves the walk where the schema stops."""
    if isinstance(value, dict):
        return cast("dict[str, Any]", value)
    return None


def _schema_nodes(*, value: object) -> list[dict[str, Any]]:
    """The schema nodes a list holds, every other item left out."""
    if not isinstance(value, list):
        return []
    nodes: list[dict[str, Any]] = []
    for item in cast("list[object]", value):
        if (node := _schema_node(value=item)) is not None:
            nodes.append(node)
    return nodes


#: The labels pydantic gives the union choices of a validated type's schema, by the identity of each choice's node. A
#: label is read off a validator built for the choice, which compiles the choice and every definition the schema holds,
#: so it is built once per node: the nodes belong to the validated type's schema, which lives as long as the type, and
#: an entry goes with the type.
_UNION_CHOICE_LABELS: WeakKeyDictionary[object, dict[int, str | None]] = WeakKeyDictionary()


def _union_choice(
    *, choice: object, definitions: dict[str, dict[str, Any]], choice_labels: dict[int, str | None]
) -> tuple[dict[str, Any] | None, str | None]:
    """A union's choice and the label pydantic gives it in a location, read off the validator it builds for it.

    A choice is a schema, or a schema and its own label. The label is ``None`` when no validator can be built for the
    choice alone, so no location component is taken for it. A label found once is kept in ``choice_labels``, by the
    choice node's identity, so it is not compiled again.
    """
    if isinstance(choice, tuple):
        choice_schema, choice_label = cast("tuple[object, object]", choice)
        return _schema_node(value=choice_schema), choice_label if isinstance(choice_label, str) else None
    node = _schema_node(value=choice)
    if node is None:
        return None, None
    node_id = id(node)
    if node_id in choice_labels:
        return node, choice_labels[node_id]
    label: str | None
    try:
        validator = SchemaValidator(cast("CoreSchema", {"type": "definitions", "schema": node, "definitions": list(definitions.values())}))
    except SchemaError:
        label = None
    else:
        label = validator.title
    choice_labels[node_id] = label
    return node, label


class _FieldPaths(NamedTuple):
    """The location paths of a model's fields, by path, with the schema of each one's value, and the lengths they come in, longest first."""

    value_schemas: dict[tuple[str | int, ...], dict[str, Any] | None]
    lengths: list[int]


class _SchemaReading:
    """What locating the errors of one ``ValidationError`` reads off its type's schema, read once for all of them.

    A refused list of many items gives errors that all descend through the same few nodes, so what a node says is kept by the
    node's identity. It is kept for one ``ValidationError`` only: the nodes hold the type they validate, which nothing kept
    longer may do. ``choice_labels`` alone holds no node, and lives as long as the type (see ``_UNION_CHOICE_LABELS``).
    """

    def __init__(self, *, choice_labels: dict[int, str | None]) -> None:
        self.choice_labels = choice_labels
        self.definitions: dict[str, dict[str, Any]] = {}
        self._nodes_with_read_definitions: set[int] = set()
        self._field_paths: dict[int, _FieldPaths] = {}
        self._tagged_choices: dict[int, dict[str, object]] = {}
        # By union, the choices whose label was read so far, the first one of a label, and how many of its choices were read.
        self._labelled_choices: dict[int, tuple[dict[str, dict[str, Any] | None], int]] = {}

    def read_definitions(self, *, node: dict[str, Any]) -> None:
        """Keep the definitions a ``definitions`` schema holds, by their reference."""
        if id(node) in self._nodes_with_read_definitions:
            return
        self._nodes_with_read_definitions.add(id(node))
        for definition in _schema_nodes(value=node.get("definitions")):
            if isinstance(ref := definition.get("ref"), str):
                self.definitions[ref] = definition

    def field_paths(self, *, node: dict[str, Any]) -> _FieldPaths:
        """The location paths of the fields a node holds. Of two fields sharing a path, the first one has it."""
        field_paths = self._field_paths.get(id(node))
        if field_paths is None:
            value_schemas: dict[tuple[str | int, ...], dict[str, Any] | None] = {}
            for path, value_schema in _field_paths(fields=node.get("fields")):
                if path:
                    value_schemas.setdefault(path, value_schema)
            field_paths = _FieldPaths(value_schemas=value_schemas, lengths=sorted({len(path) for path in value_schemas}, reverse=True))
            self._field_paths[id(node)] = field_paths
        return field_paths

    def tagged_choices(self, *, node: dict[str, Any]) -> dict[str, object]:
        """The choices of a tagged union by their tag as a location writes it, the first one of a tag."""
        known_choices = self._tagged_choices.get(id(node))
        if known_choices is not None:
            return known_choices
        tagged_choices: dict[str, object] = {}
        raw_choices = node.get("choices")
        if isinstance(raw_choices, dict):
            for choice_tag, choice in cast("dict[object, object]", raw_choices).items():
                tagged_choices.setdefault(str(choice_tag), choice)
        self._tagged_choices[id(node)] = tagged_choices
        return tagged_choices

    def union_choice(self, *, node: dict[str, Any], label: str | int) -> tuple[bool, dict[str, Any] | None]:
        """Whether a choice of the union bears the label, and the first one that does. Labels are read only as far as it."""
        raw_choices = node.get("choices")
        choices = cast("list[object]", raw_choices) if isinstance(raw_choices, list) else []
        labelled_choices: dict[str, dict[str, Any] | None]
        labelled_choices, nb_choices_read = self._labelled_choices.get(id(node)) or ({}, 0)
        while label not in labelled_choices and nb_choices_read < len(choices):
            choice_node, choice_label = _union_choice(choice=choices[nb_choices_read], definitions=self.definitions, choice_labels=self.choice_labels)
            nb_choices_read += 1
            if choice_label is not None:
                labelled_choices.setdefault(choice_label, choice_node)
        self._labelled_choices[id(node)] = (labelled_choices, nb_choices_read)
        if isinstance(label, str) and label in labelled_choices:
            return True, labelled_choices[label]
        return False, None


def _unwrapped_schema(*, schema: dict[str, Any] | None, reading: _SchemaReading) -> dict[str, Any] | None:
    """The schema that names the next component of a location, through every schema that adds none.

    It follows a definition reference, and has ``reading`` keep the definitions a ``definitions`` schema holds. ``None``
    when the schema is unknown, a reference to no definition, or a schema that can hold another under no name of its
    own, such as a chain of validators.
    """
    current = schema
    while current is not None:
        schema_type = current.get("type")
        if schema_type == "definitions":
            reading.read_definitions(node=current)
            current = _schema_node(value=current.get("schema"))
        elif schema_type == "definition-ref":
            schema_ref = current.get("schema_ref")
            current = reading.definitions.get(schema_ref) if isinstance(schema_ref, str) else None
        elif schema_type == "lax-or-strict":
            current = _schema_node(value=current.get("lax_schema"))
        elif schema_type == "json-or-python":
            current = _schema_node(value=current.get("python_schema"))
        elif schema_type in _WRAPPING_SCHEMA_TYPES and "schema" in current:
            current = _schema_node(value=current["schema"])
        else:
            return current
    return None


def _field_paths(*, fields: object) -> list[tuple[tuple[str | int, ...], dict[str, Any] | None]]:
    """Each field's location paths, its name and its validation aliases, with the schema of its value."""
    named_fields: list[tuple[str, dict[str, Any]]] = []
    if isinstance(fields, dict):
        for name, field in cast("dict[str, object]", fields).items():
            if (field_node := _schema_node(value=field)) is not None:
                named_fields.append((name, field_node))
    else:
        for field_node in _schema_nodes(value=fields):
            if isinstance(field_name := field_node.get("name"), str):
                named_fields.append((field_name, field_node))
    paths: list[tuple[tuple[str | int, ...], dict[str, Any] | None]] = []
    for name, field_node in named_fields:
        value_schema = _schema_node(value=field_node.get("schema"))
        paths.append(((name,), value_schema))
        alias: object = field_node.get("validation_alias")
        if isinstance(alias, str):
            paths.append(((alias,), value_schema))
        elif isinstance(alias, list):
            alias_parts = cast("list[object]", alias)
            # An `AliasChoices` is a list of paths, an `AliasPath` a single one.
            alias_paths = alias_parts if alias_parts and all(isinstance(alias_part, list) for alias_part in alias_parts) else [alias_parts]
            for alias_path in alias_paths:
                path_components = [component for component in cast("list[object]", alias_path) if isinstance(component, (str, int))]
                paths.append((tuple(path_components), value_schema))
    return paths


def _schema_location_parts(*, schema: dict[str, Any], location: Sequence[str | int], reading: _SchemaReading) -> list[str]:
    """The components of a location, each one the schema names written as it is and every other one as the placeholder.

    The walk follows the schema the location descends through: a field's name or alias, a position in a sequence, a
    union's choice and a tagged union's tag are the schema's own and are kept. A dict's key, and a key a model does not
    declare, are the caller's and are replaced; so is every component below a point the walk cannot follow, since it
    cannot tell what that component is. ``reading`` holds what the nodes on the way were found to say so far.
    """
    parts: list[str] = []
    current: dict[str, Any] | None = schema
    index = 0
    while index < len(location):
        component = location[index]
        current = _unwrapped_schema(schema=current, reading=reading)
        schema_type = current.get("type") if current is not None else None
        if current is not None and (schema_type in _FIELDS_SCHEMA_TYPES or schema_type == "dataclass-args"):
            field_paths = reading.field_paths(node=current)
            # The longest path the location goes through, among those of the fields and their aliases.
            matched_path = next(
                (path for length in field_paths.lengths if (path := tuple(location[index : index + length])) in field_paths.value_schemas), None
            )
            if matched_path is not None:
                parts.extend(str(path_component) for path_component in matched_path)
                current = field_paths.value_schemas[matched_path]
                index += len(matched_path)
                continue
            # A key the model does not declare: the caller's own text.
            parts.append(PAYLOAD_KEY_PLACEHOLDER)
            current = _schema_node(value=current.get("extras_schema"))
        elif current is not None and schema_type in _SEQUENCE_SCHEMA_TYPES and isinstance(component, int):
            parts.append(str(component))
            current = _schema_node(value=current.get("items_schema"))
        elif current is not None and schema_type == "tuple" and isinstance(component, int):
            items_schema = _schema_nodes(value=current.get("items_schema"))
            variadic_index = current.get("variadic_item_index")
            parts.append(str(component))
            item_index = variadic_index if isinstance(variadic_index, int) and component >= variadic_index else component
            current = items_schema[item_index] if item_index < len(items_schema) else None
        elif current is not None and schema_type == "dict":
            # A dict's key is the caller's own text; a refusal of the key itself is marked after it.
            parts.append(PAYLOAD_KEY_PLACEHOLDER)
            if index + 1 < len(location) and location[index + 1] == _DICT_KEY_MARKER:
                parts.append(_DICT_KEY_MARKER)
                current = _schema_node(value=current.get("keys_schema"))
                index += 1
            else:
                current = _schema_node(value=current.get("values_schema"))
        elif current is not None and schema_type == "union":
            is_matched, matched_choice = reading.union_choice(node=current, label=component)
            parts.append(str(component) if is_matched else PAYLOAD_KEY_PLACEHOLDER)
            current = matched_choice
        elif current is not None and schema_type == "tagged-union":
            tagged_choices = reading.tagged_choices(node=current)
            is_tag = str(component) in tagged_choices
            parts.append(str(component) if is_tag else PAYLOAD_KEY_PLACEHOLDER)
            current = _schema_node(value=tagged_choices[str(component)]) if is_tag else None
        else:
            # A point the schema does not describe: nothing below it can be told apart from the caller's own text.
            parts.append(PAYLOAD_KEY_PLACEHOLDER)
            current = None
        index += 1
    return parts


#: What validated an input, and so whose schema names a refusal's locations: a model, or a ``TypeAdapter`` over a type
#: that is not one, such as a union of models.
ValidatedType: TypeAlias = type[BaseModel] | TypeAdapter[Any]


class LocatedValidationError(NamedTuple):
    """One error of a ``ValidationError``, read without its input, and its location as far as it may be written."""

    error: ErrorDetails
    location: str | None


def _validator_title_and_schema(*, validated_type: ValidatedType) -> tuple[str | None, dict[str, Any]]:
    """The title the validator of ``validated_type`` gives its errors, and the core schema it validates with."""
    if isinstance(validated_type, TypeAdapter):
        return getattr(validated_type.validator, "title", None), cast("dict[str, Any]", validated_type.core_schema)
    return getattr(validated_type.__pydantic_validator__, "title", None), cast("dict[str, Any]", validated_type.__pydantic_core_schema__)


def iter_located_validation_errors(
    *, validation_error: ValidationError, validated_type: ValidatedType | None, is_authored_input: bool = False
) -> Iterator[LocatedValidationError]:
    """Each error of a ``ValidationError``, without its input, with its dotted location as far as it may be written.

    Each error is located as it is asked for, so a reader that needs the first ones alone locates no other.

    A location quotes the keys the input holds where it is a dict, or where it adds a key the model does not declare, and
    those keys are the run's data: a dict's key, ``entries.confidential-diagnosis.score``, is written
    ``entries.<key>.score``. Only the components the schema names are written as they are (see
    ``_schema_location_parts``), so a location needs the type the error came from. Without it, or when the error's
    title is not the type's, so that it came from another model, no location is given. An input that is no run's data,
    a method author's own document or a value Pipelex built for itself such as a dry run's mock, is located as pydantic
    gives it, whatever validated it. Every formatter of a location reads it here.

    Args:
        validation_error: The error whose errors are wanted.
        validated_type: The model, or the ``TypeAdapter``, whose validation raised it, or ``None`` when it is not known.
        is_authored_input: Whether the validated input is a method author's own document or a value Pipelex built for
            itself, never a run's data, so that its keys are the author's or Pipelex's own and are written.

    Yields:
        One entry per error, in the order of its errors, its location ``None`` for an error at the root or when the type
        is not known.
    """
    errors = validation_error.errors(include_url=False, include_input=False)
    if is_authored_input:
        for error in errors:
            yield LocatedValidationError(error=error, location=".".join(str(part) for part in error["loc"]) or None)
        return
    validator_title, schema = _validator_title_and_schema(validated_type=validated_type) if validated_type is not None else (None, None)
    if validated_type is None or schema is None or validator_title != validation_error.title:
        for error in errors:
            yield LocatedValidationError(error=error, location=None)
        return
    reading = _SchemaReading(choice_labels=_UNION_CHOICE_LABELS.setdefault(validated_type, {}))
    for error in errors:
        parts = _schema_location_parts(schema=schema, location=error["loc"], reading=reading)
        yield LocatedValidationError(error=error, location=".".join(parts) or None)


def located_validation_errors(
    *, validation_error: ValidationError, validated_type: ValidatedType | None, is_authored_input: bool = False
) -> list[LocatedValidationError]:
    """Every error of a ``ValidationError`` with its location, as ``iter_located_validation_errors`` gives them."""
    return list(iter_located_validation_errors(validation_error=validation_error, validated_type=validated_type, is_authored_input=is_authored_input))


def validation_error_locations(
    *, validation_error: ValidationError, validated_type: ValidatedType | None, is_authored_input: bool = False
) -> list[str | None]:
    """Each error's dotted location, in the order of its errors, as far as it may be written (see ``located_validation_errors``).

    Args:
        validation_error: The error whose locations are wanted.
        validated_type: The model, or the ``TypeAdapter``, whose validation raised it, or ``None`` when it is not known.
        is_authored_input: Whether the validated input is a method author's own document or a value Pipelex built for
            itself, whose locations are written as pydantic gives them.

    Returns:
        One location per error, ``None`` for an error at the root or when the type is not known.
    """
    located_errors = iter_located_validation_errors(
        validation_error=validation_error, validated_type=validated_type, is_authored_input=is_authored_input
    )
    return [located_error.location for located_error in located_errors]


#: How many different errors a refusal writes out before it says how many more there are. A reader mends an input from the
#: first few, while a long list of items that all miss the same fields has as many errors as it has items and fields.
_MAX_WRITTEN_ERRORS = 1000


def format_validation_error_without_input(
    *, validation_error: ValidationError, validated_type: ValidatedType | None = None, is_authored_input: bool = False
) -> str:
    """Each error of a ``ValidationError`` as its location and its reason, never the input it refused.

    A ``ValidationError``'s own text, and the analysis `format_pydantic_validation_error` gives, quote the values pydantic
    refused, which on a run's data are its inputs, a model's answer or a value a pipe built, and no message, log line or
    view carries those. The reason is pydantic's own message, or the error's type where the message may hold something
    of the input, since a validator's text, or one of pydantic's templates, can quote the very value it rejected; a
    validator that raises ``InputFreeValueError`` declares its text holds none of it, and keeps it. The location names
    only what the validated type's schema names (see ``located_validation_errors``), so a caller that knows the type
    passes it, and without it each error is given by its reason alone; a caller refusing an author's own document, or a
    value Pipelex built for itself, says so and has its locations written as they are.

    Args:
        validation_error: The error to write.
        validated_type: The model, or the ``TypeAdapter``, whose validation raised it, when the caller knows it.
        is_authored_input: Whether the validated input is a method author's own document or a value Pipelex built for
            itself, never a run's data.

    Returns:
        The errors, ``; ``-separated in the order they come, each written once, or the error's title when it holds none.
        An input refused for very many reasons has the first ones written, then the number of errors after them.
    """
    located_errors = iter_located_validation_errors(
        validation_error=validation_error, validated_type=validated_type, is_authored_input=is_authored_input
    )
    # A dict preserves the order of first appearance, and finds a repeat in constant time: a refused list of many items
    # gives many errors of the same location and reason.
    located_reasons: dict[str, None] = {}
    for error_index, located_error in enumerate(located_errors):
        reason = refusal_reason_without_input(error=located_error.error)
        located_reason = f"{located_error.location}: {reason}" if located_error.location else reason
        if len(located_reasons) == _MAX_WRITTEN_ERRORS and located_reason not in located_reasons:
            return f"{'; '.join(located_reasons)}; and {validation_error.error_count() - error_index} more"
        located_reasons.setdefault(located_reason, None)
    return "; ".join(located_reasons) or validation_error.title


def describe_exception_without_input(*, exc: BaseException, validated_type: ValidatedType | None = None, is_authored_input: bool = False) -> str:
    """The text of an exception, a ``ValidationError``'s written without the input it refused.

    Every other exception's text is kept as it is: a raise site of Pipelex writes no run's data into its message. A
    caller describing a foreign exception, whose text can carry anything, names it by its class instead.

    Args:
        exc: The exception to describe.
        validated_type: The model, or the ``TypeAdapter``, whose validation raised it, when it is a ``ValidationError``
            and the caller knows it, which lets its locations be written (see ``format_validation_error_without_input``).
        is_authored_input: Whether the validated input is a method author's own document or a value Pipelex built for
            itself, never a run's data, whose locations are written as they are.

    Returns:
        The exception's text.
    """
    if isinstance(exc, ValidationError):
        return format_validation_error_without_input(validation_error=exc, validated_type=validated_type, is_authored_input=is_authored_input)
    return str(exc)


def convert_strenum_to_str(
    obj: dict[str, Any] | list[Any] | StrEnum | Any,
) -> dict[str, Any] | list[Any] | str | Any:
    if isinstance(obj, dict):
        obj_dict = cast("dict[str, Any]", obj)
        return {str(key): convert_strenum_to_str(value) for key, value in obj_dict.items()}
    elif isinstance(obj, list):
        obj_list = cast("list[Any]", obj)
        return [convert_strenum_to_str(item) for item in obj_list]
    elif isinstance(obj, StrEnum):
        if hasattr(obj, "display_name"):
            return obj.display_name()  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportAttributeAccessIssue]
        else:
            return str(obj)
    else:
        return obj


class ExtraFieldAttribute(StrEnum):
    IS_HIDDEN = "is_hidden"


class FieldVisibility(StrEnum):
    ALL_FIELDS = "all_fields"
    NO_HIDDEN_FIELDS = "no_hidden_fields"
    ONLY_HIDDEN_FIELDS = "only_hidden_fields"


@runtime_checkable
class ValueFormRenderable(Protocol):
    """A model whose fields are not what a reader renders: it gives the dict a rendering reads in their place.

    A `Text`, `Html` or `JSON` content held in storage is one: its fields are a reference, while a rendering reads its
    value, so it answers the dict its inline form holds, the stored value read in place of the reference. A `Composite`
    is the other: its components are not declared fields, so it answers them by name. The dict holds the parts as the
    model holds them, and the reader renders each in turn, so a part held in several places is still seen as one.
    """

    def rendered_value_form(self) -> dict[str, Any]: ...


@runtime_checkable
class HeldFormRenderable(Protocol):
    """A model written, inside the text of the value that holds it, as something else than all of its fields.

    A file, such as an `Image`, answers the dict of the fields it has, without its public link; a `Page` answers its text.
    Only a structure's or a composite's text asks it: what the model is dumped, validated or written as JSON from stays its
    fields. It is no `ValueFormRenderable`, whose dict the render budget sizes every rendering from, JSON included: a dict
    leaving a field out would make that estimate fall below what a JSON rendering writes.
    """

    def rendered_held_form(self) -> dict[str, Any] | str: ...


@runtime_checkable
class ValueFieldReadable(Protocol):
    """A model one of whose fields may hold nothing while its value lives elsewhere: a reader of that field reads `require_value`.

    A `Text`, `Html` or `JSON` content held in storage keeps `None` in its value field (`text`, `inner_html`, `json_obj`)
    and its value at `url`. A template or a binding reading that field by name reads `require_value` instead, which
    answers the value loaded from storage, or refuses a reference never loaded rather than reading `None`.
    """

    def is_value_field(self, *, field_name: str) -> bool: ...

    def require_value(self) -> object: ...


def _is_hidden_field(*, field_info: FieldInfo) -> bool:
    json_schema_extra = field_info.json_schema_extra
    if not isinstance(json_schema_extra, dict):
        return False
    return cast("dict[str, Any]", json_schema_extra).get(ExtraFieldAttribute.IS_HIDDEN) is True


def is_showing_same_fields(*, model_class: type[BaseModel], base_class: type[BaseModel]) -> bool:
    """Whether a class has the fields of the class it derives from, no more, and withholds none of them, hidden or left out of its dump."""
    model_fields = model_class.model_fields
    if model_fields.keys() != base_class.model_fields.keys():
        return False
    return not any(field_info.exclude or _is_hidden_field(field_info=field_info) for field_info in model_fields.values())


def clean_model_to_dict(obj: BaseModel) -> dict[str, Any]:
    dict_dump = serialize_model(
        obj=obj,
        field_visibility=FieldVisibility.NO_HIDDEN_FIELDS,
        is_stringify_enums=True,
    )
    if not isinstance(dict_dump, dict):
        msg = f"Expected dict, got {type(dict_dump)}"
        raise TypeError(msg)
    return cast("dict[str, Any]", dict_dump)


def serialize_model(
    obj: Any,
    *,
    field_visibility: FieldVisibility = FieldVisibility.NO_HIDDEN_FIELDS,
    is_stringify_enums: bool = True,
) -> dict[str, Any] | list[Any] | Any:
    """Recursively serialize a Pydantic BaseModel (and its nested BaseModels)
    into a dictionary, omitting any fields marked with
    'json_schema_extra={ExtraFieldAttribute.IS_HIDDEN: True}'.

    A model that is a `HeldFormRenderable` gives its held form, any hidden field left out of it, in place of its fields.
    The models held in a list, a tuple or a dict are serialized too, at any depth, a tuple as a list.
    Any other value that is not a BaseModel is returned as-is.
    """
    if isinstance(obj, (list, tuple)):
        obj_list = cast("list[Any] | tuple[Any, ...]", obj)
        return [serialize_model(obj=item, field_visibility=field_visibility, is_stringify_enums=is_stringify_enums) for item in obj_list]
    if isinstance(obj, dict):
        obj_dict = cast("dict[str, Any]", obj)
        return {
            key: serialize_model(obj=value, field_visibility=field_visibility, is_stringify_enums=is_stringify_enums)
            for key, value in obj_dict.items()
        }
    if not isinstance(obj, BaseModel):
        return obj

    # A model that renders as another dict than its fields, such as a stored text, answers that dict.
    if isinstance(obj, ValueFormRenderable):
        return serialize_model(obj=obj.rendered_value_form(), field_visibility=field_visibility, is_stringify_enums=is_stringify_enums)

    # Identify which fields should be excluded
    fields_to_exclude: set[str] = set()

    for field_name, field_info in obj.__class__.model_fields.items():
        is_hidden = _is_hidden_field(field_info=field_info)
        match field_visibility:
            case FieldVisibility.ALL_FIELDS:
                pass
            case FieldVisibility.NO_HIDDEN_FIELDS:
                if is_hidden:
                    fields_to_exclude.add(field_name)
            case FieldVisibility.ONLY_HIDDEN_FIELDS:
                if not is_hidden:
                    fields_to_exclude.add(field_name)

    # A model written in another way inside the text of what holds it, such as a file or a page, answers that way.
    field_values: dict[str, Any]
    if isinstance(obj, HeldFormRenderable):
        held_form = obj.rendered_held_form()
        if isinstance(held_form, str):
            return held_form
        field_values = held_form
    else:
        field_values = {field_name: getattr(obj, field_name) for field_name in obj.__class__.model_fields}

    # Build a dict, omitting hidden fields. Recursively handle nested models.
    data: dict[str, Any] = {}
    for field_name, value in field_values.items():
        if field_name in fields_to_exclude:
            continue  # Skip hidden fields

        # If the value is another BaseModel, or a list, a tuple or a dict that may hold some, recurse
        if isinstance(value, (BaseModel, list, tuple, dict)):
            data[field_name] = serialize_model(
                obj=value,
                field_visibility=field_visibility,
                is_stringify_enums=is_stringify_enums,
            )

        elif is_stringify_enums and isinstance(value, StrEnum):
            if hasattr(value, "display_name"):
                data[field_name] = value.display_name()  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]
            else:
                data[field_name] = str(value)

        # Otherwise, just store the raw value
        else:
            data[field_name] = value

    return data


def _truncated_rich_repr_from_items(rich_repr_items: RichReprResult) -> RichReprResult:
    """Apply truncation to rich repr items.

    This applies AttributePolisher truncation to field values recursively,
    handling nested dicts, lists, and BaseModel objects.
    """
    for item in rich_repr_items:
        if isinstance(item, tuple):
            tuple_item = cast("tuple[Any, ...]", item)
            if len(tuple_item) >= 2:
                name = tuple_item[0]
                value = tuple_item[1]
                # Apply recursive truncation to handle nested structures
                truncated_value = AttributePolisher.apply_truncation_recursive(value, name=name)
                if len(tuple_item) == 3:
                    yield name, truncated_value, tuple_item[2]
                else:
                    yield name, truncated_value
        else:
            yield item


def make_truncated_wrapper(model: BaseModel) -> Any:
    """Create a wrapper that provides truncated __rich_repr__ for a BaseModel.

    This dynamically creates a class with the same name as the model's class,
    so Rich's Pretty displays the correct type name while applying
    AttributePolisher truncation to long string values.
    """
    model_class_name = model.__class__.__name__

    def rich_repr_method(_self: Any) -> RichReprResult:
        # Call BaseModel's __rich_repr__ directly to avoid recursion if model is a CustomBaseModel
        base_repr = BaseModel.__rich_repr__(model)  # type: ignore[misc, arg-type]
        return _truncated_rich_repr_from_items(base_repr)

    # Create a dynamic class with the correct name
    wrapper_class = type(
        model_class_name,
        (),
        {
            "__rich_repr__": rich_repr_method,
        },
    )

    return wrapper_class()


class CustomBaseModel(BaseModel):
    @override
    def __rich_repr__(self) -> RichReprResult:
        # Use super().__rich_repr__() to get base items, avoiding recursion
        yield from _truncated_rich_repr_from_items(super().__rich_repr__())  # type: ignore[misc]

    @override
    def __repr_args__(self) -> Sequence[tuple[str | None, Any]]:
        processed_args: list[tuple[str | None, Any]] = []
        for name, value in super().__repr_args__():
            if AttributePolisher.should_truncate(value=value):
                truncated_value = AttributePolisher.get_truncated_value(value)
                processed_args.append((name, truncated_value))
            else:
                processed_args.append((name, value))
        return processed_args

    def model_dump_truncated(self, **kwargs: Any) -> Any:
        """Dump the model to a dictionary with serialize_as_any=True and apply

        AttributePolisher truncation to fields that should be truncated.
        Handles nested attributes recursively.

        Args:
            **kwargs: Additional keyword arguments to pass to model_dump

        Returns:
            Dictionary with truncated values where appropriate

        """
        # Get the model dump with serialize_as_any=True
        dumped_data = self.model_dump(**kwargs)

        # Apply truncation logic recursively using the shared utility
        return AttributePolisher.apply_truncation_recursive(dumped_data)
