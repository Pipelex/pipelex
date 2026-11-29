import base64
import random
import string
import types
import typing
from collections.abc import Callable
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Union, cast, get_args, get_origin

from polyfactory.factories.pydantic_factory import ModelFactory
from polyfactory.fields import Ignore, PostGenerated, Use
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from pipelex.cogt.content_generation.contract_fact_mocks import mock_provider
from pipelex.config import get_config
from pipelex.core.concepts.contract_fact_projection import contract_facts_of
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.stored_value_content import STORED_VALUE_REFERENCE_FIELDS, StoredValueContent
from pipelex.core.stuffs.text_content import TextContent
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
        suffix = "".join(random.choices(string.ascii_lowercase, k=4))
        return f"mock_{suffix}"

    @classmethod
    def generate_pascal_case_code(cls) -> str:
        """Generate a valid PascalCase code for dry run mocks."""
        suffix = "".join(random.choices(string.ascii_lowercase, k=4))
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
            return random.choice(pipe_keys)
        # Fallback to a mock value if pipe dict is empty/not available
        return "mock_" + "".join(random.choices(string.ascii_lowercase, k=4))

    @classmethod
    def generate_dict_single_extract_input(cls) -> dict[str, str]:
        """Generate a dict with a single entry for PipeExtract inputs.

        The key is snake_case and the value is either 'Image' or 'Document'.
        """
        key = cls.generate_snake_case_code()
        value = random.choice(["Image", "Document"])
        return {key: value}

    @classmethod
    def generate_mock_image_url(cls) -> str:
        """Pick one of the configured dry-run image URLs, the ones the dry image generation returns too."""
        return random.choice(get_config().inference.dry_run.image_urls)

    @classmethod
    def generate_mock_document_url(cls) -> str:
        """The data URL of a blank one-page PDF."""
        return MOCK_DOCUMENT_DATA_URL

    @classmethod
    def _file_url_providers(cls, *, object_class: type[BaseModel]) -> dict[str, Any]:
        """Give a mocked image or document a URL that is neither a local path nor a storage key.

        Left to polyfactory, a file's ``url`` is a random string, which ``resolve_uri`` takes for a
        local path. A run with a read scope refuses to read a local path, and it checks before the
        dry-run branch, so a dry run on such a run would refuse its own mocks: a mocked input, or an
        image inside a structure a dry model call returned. An https URL or a data URL is read by
        nobody's leave, so it is what a mock carries.
        """
        if cls._is_file_class(object_class=object_class, file_class=ImageContent):
            return {"url": Use(cls.generate_mock_image_url)}
        if cls._is_file_class(object_class=object_class, file_class=DocumentContent):
            return {"url": Use(cls.generate_mock_document_url)}
        if cls._is_stored_value_class(object_class=object_class):
            # A text, HTML or JSON value is mocked inline: it holds its value or a URL, never both, and polyfactory
            # fills every optional field, so the reference's fields are pinned to None.
            return {field_name: Use(cls._no_value) for field_name in STORED_VALUE_REFERENCE_FIELDS}
        return {}

    @classmethod
    def _no_value(cls) -> None:
        return None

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
    def _is_file_class(cls, *, object_class: type[BaseModel], file_class: type[BaseModel]) -> bool:
        """Whether a class is the file class, a subclass of it, or a copy of it rebuilt from a JSON schema.

        A worker that runs a dry model call out of process gets no class, only the output's JSON
        schema, and rebuilds the classes from it: the nested file class it builds is no subclass of
        the real one, but it keeps the real one's name, which the schema carries as the definition's
        title, and its ``url`` field.
        """
        if issubclass(object_class, file_class):
            return True
        return object_class.__name__ == file_class.__name__ and "url" in object_class.model_fields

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
            for container in (field_info.annotation, *_union_arms(annotation=field_info.annotation)):
                container_provider = _container_provider(annotation=container, metadata=field_info.metadata)
                if container_provider is not None:
                    providers[field_name] = container_provider
                    break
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
            return random.choice(examples)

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
        """Create a factory for a nested BaseModel class with examples enabled."""
        # Build class attributes for the nested factory
        class_attrs: dict[str, Any] = {
            "__model__": nested_class,
            "__use_examples__": True,
            "__allow_none_optionals__": False,
        }
        class_attrs.update(cls._file_url_providers(object_class=nested_class))
        for field_name, provider in cls._detect_contract_fact_providers(object_class=nested_class).items():
            class_attrs[field_name] = Use(provider)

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

        # Add Literal type providers (fields with choices)
        literal_fields = cls._detect_literal_fields(nested_class)
        for field_name, literal_values in literal_fields.items():
            if field_name in nested_class.model_fields and field_name not in class_attrs:
                class_attrs[field_name] = Use(cls._make_example_picker(list(literal_values)))

        # Create the factory class using ModelFactory directly
        factory: type[ModelFactory[Any]] = type(
            f"DryRunFactory_{nested_class.__name__}",
            (ModelFactory,),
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
    def make_dry_run_factory(
        cls,
        object_class: type[BaseModelTypeVar],
        *,
        snake_case_field_names: set[str] | None = None,
        pascal_case_field_names: set[str] | None = None,
    ) -> type[ModelFactory[BaseModelTypeVar]]:
        """Create a ModelFactory with field-specific providers for dry run mocks.

        Automatically detects format constraints from Field definitions using
        json_schema_extra={"mock_format": "snake_case"|"pascal_case"|"ignore"|...}.
        Explicit field name sets take precedence over auto-detected constraints.

        Args:
            object_class: The Pydantic model class to create a factory for
            snake_case_field_names: Field names that require snake_case format (overrides auto-detection)
            pascal_case_field_names: Field names that require PascalCase format (overrides auto-detection)

        Returns:
            A configured ModelFactory class
        """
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
            "__check_model__": True,
            "__use_examples__": True,
            "__allow_none_optionals__": False,
        }
        class_attrs.update(cls._file_url_providers(object_class=object_class))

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

        # Fields whose contract facts polyfactory cannot honour alone take a provider that does
        for field_name, provider in cls._detect_contract_fact_providers(object_class=object_class).items():
            if field_name not in class_attrs:
                class_attrs[field_name] = Use(provider)

        # Detect fields with examples and create providers that pick from them
        fields_with_examples = cls._detect_examples_constraints(object_class)
        for field_name, examples in fields_with_examples.items():
            if field_name in object_class.model_fields and field_name not in class_attrs:
                # Create a closure to capture the specific examples list
                class_attrs[field_name] = Use(cls._make_example_picker(examples))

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
            (ModelFactory,),
            class_attrs,
        )

        return dry_run_factory


