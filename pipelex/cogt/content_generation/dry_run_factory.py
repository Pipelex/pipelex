import base64
import copy
import io
import math
import string
import types
import typing
import wave
from collections import deque
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Union, cast, get_args, get_origin
from uuid import UUID

from polyfactory.exceptions import FactoryException, ParameterException
from polyfactory.factories.pydantic_factory import ModelFactory
from polyfactory.field_meta import FieldMeta, Null
from polyfactory.fields import Ignore, PostGenerated, Use
from polyfactory.utils.helpers import get_collection_type, unwrap_annotation  # pyright: ignore[reportUnknownVariableType]
from polyfactory.utils.predicates import is_union
from pydantic import BaseModel, Json, ValidationError, create_model
from pydantic.fields import FieldInfo
from pydantic_core import to_json

from pipelex.cogt.content_generation.contract_fact_mocks import holds_whole_number_inside, mock_number, mock_provider, mock_text
from pipelex.cogt.content_generation.exceptions import DryRunMockBuildError
from pipelex.cogt.content_generation.mock_draws import (
    MOCK_FAKER,
    MOCK_RANDOM,
    ensured_mock_draws,
    first_accepted_mock,
    seeking_distinct_values,
)
from pipelex.cogt.content_generation.temporal_mocks import TEMPORAL_PROVIDERS, mock_date, mock_datetime
from pipelex.config import get_config
from pipelex.core.concepts.contract_fact_projection import contract_facts_of
from pipelex.core.pipes.declared_item_count import spend_dry_run_mock_items
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.stored_value_content import STORED_VALUE_REFERENCE_FIELDS, StoredValueContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.language.contract_facts import ContractFactKey
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

if TYPE_CHECKING:
    from polyfactory.factories.base import BaseFactory

# A blank one-page PDF, the file behind every mocked document. Its xref offsets are exact, so a
# reader opens it as it is; a test checks that one does.
_BLANK_PDF_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
    b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\n"
    b"xref\n0 4\n"
    b"0000000000 65535 f \n"
    b"0000000009 00000 n \n"
    b"0000000058 00000 n \n"
    b"0000000115 00000 n \n"
    b"trailer\n<< /Size 4 /Root 1 0 R >>\n"
    b"startxref\n186\n%%EOF\n"
)
MOCK_DOCUMENT_DATA_URL = f"data:application/pdf;base64,{base64.b64encode(_BLANK_PDF_BYTES).decode()}"


def _silent_wav_bytes(*, duration_seconds: float) -> bytes:
    """A silent mono WAV recording of 16-bit samples at 8 kHz, which every audio reader opens."""
    sample_rate = 8000
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * int(sample_rate * duration_seconds))
    return buffer.getvalue()


# A tenth of a second of silence, the recording behind every mocked audio.
MOCK_AUDIO_DURATION_SECONDS = 0.1
MOCK_AUDIO_DATA_URL = f"data:audio/wav;base64,{base64.b64encode(_silent_wav_bytes(duration_seconds=MOCK_AUDIO_DURATION_SECONDS)).decode()}"

# The words of a mocked transcript, one segment each, which concatenated give its whole text.
_MOCK_TRANSCRIPT_SEGMENT_TEXTS: tuple[str, ...] = ("This is a mock transcript. ", "It was written by a dry run.")


class MockFormat(StrEnum):
    """Mock format specifications for Field json_schema_extra."""

    SNAKE_CASE = "snake_case"
    PASCAL_CASE = "pascal_case"
    CONCEPT_REF = "concept_ref"
    IGNORE = "ignore"
    DICT_SNAKE_KEY_PASCAL_VALUE = "dict_snake_key_pascal_value"
    DICT_SINGLE_EXTRACT_INPUT = "dict_single_extract_input"


# The native content classes whose value may be stored, whose field declarations a class rebuilt from a JSON schema is matched against.
_STORED_VALUE_CONTENT_CLASSES: tuple[type[StoredValueContent], ...] = (TextContent, MarkdownContent, HtmlContent, JSONContent)


# The contract fact stating each bound pydantic reads on a field.
_BOUND_FACTS: dict[str, ContractFactKey] = {
    "ge": ContractFactKey.MINIMUM,
    "gt": ContractFactKey.EXCLUSIVE_MINIMUM,
    "le": ContractFactKey.MAXIMUM,
    "lt": ContractFactKey.EXCLUSIVE_MAXIMUM,
}


# The bounds pydantic reads on a text's length, named as the contract facts that state them are.
_LENGTH_CONSTRAINTS = (ContractFactKey.MIN_LENGTH, ContractFactKey.MAX_LENGTH)

# The version of the UUIDs that Python makes from the clock and the machine's address, which a mock reads neither of.
_CLOCK_UUID_VERSION = 1