def _union_arms(*, annotation: Any) -> tuple[Any, ...]:
    """The arms of a union annotation, `X | None` included, or nothing for any other annotation, a container's above all."""
    if get_origin(annotation) in {Union, types.UnionType}:
        return get_args(annotation)
    return ()


def _item_provider(*, annotation: Any) -> Callable[[], Any] | None:
    """A provider for one item of a container whose items carry contract facts, such as a list of formatted texts."""
    if get_origin(annotation) is not typing.Annotated:
        return None
    annotation_args = get_args(annotation)
    facts = contract_facts_of(metadata=annotation_args[1:])
    if facts is None:
        return None
    return mock_provider(annotation=annotation_args[0], facts=facts)


def _container_provider(*, annotation: Any, metadata: list[Any]) -> Callable[[], Any] | None:
    """A provider for a list, a set, a tuple or a dictionary whose items carry contract facts, or `None` for any other field.

    Polyfactory fills such items with values the facts' validator refuses, as it does for a class rebuilt from the schema of
    a `list[datetime]` or a `list[UUID]`, whose items rebuild as formatted texts. The container holds the fewest items its
    own least length allows, one at least.
    """
    container_metadata = list(metadata)
    if get_origin(annotation) is typing.Annotated:
        annotation_args = get_args(annotation)
        annotation = annotation_args[0]
        container_metadata.extend(annotation_args[1:])
    origin = get_origin(annotation)
    item_args = get_args(annotation)
    least_items = max([1, *(getattr(item, "min_length", None) or 0 for item in container_metadata)])
    if origin in {list, set, frozenset} and len(item_args) == 1:
        item_provider = _item_provider(annotation=item_args[0])
        if item_provider is None:
            return None
        container_type = cast("Callable[[list[Any]], Any]", origin)
        provide_item: Callable[[], Any] = item_provider
        return lambda: container_type([provide_item() for _ in range(least_items)])
    if origin is tuple and len(item_args) == 2 and item_args[1] is Ellipsis:
        item_provider = _item_provider(annotation=item_args[0])
        if item_provider is None:
            return None
        provide_element: Callable[[], Any] = item_provider
        return lambda: tuple(provide_element() for _ in range(least_items))
    if origin is tuple and item_args:
        # A tuple of a fixed length is provided only when each of its elements carries facts.
        element_providers: list[Callable[[], Any]] = []
        for item_arg in item_args:
            element_provider = _item_provider(annotation=item_arg)
            if element_provider is None:
                return None
            element_providers.append(element_provider)
        return lambda: tuple(element_provider() for element_provider in element_providers)
    if origin is dict and len(item_args) == 2 and get_origin(item_args[0]) is not typing.Literal:
        value_provider = _item_provider(annotation=item_args[1])
        if value_provider is None:
            return None
        provide_value: Callable[[], Any] = value_provider
        return lambda: {f"key_{index_item}": provide_value() for index_item in range(least_items)}
    return None