class _SeededUsableValues:
    """Draws a mock's values from the mock's own seed, and gives it numbers and dates that a template can use.

    Polyfactory holds the generators its values come from on the factory, which the threads building mocks of its model
    share, so the two set here read the generator of the mock being built (`mock_draws`). Polyfactory hands them down to
    the factories it makes itself, and `_FactoryPartsKept` compares them by identity, so they are the same two everywhere. A
    build that no scope names is seeded from its class.

    Polyfactory draws a number of any size and sign, fractional half of the time where a field takes both, and counts its
    dates and times from today. Here a number is small, whole and positive (`mock_number`), a date is counted from a fixed
    day (`temporal_mocks`), and the values of each kind increase in the order the structure declares them, nested
    structures and concept-typed fields included. A field's examples, mock formats and contract facts still come first:
    their providers are declared by field, and polyfactory asks for these values only where none is.

    The providers are in the map polyfactory hands down to the factories it makes itself, so an item of a list or a class
    this module makes no factory for takes them too. Mixed in before `ModelFactory`, after `_FactoryPartsKept`, which
    keeps the map.
    """

    __random__ = MOCK_RANDOM
    __faker__ = MOCK_FAKER
    __model__: type[BaseModel]

    @classmethod
    def build(cls, *args: Any, **kwargs: Any) -> Any:
        with ensured_mock_draws(type_name=cls.__model__.__name__):
            return super().build(*args, **kwargs)  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType,reportUnknownVariableType]

    @classmethod
    def get_provider_map(cls) -> dict[Any, Callable[[], Any]]:
        provider_map = cast("dict[Any, Callable[[], Any]]", super().get_provider_map())  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType]
        factory_class = cast("type[BaseFactory[Any]]", cls)
        # A provider registered on every factory is its host's own choice, so it still wins.
        registered = factory_class._providers or {}  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        return {
            **provider_map,
            **TEMPORAL_PROVIDERS,
            int: lambda: mock_number(facts={}),
            float: lambda: float(mock_number(facts={})),
            Decimal: lambda: Decimal(mock_number(facts={})),
            # A bare container holds texts: polyfactory's mix of values has numbers of any size and dates read from the clock.
            dict: lambda: {f"key_{index_item}": MOCK_FAKER.pystr() for index_item in range(_BARE_CONTAINER_ITEMS)},
            list: lambda: [MOCK_FAKER.pystr() for _ in range(_BARE_CONTAINER_ITEMS)],
            tuple: lambda: tuple(MOCK_FAKER.pystr() for _ in range(_BARE_CONTAINER_ITEMS)),
            deque: lambda: deque(MOCK_FAKER.pystr() for _ in range(_BARE_CONTAINER_ITEMS)),
            # A set's order follows Python's string hashes, which change with the process, so it holds one item.
            set: lambda: {MOCK_FAKER.pystr()},
            frozenset: lambda: frozenset({MOCK_FAKER.pystr()}),
            **registered,
        }

    @classmethod
    def get_field_value(  # kw-only: ignore -- polyfactory's own method, overridden as it is declared
        cls, field_meta: FieldMeta, field_build_parameters: Any | None = None, build_context: Any | None = None
    ) -> Any:
        read_as = _read_from_json_as(field_meta=field_meta)
        if read_as is not None:
            value = cls.get_field_value(read_as, field_build_parameters=field_build_parameters, build_context=build_context)
            # Validation reads the JSON text, so a mock built without it holds what the text reads as. `Null` is no value: it is
            # what polyfactory gives for a class it is already building, and validation refuses it.
            return value if value is Null or (build_context and build_context.get("factory_use_construct")) else to_json(value)
        return super().get_field_value(  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType,reportUnknownVariableType]
            _with_one_number_type(field_meta=field_meta), field_build_parameters=field_build_parameters, build_context=build_context
        )

    @classmethod
    def get_constrained_field_value(  # kw-only: ignore -- polyfactory's own method, overridden as it is declared
        cls, annotation: Any, field_meta: FieldMeta, field_build_parameters: Any | None = None, build_context: Any | None = None
    ) -> Any:
        constraints = cast("dict[str, Any]", field_meta.constraints or {})
        bounds = _bounds(constraints=constraints)
        if isinstance(annotation, type):
            if issubclass(annotation, int | float):
                multiple = constraints.get("multiple_of")
                if multiple is None:
                    number = mock_number(facts=bounds, takes_fractions=issubclass(annotation, float))
                else:
                    # As many times the multiple as the bounds allow, the bounds being counted in multiples too. A negative
                    # multiple allows what its opposite does.
                    multiple = abs(multiple)
                    bounds_in_multiples = {key: Fraction(bound) / Fraction(multiple) for key, bound in bounds.items()}
                    number = mock_number(facts=bounds_in_multiples, takes_fractions=False) * multiple
                return float(number) if issubclass(annotation, float) else number
            if issubclass(annotation, str) and (pattern := constraints.get("pattern")) is not None:
                # Polyfactory draws a negated class from a set's order, which changes with the process.
                text_facts: dict[str, Any] = {ContractFactKey.PATTERN: pattern if isinstance(pattern, str) else pattern.pattern}
                text_facts.update({name: constraints[name] for name in _LENGTH_CONSTRAINTS if constraints.get(name) is not None})
                return mock_text(facts=text_facts)
            if issubclass(annotation, UUID) and constraints.get("uuid_version") == _CLOCK_UUID_VERSION:
                return UUID(int=MOCK_RANDOM.getrandbits(128), version=_CLOCK_UUID_VERSION)
            if issubclass(annotation, datetime):
                return mock_datetime(bounds=bounds)
            if issubclass(annotation, date):
                return mock_date(bounds=bounds)
        try:
            collection_type = cast("type[Any] | None", get_collection_type(annotation))
        except ValueError:
            collection_type = None
        if collection_type is not None:
            least: int = constraints.get(ContractFactKey.MIN_LENGTH) or 0
            greatest: int | None = constraints.get(ContractFactKey.MAX_LENGTH)
            # Polyfactory gives a collection stating its greatest length alone as many items. A set holds one, as a bare set does.
            usual_count = 1 if collection_type in {set, frozenset} else _BARE_CONTAINER_ITEMS
            count = least or min(usual_count, usual_count if greatest is None else greatest)
            if collection_type in {set, frozenset, dict}:
                return cls._distinct_items(
                    collection_type=collection_type, field_meta=field_meta, count=count, least=least, build_context=build_context
                )
            field_meta = copy.copy(field_meta)
            field_meta.constraints = cast("Any", {**constraints, ContractFactKey.MIN_LENGTH.value: count, ContractFactKey.MAX_LENGTH.value: count})
        return super().get_constrained_field_value(  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType,reportUnknownVariableType]
            annotation, field_meta, field_build_parameters=field_build_parameters, build_context=build_context
        )

    @classmethod
    def _distinct_items(cls, *, collection_type: type[Any], field_meta: FieldMeta, count: int, least: int, build_context: Any) -> Any:
        """A set, or a dictionary, of `count` items or keys, or as many as their type gives when they are at least `least`.

        Polyfactory draws them until it holds as many as it asked for, for ever when their type cannot give that many.
        """
        children = field_meta.children or []
        seen_models = build_context["seen_models"] if build_context else ()
        if not children or any(child.annotation in seen_models for child in children):
            return collection_type()

        def draw() -> Any:
            return cls.get_field_value(children[0], build_context=build_context)

        items = _distinct_values(draw=draw, count=count)
        if len(items) < least:
            msg = f"The mock of a collection of at least {least} distinct values found {len(items)} of them"
            raise ParameterException(msg)
        if collection_type is dict:
            return {key: cls.get_field_value(children[1], build_context=build_context) for key in items}
        return collection_type(items)


_REPEATS_IN_A_ROW = 1000
"""How many values a collection draws in a row that it already holds, before it is held to have them all."""


def _distinct_values(*, draw: Callable[[], Any], count: int) -> list[Any]:
    """`count` distinct values drawn by `draw`, or as many as it gives.

    Raises:
        ParameterException: The values cannot be told apart by their hash.
    """
    values: dict[Any, None] = {}
    nb_repeats = 0
    with seeking_distinct_values(count=count) as note_repeat:
        while len(values) < count and nb_repeats < _REPEATS_IN_A_ROW:
            value = draw()
            try:
                is_repeated = value in values
            except TypeError as exc:
                msg = f"A set or the keys of a dictionary cannot hold a value of type '{type(value).__name__}'"
                raise ParameterException(msg) from exc
            if is_repeated:
                nb_repeats += 1
                note_repeat()
            else:
                values[value] = None
                nb_repeats = 0
    return list(values)


# How many items a mocked container holds when its annotation does not say what they are.
_BARE_CONTAINER_ITEMS = 2


def _bounds(*, constraints: Mapping[str, Any]) -> dict[str, Any]:
    """The bounds a field's constraints state, under the keys of the contract facts stating them. An infinite one bounds nothing."""
    return {
        fact_key: bound
        for name, fact_key in _BOUND_FACTS.items()
        if (bound := constraints.get(name)) is not None and not (isinstance(bound, float) and not math.isfinite(bound))
    }


def _read_from_json_as(*, field_meta: FieldMeta) -> FieldMeta | None:
    """The field that a JSON text is read as, for a field declared `Json[...]`, or `None` for any other.

    Polyfactory states a field's `Json` as a constraint, which it takes off the field it keeps up to 3.5.0, so a second build
    would miss it. It states no such constraint for the item of a collection, nor from 3.5.1 for the member of a union,
    whose annotation still holds the `Json`.
    """
    constraints = cast("dict[str, Any]", field_meta.constraints or {})
    if constraints.get("json"):
        read_as = copy.copy(field_meta)
        read_as.constraints = cast("Any", {name: constraint for name, constraint in constraints.items() if name != "json"})
        return read_as
    annotation: Any = field_meta.annotation
    # `Json` is a class at run time, though type checkers read it as an alias.
    json_class: type[Any] = cast("Any", Json)
    if get_origin(annotation) is not typing.Annotated or not any(note is Json or isinstance(note, json_class) for note in annotation.__metadata__):
        return None
    return type(field_meta).from_type(annotation=get_args(annotation)[0], name=field_meta.name, constraints=field_meta.constraints)


def _with_one_number_type(*, field_meta: FieldMeta) -> FieldMeta:
    """A field taking either a whole or a fractional number, as the `number` of a `Number` does, as one taking one of them alone.

    A loop or an index refuses a float, even a whole one, so the field takes a whole number, unless its bounds have none inside
    but zero.
    """
    children = field_meta.children or []
    if not {int, float} <= {child.annotation for child in children if isinstance(child.annotation, type)}:
        return field_meta
    # The children of a container are its items, or its keys and values, each of its own type.
    if not is_union(field_meta.annotation) and not is_union(unwrap_annotation(field_meta.annotation)):
        return field_meta
    # The bounds are stated on each type of the union, never on the union.
    bounds = _bounds(constraints=next(child.constraints or {} for child in children if child.annotation is int))
    left_out = float if holds_whole_number_inside(facts=bounds) else int
    narrowed_field_meta = copy.copy(field_meta)
    narrowed_field_meta.children = [child for child in children if child.annotation is not left_out]
    return narrowed_field_meta


class _FactoryPartsKept:
    """Keeps what polyfactory makes again for every field and every nested object a factory builds, on the factory class.

    Polyfactory builds its provider map again for every field it fills, and makes a new factory class for every nested
    object it builds, configured from the enclosing factory. Both are kept on the factory class itself, so they go with
    the class, and are made again when what they are made of changes: the factory's Faker and random instances, its
    extra providers, or the providers registered on every factory. Polyfactory only reads the map, so the same one is
    handed to every caller. Mixed in before `ModelFactory`. `_get_or_create_factory` is polyfactory's own hook, which
    polyfactory calls with `model` alone up to 3.5.0, and with the context of the build too from 3.5.1.
    """

    @classmethod
    def get_provider_map(cls) -> dict[Any, Callable[[], Any]]:
        factory_class = cast("type[BaseFactory[Any]]", cls)
        # Polyfactory's own attributes, which its provider map is made of.
        extra_providers = factory_class._extra_providers  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        made_of = (factory_class.__faker__, factory_class.__random__, extra_providers)
        registered = dict(factory_class._providers or {})  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        kept = cls.__dict__.get(_PROVIDER_MAP_ATTRIBUTE)
        if kept is not None:
            kept_made_of, kept_registered, kept_map = kept
            if all(left is right for left, right in zip(kept_made_of, made_of, strict=True)) and kept_registered == registered:
                return cast("dict[Any, Callable[[], Any]]", kept_map)
        provider_map = cast("dict[Any, Callable[[], Any]]", super().get_provider_map())  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType]
        setattr(cls, _PROVIDER_MAP_ATTRIBUTE, (made_of, registered, provider_map))
        return provider_map

    @classmethod
    def _get_or_create_factory(cls, model: type[Any], **build_context: Any) -> type[Any]:  # kw-only: ignore -- polyfactory's own hook
        # The factory polyfactory made is configured from this factory's provider map, so it is kept as long as that map is.
        provider_map = cls.get_provider_map()
        kept_factories: dict[type[Any], tuple[dict[Any, Callable[[], Any]], type[Any]]] | None = cls.__dict__.get(_NESTED_FACTORIES_ATTRIBUTE)
        if kept_factories is None:
            kept_factories = {}
            setattr(cls, _NESTED_FACTORIES_ATTRIBUTE, kept_factories)
        kept = kept_factories.get(model)
        if kept is not None and kept[0] is provider_map:
            return kept[1]
        factory = cast("type[Any]", super()._get_or_create_factory(model=model, **build_context))  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType]
        kept_factories[model] = (provider_map, factory)
        return factory


# The attribute of a factory class keeping its provider map (`_FactoryPartsKept`).
_PROVIDER_MAP_ATTRIBUTE = "__pipelex_provider_map__"

# The attribute of a factory class keeping the factories polyfactory made for the objects nested in its own (`_FactoryPartsKept`).
_NESTED_FACTORIES_ATTRIBUTE = "__pipelex_nested_factories__"

# The attribute of a model class keeping the dry-run factories made for it (`DryRunFactory.make_dry_run_factory`).
_DRY_RUN_FACTORIES_ATTRIBUTE = "__pipelex_dry_run_factories__"


# How many fields of a mock object one item of the dry run's budget covers. Each field is a value the dry run builds and
# holds, so an object with more fields counts as several items, while one of an ordinary number of fields counts as one.
MOCK_FIELDS_PER_ITEM = 20


def mock_item_count(*, model_class: type[BaseModel]) -> int:
    """How many items of the dry run's budget one mock object of a class counts as, the objects nested in it left out: one
    for every `MOCK_FIELDS_PER_ITEM` of its fields, the last ones rounded up, and one at least.
    """
    return max(1, math.ceil(len(model_class.model_fields) / MOCK_FIELDS_PER_ITEM))


class _MockCounting:
    """Counts each object a factory builds against the dry run's budget of mock items, before it builds it.

    A builder spends one item for each top-level mock it asks a factory for, while the factory fills every field of the
    object, optional ones included, with a nested object of the field's class, at any depth and in every list: a few lines
    of a concept structure nesting its classes make one mock hold thousands of objects. So every nested factory spends
    the items of each object it builds (`mock_item_count`), and the factory of a top-level mock those past the one its
    builder spent: a mock object counts as many items as it holds objects, and more for those with many fields. Mixed in
    before `ModelFactory`, never a polyfactory base factory itself, which polyfactory would pick for every model of the
    process.
    """

    __model__: type[BaseModel]

    # The items the caller asking for an object spent on it already.
    _nb_items_spent_by_builder: int = 0

    @classmethod
    def build(cls, *args: Any, **kwargs: Any) -> Any:
        nb_items = mock_item_count(model_class=cls.__model__) - cls._nb_items_spent_by_builder
        if nb_items > 0:
            spend_dry_run_mock_items(count=nb_items, slot=f"a dry run's mock '{cls.__model__.__name__}' object")
        return super().build(*args, **kwargs)  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType,reportUnknownVariableType]


class DryRunFactory:
    """Factory for creating mock objects during dry runs.

    Automatically detects format constraints from Pydantic Field definitions using
    the `mock_format` key in `json_schema_extra`. Supported formats:
    - "snake_case": Generates values like "mock_abcd"
    - "pascal_case": Generates values like "MockAbcd"

    Example Field definition:
        domain_code: str = Field(
            description="Domain code",
            json_schema_extra={"mock_format": "snake_case"}
        )
    """

    @classmethod
    def generate_snake_case_code(cls) -> str:
        """Generate a valid snake_case code for dry run mocks."""
        suffix = "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))
        return f"mock_{suffix}"

    @classmethod
    def generate_pascal_case_code(cls) -> str:
        """Generate a valid PascalCase code for dry run mocks."""
        suffix = "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))
        return f"Mock{suffix.capitalize()}"

    @classmethod
    def generate_concept_ref(cls) -> str:
        """Generate a valid concept reference for dry run mocks.

        Format: snake_case.PascalCase (e.g., mock_domain.MockConcept)
        """
        return f"{cls.generate_snake_case_code()}.{cls.generate_pascal_case_code()}"

    @classmethod
    def generate_dict_snake_key_pascal_value(cls, *, num_items: int = 2) -> dict[str, str]:
        """Generate a dict with snake_case keys and PascalCase values."""
        result: dict[str, str] = {}
        for _ in range(num_items):
            key = cls.generate_snake_case_code()
            value = cls.generate_pascal_case_code()
            result[key] = value
        return result

    @staticmethod
    def _main_pipe_from_pipe_dict(  # kw-only: ignore -- polyfactory PostGenerated invokes it positionally
        _field_name: str,
        values: dict[str, Any],
    ) -> str:
        """PostGenerated callback that picks a key from the pipe dict for main_pipe."""
        pipe_dict: dict[str, Any] | None = values.get("pipe")
        if pipe_dict and len(pipe_dict) > 0:
            pipe_keys: list[str] = list(pipe_dict.keys())
            return MOCK_RANDOM.choice(pipe_keys)
        # Fallback to a mock value if pipe dict is empty/not available
        return "mock_" + "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))

    @classmethod
    def generate_dict_single_extract_input(cls) -> dict[str, str]:
        """Generate a dict with a single entry for PipeExtract inputs.

        The key is snake_case and the value is either 'Image' or 'Document'.
        """
        key = cls.generate_snake_case_code()
        value = MOCK_RANDOM.choice(["Image", "Document"])
        return {key: value}

    @classmethod
    def generate_mock_image_url(cls) -> str:
        """Pick one of the configured dry-run image URLs, the ones the dry image generation returns too."""
        return MOCK_RANDOM.choice(get_config().inference.dry_run.image_urls)

    @classmethod
    def generate_mock_document_url(cls) -> str:
        """The data URL of a blank one-page PDF."""
        return MOCK_DOCUMENT_DATA_URL

    @classmethod
    def generate_mock_audio_url(cls) -> str:
        """The data URL of a tenth of a second of silence, as a WAV recording."""
        return MOCK_AUDIO_DATA_URL

    @classmethod
    def generate_mock_audio_duration(cls) -> float:
        """The length of the recording every mocked audio carries."""
        return MOCK_AUDIO_DURATION_SECONDS

    @classmethod
    def generate_mock_transcript_segments(cls, *, segment_class: type[BaseModel] | None) -> list[Any]:
        """The segments of a mocked transcript: what one producer telling no speakers apart and reporting no times gives.

        Each segment is an instance of the segment class the transcript's own `segments` field names, so the mock holds
        segment objects however the transcript is built: validated, or assembled by `model_construct`, which validates
        nothing and would leave a mapping as a mapping. A transcript class rebuilt from a JSON schema names its own
        rebuilt copy of the segment class, and gets instances of that copy. Only a `segments` field naming no model
        class, which no transcript class has, gets plain mappings.
        """
        if segment_class is None:
            return [{"text": segment_text} for segment_text in _MOCK_TRANSCRIPT_SEGMENT_TEXTS]
        return [segment_class(text=segment_text) for segment_text in _MOCK_TRANSCRIPT_SEGMENT_TEXTS]

    @staticmethod
    def _segment_class_of(*, transcript_class: type[BaseModel]) -> type[BaseModel] | None:
        """The model class a transcript class's `segments` field holds a list of, or None when it names no model class."""
        segments_annotation = transcript_class.model_fields["segments"].annotation
        for item_annotation in get_args(segments_annotation):
            if isinstance(item_annotation, type) and issubclass(item_annotation, BaseModel):
                return item_annotation
        return None

    @staticmethod
    def _transcript_text_from_segments(  # kw-only: ignore -- polyfactory PostGenerated invokes it positionally
        _field_name: str,
        values: dict[str, Any],
    ) -> str:
        """PostGenerated callback giving a mocked transcript the text its segments rebuild, as a transcript must."""
        segments: list[Any] = values.get("segments") or []
        segment_texts: list[str] = []
        for segment in segments:
            if isinstance(segment, BaseModel):
                segment_texts.append(str(getattr(segment, "text", "")))
            elif isinstance(segment, dict):
                segment_texts.append(str(cast("dict[str, Any]", segment).get("text", "")))
        return "".join(segment_texts)

    @staticmethod
    def _segment_end_after_start(  # kw-only: ignore -- polyfactory PostGenerated invokes it positionally
        _field_name: str,
        values: dict[str, Any],
    ) -> float | None:
        """PostGenerated callback giving a mocked segment an end no earlier than its start, as a segment must."""
        start_seconds = values.get("start_seconds")
        if not isinstance(start_seconds, (int, float)):
            return None
        return float(start_seconds) + 1.0

    @classmethod
    def _transcript_providers(cls, *, object_class: type[BaseModel]) -> dict[str, Any]:
        """Give a mocked transcript segments that rebuild its text, and a mocked segment times in order.

        Left to polyfactory, a transcript's text and its segments' texts are unrelated random strings, and a segment's
        two times are drawn apart, so the mock would break the rules a transcript holds (`TranscriptContent`). A copy
        rebuilt from a JSON schema keeps no validator, and is matched by name as a file class is.
        """
        if cls._is_named_class(object_class=object_class, model_class=TranscriptContent, field_name="segments"):
            return {
                "segments": Use(cls.generate_mock_transcript_segments, segment_class=cls._segment_class_of(transcript_class=object_class)),
                "text": PostGenerated(cls._transcript_text_from_segments),
            }
        if cls._is_named_class(object_class=object_class, model_class=TranscriptSegmentContent, field_name="text"):
            return {"end_seconds": PostGenerated(cls._segment_end_after_start)}
        return {}

    @classmethod
    def _is_named_class(cls, *, object_class: type[BaseModel], model_class: type[BaseModel], field_name: str) -> bool:
        """Whether a class is the model class, a subclass of it, or a copy of it rebuilt from a JSON schema.

        A worker that runs a dry model call out of process gets no class, only the output's JSON
        schema, and rebuilds the classes from it: the nested class it builds is no subclass of the
        real one, but it keeps the real one's name, which the schema carries as the definition's
        title, and its fields, of which ``field_name`` is one the real class always has.
        """
        if issubclass(object_class, model_class):
            return True
        return object_class.__name__ == model_class.__name__ and field_name in object_class.model_fields

    @classmethod
    def _file_url_providers(cls, *, object_class: type[BaseModel]) -> dict[str, Any]:
        """Give a mocked image, document or audio a URL that is neither a local path nor a storage key.

        Left to polyfactory, a file's ``url`` is a random string, which ``resolve_uri`` takes for a
        local path. A run with a read scope refuses to read a local path, and it checks before the
        dry-run branch, so a dry run on such a run would refuse its own mocks: a mocked input, or an
        image inside a structure a dry model call returned. An https URL or a data URL is read by
        nobody's leave, so it is what a mock carries.
        """
        if cls._is_named_class(object_class=object_class, model_class=ImageContent, field_name="url"):
            return {"url": Use(cls.generate_mock_image_url)}
        if cls._is_named_class(object_class=object_class, model_class=DocumentContent, field_name="url"):
            return {"url": Use(cls.generate_mock_document_url)}
        if cls._is_named_class(object_class=object_class, model_class=AudioContent, field_name="url"):
            # A mock is a recording, never generated speech: `source_text` marks speech a producer synthesized.
            return {
                "url": Use(cls.generate_mock_audio_url),
                "mime_type": Use(cls._mock_audio_mime_type),
                "duration_seconds": Use(cls.generate_mock_audio_duration),
                "source_text": Use(cls._no_value),
            }
        if cls._is_stored_value_class(object_class=object_class):
            # A text, HTML or JSON value is mocked inline: it holds its value or a URL, never both, and polyfactory
            # fills every optional field, so the reference's fields are pinned to None.
            return {field_name: Use(cls._no_value) for field_name in STORED_VALUE_REFERENCE_FIELDS}
        return {}

    @classmethod
    def _no_value(cls) -> None:
        return None

    @classmethod
    def _mock_audio_mime_type(cls) -> str:
        return "audio/wav"

    @classmethod
    def _is_stored_value_class(cls, *, object_class: type[BaseModel]) -> bool:
        """Whether a class holds a value that may be stored, or is a copy of such a class rebuilt from a JSON schema.

        A rebuilt copy keeps no validator and no base class, and its name is the one the schema carries as the
        definition's title: a concept refining `Text` is rebuilt under the concept's own name, never `TextContent`. What
        it keeps is its fields as the native class declares them, the description of each included, which the standard
        pins with the native concept and the schema carries verbatim. So a copy, of a native class or of a refinement of
        one at any depth, is told by declaring the value field of a stored-value class and the reference's fields beside
        it as that class does: under the same descriptions, each admitting None, so pinning the reference's fields to
        None is valid for the copy. A user's structure that merely names its fields `text`, `url`, `size`, `mime_type`
        and `preview` describes them as its own, and keeps the values polyfactory gives it. Only a structure copying the
        native declarations, descriptions included, is mocked inline, its reference's fields None, which it accepts.
        """
        if issubclass(object_class, StoredValueContent):
            return True
        model_fields = object_class.model_fields
        for stored_value_class in _STORED_VALUE_CONTENT_CLASSES:
            native_fields = stored_value_class.model_fields
            if all(
                field_name in model_fields
                and model_fields[field_name].description == native_fields[field_name].description
                and cls._admits_none(field_info=model_fields[field_name])
                for field_name in (stored_value_class.value_field_name, *STORED_VALUE_REFERENCE_FIELDS)
            ):
                return True
        return False

    @classmethod
    def _admits_none(cls, *, field_info: FieldInfo) -> bool:
        """Whether a field's annotation admits None, as `X | None` or `Optional[X]` does."""
        return type(None) in get_args(field_info.annotation)

    @classmethod
    def _get_examples_from_field(cls, field_info: FieldInfo) -> list[Any] | None:
        """Extract examples from a field's definition.

        Returns the examples list if present, None otherwise.
        """
        if hasattr(field_info, "examples") and field_info.examples:
            return list(field_info.examples)
        # A field that may hold nothing wraps its constrained type in a union, `Annotated[str, ...] | None`, so the
        # examples and the format of its contract facts sit on the union's annotated arm, not on the field itself.
        arm_infos = [
            metadata
            for arm in _union_arms(annotation=field_info.annotation)
            if get_origin(arm) is typing.Annotated
            for metadata in get_args(arm)[1:]
            if isinstance(metadata, FieldInfo)
        ]
        for arm_info in arm_infos:
            if arm_info.examples:
                return list(arm_info.examples)
        return None

    @classmethod
    def _detect_contract_fact_providers(cls, *, object_class: type[BaseModel]) -> dict[str, Callable[[], Any]]:
        """Providers for the fields whose contract facts polyfactory cannot honour alone (`contract_fact_mocks.mock_provider`).

        The facts ride the constrained annotation's metadata (`ContractFactsMetadata`): on the field itself, or on the
        annotated arm of the union a field that may hold nothing wraps it in.
        """
        providers: dict[str, Callable[[], Any]] = {}
        for field_name, field_info in object_class.model_fields.items():
            sites: list[tuple[Any, dict[str, Any] | None]] = [(field_info.annotation, contract_facts_of(metadata=field_info.metadata))]
            for arm in _union_arms(annotation=field_info.annotation):
                if get_origin(arm) is typing.Annotated:
                    arm_args = get_args(arm)
                    sites.append((arm_args[0], contract_facts_of(metadata=arm_args[1:])))
            for annotation, facts in sites:
                if facts is None:
                    continue
                provider = mock_provider(annotation=annotation, facts=facts)
                if provider is not None:
                    providers[field_name] = provider
                    break
            if field_name in providers:
                continue
            container_provider = _container_provider(annotation=field_info.annotation, metadata=list(field_info.metadata))
            if container_provider is not None:
                providers[field_name] = container_provider
        return providers

    @classmethod
    def _get_mock_format_from_field(cls, field_info: FieldInfo) -> MockFormat | None:
        """Extract mock_format from a field's json_schema_extra.

        Args:
            field_info: The Pydantic FieldInfo object

        Returns:
            The MockFormat enum value if specified and valid, None otherwise
        """
        extra = field_info.json_schema_extra
        if extra is None:
            return None

        if isinstance(extra, dict):
            mock_format: Any = extra.get("mock_format")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(mock_format, MockFormat):
                return mock_format
            if isinstance(mock_format, str):
                try:
                    return MockFormat(mock_format)
                except ValueError:
                    return None

        return None

    @classmethod
    def _detect_examples_constraints(cls, object_class: type[BaseModelTypeVar]) -> dict[str, list[Any]]:
        """Detect fields with examples and return mapping of field_name -> examples list."""
        result: dict[str, list[Any]] = {}
        for field_name, field_info in object_class.model_fields.items():
            examples = cls._get_examples_from_field(field_info)
            if examples:
                result[field_name] = examples
        return result

    @classmethod
    def _get_literal_values_from_annotation(cls, annotation: Any) -> tuple[Any, ...] | None:
        """Extract Literal values from a type annotation, handling Optional wrapping.

        Args:
            annotation: The type annotation to inspect

        Returns:
            Tuple of literal values if the annotation is a Literal type, None otherwise
        """
        origin = get_origin(annotation)
        args = get_args(annotation)

        # Direct Literal type: Literal["a", "b", "c"]
        if origin is typing.Literal:
            return args

        # Optional[Literal[...]] or Literal[...] | None: unwrap and check inner type
        if origin is Union or origin is types.UnionType:
            non_none_args = [arg for arg in args if arg is not type(None)]
            if len(non_none_args) == 1:
                return cls._get_literal_values_from_annotation(non_none_args[0])

        return None

    @classmethod
    def _detect_literal_fields(cls, object_class: type[BaseModel]) -> dict[str, tuple[Any, ...]]:
        """Detect fields with Literal type annotations and return their valid values.

        Args:
            object_class: The Pydantic model class to scan

        Returns:
            Dict mapping field names to their tuple of valid Literal values
        """
        result: dict[str, tuple[Any, ...]] = {}
        for field_name, field_info in object_class.model_fields.items():
            annotation = field_info.annotation
            if annotation is None:
                continue
            literal_values = cls._get_literal_values_from_annotation(annotation)
            if literal_values:
                result[field_name] = literal_values
        return result

    @staticmethod
    def _make_example_picker(examples: list[Any]) -> Callable[[], Any]:
        """Create a closure that picks a random example from the list."""

        def picker() -> Any:
            return MOCK_RANDOM.choice(examples)

        return picker

    @classmethod
    def _find_nested_base_model_classes(
        cls,
        object_class: type[BaseModel],
        *,
        visited: set[type[BaseModel]] | None = None,
    ) -> set[type[BaseModel]]:
        """Recursively find all nested BaseModel classes in a model's field annotations.

        Args:
            object_class: The Pydantic model class to scan
            visited: Set of already visited classes to avoid infinite recursion

        Returns:
            Set of all nested BaseModel classes found
        """
        if visited is None:
            visited = set()

        if object_class in visited:
            return set()

        visited.add(object_class)
        nested_classes: set[type[BaseModel]] = set()

        for field_info in object_class.model_fields.values():
            annotation = field_info.annotation
            if annotation is None:
                continue

            # Extract types from complex annotations (Union, List, Dict, etc.)
            types_to_check = cls._extract_types_from_annotation(annotation)

            for type_to_check in types_to_check:
                if isinstance(type_to_check, type) and issubclass(type_to_check, BaseModel) and type_to_check not in visited:
                    nested_classes.add(type_to_check)
                    # Recursively find nested classes
                    nested_classes.update(cls._find_nested_base_model_classes(type_to_check, visited=visited))

        return nested_classes

    @classmethod
    def _extract_types_from_annotation(cls, annotation: Any) -> list[Any]:
        """Extract all concrete types from a type annotation.

        Handles Union, List, Dict, and other generic types.
        """
        result: list[Any] = []
        origin = get_origin(annotation)

        if origin is None:
            # Simple type, not a generic
            result.append(annotation)
        else:
            # Generic type, extract args
            args = get_args(annotation)
            for arg in args:
                result.extend(cls._extract_types_from_annotation(arg))

        return result

    @classmethod
    def _create_nested_factory(
        cls,
        nested_class: type[BaseModel],
    ) -> type[ModelFactory[Any]]:
        """Create a factory for a nested BaseModel class with examples enabled, each object it builds counting against the
        dry run's budget of mock items (`_MockCounting`).
        """
        # Build class attributes for the nested factory
        class_attrs: dict[str, Any] = {
            "__model__": nested_class,
            "__use_examples__": True,
            "__allow_none_optionals__": False,
        }
        class_attrs.update(cls._file_url_providers(object_class=nested_class))
        class_attrs.update(cls._transcript_providers(object_class=nested_class))
        # Detect fields with examples and create providers
        fields_with_examples = cls._detect_examples_constraints(nested_class)  # type: ignore[arg-type]
        for field_name, examples in fields_with_examples.items():
            if field_name in nested_class.model_fields:
                class_attrs[field_name] = Use(cls._make_example_picker(examples))

        # Detect format constraints
        detected_formats = cls._detect_format_constraints(nested_class)  # type: ignore[arg-type]

        for field_name in detected_formats[MockFormat.SNAKE_CASE]:
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls.generate_snake_case_code)

        for field_name in detected_formats[MockFormat.PASCAL_CASE]:
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls.generate_pascal_case_code)

        for field_name in detected_formats[MockFormat.CONCEPT_REF]:
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls.generate_concept_ref)

        for field_name in detected_formats[MockFormat.IGNORE]:
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Ignore()

        for field_name in detected_formats[MockFormat.DICT_SNAKE_KEY_PASCAL_VALUE]:
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls.generate_dict_snake_key_pascal_value)

        for field_name in detected_formats[MockFormat.DICT_SINGLE_EXTRACT_INPUT]:
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls.generate_dict_single_extract_input)

        # Fields whose contract facts polyfactory cannot honour alone take a provider, after the authored examples and mock formats
        for field_name, provider in cls._detect_contract_fact_providers(object_class=nested_class).items():
            if field_name not in class_attrs:
                class_attrs[field_name] = Use(provider)

        # Add Literal type providers (fields with choices)
        literal_fields = cls._detect_literal_fields(nested_class)
        for field_name, literal_values in literal_fields.items():
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls._make_example_picker(list(literal_values)))

        # Create the factory class using ModelFactory directly
        factory: type[ModelFactory[Any]] = type(
            f"DryRunFactory_{nested_class.__name__}",
            (_MockCounting, _FactoryPartsKept, _SeededUsableValues, ModelFactory),
            class_attrs,
        )
        return factory

    @classmethod
    def _detect_format_constraints(cls, object_class: type[BaseModelTypeVar]) -> dict[MockFormat, set[str]]:
        """Detect format constraints from model field definitions.

        Scans all fields for json_schema_extra containing mock_format.

        Args:
            object_class: The Pydantic model class to scan

        Returns:
            Dict mapping MockFormat values to sets of field names
        """
        result: dict[MockFormat, set[str]] = {mock_format: set() for mock_format in MockFormat}

        for field_name, field_info in object_class.model_fields.items():
            mock_format = cls._get_mock_format_from_field(field_info)
            if mock_format is not None:
                result[mock_format].add(field_name)

        return result

    @classmethod
    def build_mock(cls, factory: type[ModelFactory[BaseModelTypeVar]], /, **build_values: Any) -> BaseModelTypeVar:
        """Build one mock from a factory of `make_dry_run_factory`: the one place that does.

        The factory is given by position alone, since a pinned field may bear any name, `factory` included.

        A class whose validator refuses its mock is given a few others, in fixed other orders (`first_accepted_mock`), so
        whether it gets one is the same on every dry run.

        Raises:
            DryRunMockBuildError: The class refuses every mock it is given, or polyfactory cannot make a value of a field.
        """
        class_name = factory.__model__.__name__  # pyright: ignore[reportGeneralTypeIssues]
        with ensured_mock_draws(type_name=class_name):
            try:
                return first_accepted_mock(build=lambda: factory.build(**build_values), refusal=ValidationError)
            except (ValidationError, FactoryException) as exc:
                raise DryRunMockBuildError.for_object_class(class_name) from exc

    @classmethod
    def make_dry_run_factory(
        cls,
        object_class: type[BaseModelTypeVar],
        *,
        snake_case_field_names: set[str] | None = None,
        pascal_case_field_names: set[str] | None = None,
    ) -> type[ModelFactory[BaseModelTypeVar]]:
        """The ModelFactory with field-specific providers for dry run mocks of a class, made once per class and field names.

        Automatically detects format constraints from Field definitions using
        json_schema_extra={"mock_format": "snake_case"|"pascal_case"|"ignore"|...}.
        Explicit field name sets take precedence over auto-detected constraints.

        The factory is kept on the model class itself, keyed by the two sets of field names, so a mock of the same class
        reuses it and it is released with the class, a library's class with its library. A factory holds no state of a
        build: every value it draws is drawn when it builds, from the seed of the mock being built (`mock_draws`).

        Args:
            object_class: The Pydantic model class to create a factory for
            snake_case_field_names: Field names that require snake_case format (overrides auto-detection)
            pascal_case_field_names: Field names that require PascalCase format (overrides auto-detection)

        Returns:
            A configured ModelFactory class
        """
        factory_key = (frozenset(snake_case_field_names or ()), frozenset(pascal_case_field_names or ()))
        kept_factories: dict[tuple[frozenset[str], frozenset[str]], type[ModelFactory[Any]]] | None = object_class.__dict__.get(
            _DRY_RUN_FACTORIES_ATTRIBUTE
        )
        if kept_factories is None:
            kept_factories = {}
            setattr(object_class, _DRY_RUN_FACTORIES_ATTRIBUTE, kept_factories)
        kept_factory = kept_factories.get(factory_key)
        if kept_factory is None:
            kept_factory = cls._build_dry_run_factory(
                object_class,
                snake_case_field_names=snake_case_field_names,
                pascal_case_field_names=pascal_case_field_names,
            )
            kept_factories[factory_key] = kept_factory
        return cast("type[ModelFactory[BaseModelTypeVar]]", kept_factory)

    @classmethod
    def _build_dry_run_factory(
        cls,
        object_class: type[BaseModelTypeVar],
        *,
        snake_case_field_names: set[str] | None,
        pascal_case_field_names: set[str] | None,
    ) -> type[ModelFactory[BaseModelTypeVar]]:
        """Build the factory `make_dry_run_factory` keeps."""
        # Auto-detect format constraints from field definitions
        detected_formats = cls._detect_format_constraints(object_class)

        # Merge explicit field names with auto-detected ones (explicit takes precedence)
        detected_snake_case: set[str] = detected_formats[MockFormat.SNAKE_CASE]
        detected_pascal_case: set[str] = detected_formats[MockFormat.PASCAL_CASE]
        all_snake_case = detected_snake_case | (snake_case_field_names or set())
        all_pascal_case = detected_pascal_case | (pascal_case_field_names or set())

        # Build class attributes dict with field providers
        class_attrs: dict[str, Any] = {
            "__model__": object_class,
            "_nb_items_spent_by_builder": 1,
            "__check_model__": True,
            "__use_examples__": True,
            "__allow_none_optionals__": False,
        }
        class_attrs.update(cls._file_url_providers(object_class=object_class))
        class_attrs.update(cls._transcript_providers(object_class=object_class))

        # Add snake_case providers
        for field_name in all_snake_case:
            if field_name in object_class.model_fields:
                class_attrs[field_name] = Use(cls.generate_snake_case_code)

        # Add PascalCase providers
        for field_name in all_pascal_case:
            if field_name in object_class.model_fields:
                class_attrs[field_name] = Use(cls.generate_pascal_case_code)

        # Add concept ref providers (snake_case@PascalCase)
        for field_name in detected_formats[MockFormat.CONCEPT_REF]:
            if field_name in object_class.model_fields:
                class_attrs[field_name] = Use(cls.generate_concept_ref)

        # Add Ignore for fields that should be None/default
        for field_name in detected_formats[MockFormat.IGNORE]:
            if field_name in object_class.model_fields:
                class_attrs[field_name] = Ignore()

        # Add dict with snake_case keys and PascalCase values providers
        for field_name in detected_formats[MockFormat.DICT_SNAKE_KEY_PASCAL_VALUE]:
            if field_name in object_class.model_fields:
                class_attrs[field_name] = Use(cls.generate_dict_snake_key_pascal_value)

        # Add single extract input dict providers
        for field_name in detected_formats[MockFormat.DICT_SINGLE_EXTRACT_INPUT]:
            if field_name in object_class.model_fields:
                class_attrs[field_name] = Use(cls.generate_dict_single_extract_input)

        # Detect fields with examples and create providers that pick from them
        fields_with_examples = cls._detect_examples_constraints(object_class)
        for field_name, examples in fields_with_examples.items():
            if field_name in object_class.model_fields and field_name not in class_attrs:
                # Create a closure to capture the specific examples list
                class_attrs[field_name] = Use(cls._make_example_picker(examples))

        # Fields whose contract facts polyfactory cannot honour alone take a provider that does, after the authored examples
        for field_name, provider in cls._detect_contract_fact_providers(object_class=object_class).items():
            if field_name not in class_attrs:
                class_attrs[field_name] = Use(provider)

        # Add Literal type providers (fields with choices like Literal["a", "b", "c"])
        literal_fields = cls._detect_literal_fields(object_class)
        for field_name, literal_values in literal_fields.items():
            if field_name in object_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls._make_example_picker(list(literal_values)))

        # Add cross-field dependencies using PostGenerated
        # For models with main_pipe that must reference a key in pipe dict
        if "main_pipe" in object_class.model_fields and "pipe" in object_class.model_fields:
            class_attrs["main_pipe"] = PostGenerated(cls._main_pipe_from_pipe_dict)

        # Find all nested BaseModel classes and create factories for them
        nested_classes = cls._find_nested_base_model_classes(object_class)  # type: ignore[arg-type]
        nested_factories: dict[Any, type[BaseFactory[Any]]] = {}
        for nested_class in nested_classes:
            nested_factory = cls._create_nested_factory(nested_class)
            nested_factories[nested_class] = nested_factory

        # Register nested factories using __base_factory_overrides__ attribute
        # This tells polyfactory to use our custom factories for these model types.
        # Every nested factory gets the same map: polyfactory consults the overrides of the factory
        # building the enclosing model and never passes them down, so without this a model nested
        # two levels deep was built by a plain factory, with none of the providers above.
        if nested_factories:
            class_attrs["__base_factory_overrides__"] = nested_factories
            for registered_factory in nested_factories.values():
                registered_factory.__base_factory_overrides__ = nested_factories

        # Dynamically create the factory class using ModelFactory as the parent
        dry_run_factory: type[ModelFactory[BaseModelTypeVar]] = type(  # type: ignore[assignment]
            f"DryRunFactory_{object_class.__name__}",
            (_MockCounting, _FactoryPartsKept, _SeededUsableValues, ModelFactory),
            class_attrs,
        )

        return dry_run_factory


def _union_arms(*, annotation: Any) -> tuple[Any, ...]:
    """The arms of a union annotation, `X | None` included, or nothing for any other annotation, a container's above all."""
    if get_origin(annotation) in {Union, types.UnionType}:
        return get_args(annotation)
    return ()


def _value_provider(*, annotation: Any, metadata: list[Any]) -> Callable[[], Any] | None:
    """A provider for a value whose facts, or whose items' facts at any depth, polyfactory cannot honour, else `None`.

    `metadata` is the site's own, such as a container's least and greatest lengths.
    """
    if get_origin(annotation) is typing.Annotated:
        annotation_args = get_args(annotation)
        facts = contract_facts_of(metadata=annotation_args[1:])
        if facts is not None:
            provider = mock_provider(annotation=annotation_args[0], facts=facts)
            if provider is not None:
                return provider
        return _value_provider(annotation=annotation_args[0], metadata=[*metadata, *annotation_args[1:]])
    union_arms = _union_arms(annotation=annotation)
    if union_arms:
        for arm in union_arms:
            if arm is not type(None):
                arm_provider = _value_provider(annotation=arm, metadata=[])
                if arm_provider is not None:
                    return arm_provider
        return None
    return _container_provider(annotation=annotation, metadata=metadata)


def _item_count(*, metadata: list[Any]) -> int:
    """The fewest items a container's lengths allow, one at least unless its greatest length is zero."""
    metadata = [*metadata, *(constraint for item in metadata if isinstance(item, FieldInfo) for constraint in item.metadata)]
    least_items: int = max([1, *(getattr(item, "min_length", None) or 0 for item in metadata)])
    greatest_lengths: list[int] = [greatest for item in metadata if (greatest := getattr(item, "max_length", None)) is not None]
    return min([least_items, *greatest_lengths])


def _container_provider(*, annotation: Any, metadata: list[Any]) -> Callable[[], Any] | None:
    """A provider for a list, a set, a tuple or a dictionary whose items carry contract facts at any depth, else `None`.

    Polyfactory fills such items with values the facts' validator refuses, as it does for a class rebuilt from the schema of
    a `list[datetime]` or a `list[list[UUID]]`, whose items rebuild as formatted texts. The container holds the fewest items
    its own lengths allow. A set of formatted texts is filled from one sample, so a set that must hold several stays short.
    """
    if get_origin(annotation) is typing.Annotated or _union_arms(annotation=annotation):
        return _value_provider(annotation=annotation, metadata=metadata)
    origin = get_origin(annotation)
    item_args = get_args(annotation)
    item_count = _item_count(metadata=metadata)
    if origin in {list, set, frozenset} and len(item_args) == 1:
        item_provider = _value_provider(annotation=item_args[0], metadata=[])
        if item_provider is None:
            return None
        provide_item: Callable[[], Any] = item_provider
        if origin is list:
            return lambda: [provide_item() for _ in range(item_count)]
        container_type = cast("Callable[[list[Any]], Any]", origin)
        return lambda: container_type(_distinct_values(draw=provide_item, count=item_count))
    if origin is tuple and len(item_args) == 2 and item_args[1] is Ellipsis:
        element_provider = _value_provider(annotation=item_args[0], metadata=[])
        if element_provider is None:
            return None
        provide_element: Callable[[], Any] = element_provider
        return lambda: tuple(provide_element() for _ in range(item_count))
    if origin is tuple and item_args:
        # A tuple of a fixed length is provided only when each of its elements is.
        fixed_providers = [_value_provider(annotation=item_arg, metadata=[]) for item_arg in item_args]
        if all(fixed_provider is None for fixed_provider in fixed_providers):
            return None
        element_providers: list[Callable[[], Any]] = [
            fixed_provider or _polyfactory_provider(annotation=item_arg) for fixed_provider, item_arg in zip(fixed_providers, item_args, strict=True)
        ]
        return lambda: tuple(provide_fixed() for provide_fixed in element_providers)
    if origin is dict and len(item_args) == 2:
        value_provider = _value_provider(annotation=item_args[1], metadata=[])
        if value_provider is None:
            return None
        provide_value: Callable[[], Any] = value_provider
        key_annotation = item_args[0]
        if get_origin(key_annotation) is typing.Literal:
            literal_keys = list(get_args(key_annotation))[:item_count]
            return lambda: {literal_key: provide_value() for literal_key in literal_keys}
        key_provider = _value_provider(annotation=key_annotation, metadata=[])
        if key_provider is not None:
            provide_key: Callable[[], Any] = key_provider
            return lambda: {key: provide_value() for key in _distinct_values(draw=provide_key, count=item_count)}
        return lambda: {f"key_{index_item}": provide_value() for index_item in range(item_count)}
    return None


def _polyfactory_provider(*, annotation: Any) -> Callable[[], Any]:
    """A provider of polyfactory's own values for an element that carries no facts, beside one that does in a tuple."""
    element_model = create_model("TupleElement", value=(annotation, ...))
    element_factory = cast(
        "type[ModelFactory[Any]]", type("DryRunFactory_TupleElement", (_SeededUsableValues, ModelFactory), {"__model__": element_model})
    )

    def element() -> Any:
        return element_factory.build().model_dump()["value"]

    return element
