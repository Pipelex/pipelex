import datetime
import inspect
from collections.abc import Iterator
from typing import Any, Literal, NamedTuple, TypeAlias, cast, get_args, get_origin

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ValidationError

from pipelex.cogt.templating.template_rendering import render_template
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.non_null_any import field_admits_none
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.stored_value_content import StoredValueContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.time_content import TimeContent
from pipelex.core.stuffs.yes_no_content import YesNoContent
from pipelex.kernel.compose_ops import build_compose_context
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint, ConstructFieldBlueprint, ConstructFieldMethod
from pipelex.pipe_operators.compose.construct_work import ConstructWork
from pipelex.pipe_operators.compose.exceptions import (
    ConstructFieldBlueprintTypeError,
    StructuredContentComposerTypeError,
    StructuredContentComposerValidationError,
    StructuredContentComposerValueError,
)
from pipelex.pipe_run.missing_item_failure import values_for_a_field
from pipelex.tools.jinja2.exceptions import Jinja2TemplateSecurityError
from pipelex.tools.jinja2.jinja2_rendering import locating_template_refusal
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import find_private_path_segment, get_root_from_dotted_path
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.typing.annotation_utils import display_annotation, unwrap_optional, unwrap_optional_and_annotated
from pipelex.tools.typing.class_utils import are_classes_equivalent
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input

NativeScalarValue: TypeAlias = str | float | int | bool | datetime.date | datetime.time
"""The native Python scalar types a content wrapper can be unwrapped into."""

# The exact native scalar target types (no subclass matching: datetime is a date subclass
# and bool is an int subclass, and neither cross-kind conversion is wanted).
NATIVE_SCALAR_TARGET_TYPES: tuple[type[Any], ...] = (str, float, int, bool, datetime.date, datetime.time)


def is_str_choice(*, expected_type: Any) -> bool:
    """Whether a type annotation is a choice among strings, a `Literal` whose every value is a `str`: a `str` target."""
    if get_origin(expected_type) is not Literal:
        return False
    choices = get_args(expected_type)
    return bool(choices) and all(isinstance(choice, str) for choice in choices)


def get_structure_class(*, annotation: Any) -> type[BaseModel] | None:
    """The structure a field of this annotation holds, which a nested table of a construct builds.

    Returns:
        The class under the `Optional` shapes and `Annotated` metadata, or `None` when the field holds anything but one
        structure: a text, a list, a dict, `Any`, or a union of several types.
    """
    held_type = unwrap_optional_and_annotated(annotation=annotation)
    return held_type if inspect.isclass(held_type) and issubclass(held_type, BaseModel) else None


def list_available_fields(*, value: Any) -> list[str]:
    """The declared fields a path can name on a value, for the refusal of a segment it lacks.

    Returns:
        The names of the fields, or an empty list when the value has none to name: a plain value, a dictionary, whose keys
        are the caller's data and not part of the method, or a native holding a single value, whose fields are not parts of
        that value. A concept with only a description, whose content is a text, is among the latter.
    """
    if not isinstance(value, BaseModel) or isinstance(value, (TextContent, NumberContent, TimeContent, JSONContent)):
        return []
    return list(type(value).model_fields)


class NativeScalarExtraction(NamedTuple):
    """Result of attempting to extract a native scalar from a content wrapper.

    The explicit `matched` flag distinguishes a genuine extraction from a no-match,
    because legitimately extracted values can be falsy (False, 0, empty string).
    """

    matched: bool
    value: NativeScalarValue | None


class StructuredContentComposer:
    """Composes a StructuredContent instance from a ConstructBlueprint.

    The composer resolves each field in the blueprint according to its method:
    - FIXED: Use the literal value directly
    - FROM_VAR: Get value from working memory via path
    - TEMPLATE: Render Jinja2 template with working memory context and runtime params
    - NESTED: Recursively compose a nested StructuredContent

    Attributes:
        construct_blueprint: The blueprint defining how to compose each field
        working_memory: The working memory containing input variables
        output_class: The StructuredContent subclass to instantiate
        runtime_params: Additional runtime parameters for template context (from PipeRunParams.params)
        extra_context: Extra context values for template rendering (from PipeCompose.extra_context)
        construct_path: The key path of this construct in the method, by which a refusal locates a field of it
        construct_work: What the step has rendered and rebuilt so far, which a nested table shares with the construct holding it
    """

    def __init__(
        self,
        construct_blueprint: ConstructBlueprint,
        working_memory: WorkingMemory,
        output_class: type[StuffContent],
        templating_style: TemplatingStyle,
        runtime_params: dict[str, Any] | None = None,
        extra_context: dict[str, Any] | None = None,
        construct_path: str = "construct",
        construct_work: ConstructWork | None = None,
    ):
        self.construct_blueprint = construct_blueprint
        self.working_memory = working_memory
        self.output_class = output_class
        self.templating_style = templating_style
        self.runtime_params = runtime_params or {}
        self.extra_context = extra_context or {}
        self.construct_path = construct_path
        self.construct_work = construct_work or ConstructWork()
        # The value each `from` field read, before any conversion, by the name of the field.
        self._values_read: dict[str, object] = {}
        # Per-field record of how each field was built. Populated as fields resolve.
        # Shape per entry: {"method": ConstructFieldMethod, "rendered": str (templates only)}.
        # Nested fields record only their method; their sub-fields are not surfaced.
        self.field_resolutions: dict[str, dict[str, Any]] = {}

    def from_paths_extracting_values(self) -> frozenset[str]:
        """The `from` paths, nested constructs included, whose field extracts a value from the content it reads.

        A stored `Text`, `Markdown`, `Html` or `JSON` value must be loaded before its value is extracted, which a field
        does when it expects a native value (a `str`, a number, a list of them) or when its path walks into a content,
        where it may end on a stored content's value field, such as `pages.text`. A field expecting a content copies the
        content as it is, a stored one keeping its reference, so its path is left out and nothing is loaded for it.

        Raises:
            StructuredContentComposerTypeError: A nested field's class cannot be determined from the output class.
            ConstructFieldBlueprintTypeError: A nested table feeds a field that is not a structure.
        """
        read_paths: set[str] = set()
        for field_name, field_blueprint in self.construct_blueprint.fields.items():
            match field_blueprint.method:
                case ConstructFieldMethod.FROM_VAR:
                    from_path = field_blueprint.from_path
                    if from_path and self._from_path_extracts_a_value(
                        from_path=from_path, expected_type=self._get_field_expected_type(field_name=field_name)
                    ):
                        read_paths.add(from_path)
                case ConstructFieldMethod.NESTED:
                    if field_blueprint.nested:
                        nested_composer = self._make_nested_composer(nested_blueprint=field_blueprint.nested, field_name=field_name)
                        read_paths.update(nested_composer.from_paths_extracting_values())
                case ConstructFieldMethod.TEMPLATE | ConstructFieldMethod.FIXED:
                    pass
        return frozenset(read_paths)

    def _from_path_extracts_a_value(self, *, from_path: str, expected_type: type[Any] | None) -> bool:
        """Whether a `from` field reads a value out of the content its path reaches, rather than copying the content.

        The decision mirrors `_convert_for_target_type`: a content-typed target keeps the content, a native scalar
        target or a list of native scalars extracts each value, and a dotted path walks into a content.
        """
        if expected_type is not None:
            if self._expects_type(expected_type=expected_type, target_type=StuffContent) or self._expects_list_content_type(
                expected_type=expected_type
            ):
                return False
            if self._expects_native_scalar(expected_type=expected_type):
                return True
            if self._expects_list_type(expected_type=expected_type):
                expected_item_type = self._get_list_item_type(expected_type=expected_type)
                if expected_item_type is not None and self._expects_native_scalar(expected_type=expected_item_type):
                    return True
        return "." in from_path

    def _expects_native_scalar(self, *, expected_type: type[Any]) -> bool:
        """Whether the expected type is one a scalar content wrapper is unwrapped into (`NATIVE_SCALAR_TARGET_TYPES`), or a subclass of one."""
        return any(self._expects_type(expected_type=expected_type, target_type=native_type) for native_type in NATIVE_SCALAR_TARGET_TYPES)

    async def compose(self) -> StuffContent:
        """Compose the StructuredContent asynchronously.

        Returns:
            Populated StructuredContent instance

        Raises:
            RepeatedValuesOverLimitError: The values the step rebuilds repeat more than the run's repetition limits allow
            WorkRefusedError: The work policy refuses the texts the step renders, or the values it rebuilds
        """
        field_values = await self._resolve_all_fields()
        try:
            content = self.output_class.model_validate(field_values)
        except ValidationError as exc:
            # The composed values are the run's data: the refusal names the fields, their reasons and their types, never the values.
            formatted_error = format_validation_error_without_input(validation_error=exc, validated_type=self.output_class)
            field_type_summary = self._build_field_type_summary(field_values)
            msg = f"Cannot validate {self.output_class.__name__}: {formatted_error}\n{field_type_summary}"
            raise StructuredContentComposerValidationError(msg) from exc
        self._keep_copies(content=content)
        return content

    def _keep_copies(self, *, content: StuffContent) -> None:
        """Keep each value a `from` field read with what the composed structure holds of it, unless it holds the value itself."""
        for field_name, value_read in self._values_read.items():
            value_held: object = getattr(content, field_name, None)
            if value_held is value_read or value_held is None:
                continue
            # A list content is told from a plain list before either is read, so that neither is narrowed to a class of unknown items.
            is_held_as_content = isinstance(value_held, ListContent)
            origin: object = value_read
            if isinstance(value_read, ListContent) and not is_held_as_content:
                # A field of a plain list type holds the items, without the content that wraps them. The list read is the
                # origin with its gaps, if any: the list without them is another one each time it is read.
                origin = cast("ListContent[StuffContent]", value_read).items
            self.construct_work.copies.append((origin, value_held))

    def _build_field_type_summary(self, field_values: dict[str, Any]) -> str:
        """Build a diagnostic summary comparing actual vs expected types for each field.

        This is used in error messages to help users quickly identify type mismatches.
        The method is defensive: it never raises, returning a fallback message instead.

        Args:
            field_values: The resolved field values that failed validation

        Returns:
            A formatted string showing actual vs expected types per field
        """
        try:
            lines: list[str] = ["Field type summary:"]
            for field_name, value in field_values.items():
                actual_type_name = type(value).__name__
                field_info = self.output_class.model_fields.get(field_name)
                if field_info and field_info.annotation:
                    expected_type_name = getattr(field_info.annotation, "__name__", str(field_info.annotation))
                else:
                    expected_type_name = "unknown"
                mismatch_marker = "" if actual_type_name == expected_type_name else " <-- MISMATCH"
                lines.append(f"  {field_name}: {actual_type_name} (expected {expected_type_name}){mismatch_marker}")
            return "\n".join(lines)
        except Exception:  # ruff: ignore[blind-except]
            # General exception catching tolerated here because the method is purely defensive diagnostic code that builds error messages
            return "Field type summary: unavailable (introspection failed)"

    async def _resolve_all_fields(self) -> dict[str, Any]:
        """Resolve all fields in the blueprint to their values.

        Returns:
            Dictionary mapping field names to resolved values, a defaulted field refusing `None` left out when its source holds nothing
        """
        field_values: dict[str, Any] = {}

        for field_name, field_blueprint in self.construct_blueprint.fields.items():
            field_value = await self._resolve_field(field_blueprint=field_blueprint, field_name=field_name)
            if field_value is None and self._takes_its_default_over_nothing(field_name=field_name):
                continue
            field_values[field_name] = field_value

        return field_values

    def _takes_its_default_over_nothing(self, *, field_name: str) -> bool:
        """Whether a target field fed a source holding nothing is left unset, to take its default.

        Two sources resolve to `None`: a path reaching or crossing a field that holds nothing, and a path whose root is
        absent, as an optional input nobody gave is (`_is_root_absent`). A target field that refuses `None` but has a
        default, as a generated defaulted field does, takes that default. One that admits `None`, as a Python class may declare
        `str | None` with or without a default, keeps it, and a required one refusing it is refused.
        """
        target_field = self.output_class.model_fields.get(field_name)
        return target_field is not None and not target_field.is_required() and not field_admits_none(field_info=target_field)

    async def _resolve_field(self, field_blueprint: ConstructFieldBlueprint, *, field_name: str) -> Any:
        """Resolve a single field according to its composition method.

        Args:
            field_blueprint: The blueprint for this field
            field_name: The name of the field (for error messages and nested class lookup)

        Returns:
            The resolved value for the field
        """
        self.field_resolutions[field_name] = {"method": field_blueprint.method}
        match field_blueprint.method:
            case ConstructFieldMethod.FIXED:
                return field_blueprint.fixed_value

            case ConstructFieldMethod.FROM_VAR:
                return self._resolve_from_var(field_blueprint=field_blueprint, field_name=field_name)

            case ConstructFieldMethod.TEMPLATE:
                await self.construct_work.texts.start_text()
                with locating_template_refusal(template_field=f"construct.{field_name}"):
                    rendered_text = await self._resolve_template(field_blueprint=field_blueprint)
                self.construct_work.texts.keep_text(text=rendered_text)
                self.field_resolutions[field_name]["rendered"] = rendered_text
                return rendered_text

            case ConstructFieldMethod.NESTED:
                try:
                    return await self._resolve_nested(field_blueprint=field_blueprint, field_name=field_name)
                except Jinja2TemplateSecurityError as exc:
                    # The nested composer located the refusal on its own field: the path from this construct's root
                    # runs through this field.
                    if exc.template_field is not None and exc.template_field.startswith("construct."):
                        exc.with_template_field(template_field=f"construct.{field_name}.{exc.template_field.removeprefix('construct.')}")
                    raise

    def _resolve_from_var(self, field_blueprint: ConstructFieldBlueprint, *, field_name: str) -> Any:
        """Resolve a FROM_VAR field by getting value from working memory.

        The resolution is type-aware: it checks what the target field expects
        (unwrapping Optional annotations) and converts content accordingly:
        - TextContent -> str: extract .text
        - NumberContent -> float/int: extract .number
        - YesNoContent -> bool: extract .yes_no
        - DateContent -> date: extract .date
        - TimeContent -> time: extract .time
        - any wrapper -> its own wrapper class/subclass: keep object
        - ListContent -> list[native scalar]: extract the scalar from each item
        - ListContent -> list[X]: extract items as dicts
        - ListContent -> ListContent: keep object

        A path whose root is absent resolves to `None`, as one reaching or crossing a field that holds nothing does.

        If list_to_dict_keyed_by is set, converts the list to a dict using the specified
        attribute as the key, and refuses a path that resolves to `None`.

        Args:
            field_blueprint: The field blueprint with from_path
            field_name: The name of the target field (for type lookup)

        Returns:
            The value from working memory, converted as appropriate for the target field, or `None` when there is none
        """
        if not field_blueprint.from_path:
            msg = "from_path is required for FROM_VAR method"
            raise StructuredContentComposerValueError(msg)

        path = field_blueprint.from_path
        expected_type: type[Any] | None = self._get_field_expected_type(field_name=field_name)

        resolved_value: Any
        if self._is_root_absent(path=path):
            resolved_value = None
        elif "." in path:
            resolved_value = self._resolve_dotted_path(path=path, field_name=field_name, expected_type=expected_type)
        else:
            resolved_value = self._resolve_from_stuff_name(name=path, field_name=field_name, expected_type=expected_type)

        # If list_to_dict_keyed_by is set, convert list to dict
        if field_blueprint.list_to_dict_keyed_by:
            return self._convert_list_to_dict_keyed_by(
                value=resolved_value,
                field_name=field_name,
                path=path,
                key_attr=field_blueprint.list_to_dict_keyed_by,
            )

        value_handed_over: object = resolved_value
        if value_handed_over is self._values_read.get(field_name) and isinstance(value_handed_over, (list, tuple, set, frozenset, dict)):
            # A path ending on a plain list or mapping hands it over as it is, and validating the structure builds it again.
            self.construct_work.before_plain_copy(value=cast("object", value_handed_over), annotation=expected_type)
        return resolved_value

    def _make_unresolved_path_error(
        self, *, message: str, path: str, segment: str, available_fields: list[str]
    ) -> StructuredContentComposerValueError:
        """The refusal of a path that names a field its value lacks, with the facts its sentence is rendered from."""
        return (
            StructuredContentComposerValueError(message)
            .with_error_code(CoreCode.METHOD_FIELD_PATH_UNRESOLVED)
            .with_params(path=path, segment=segment, available_fields=available_fields)
        )

    def _is_root_absent(self, *, path: str) -> bool:
        """Whether the name a path starts with holds no value and has a recorded absence.

        A value wins over an absence noted under the same name, as in `WorkingMemory.resolve_stuff`. A name with neither
        is not absent: nothing ever produced it, and reading it raises.
        """
        root_name = get_root_from_dotted_path(path)
        return self.working_memory.get_optional_stuff(root_name) is None and self.working_memory.get_optional_absence(root_name) is not None

    def _convert_list_to_dict_keyed_by(self, value: Any, *, field_name: str, path: str, key_attr: str) -> dict[str, Any]:
        """Convert a ListContent or list to a dict keyed by a specified attribute.

        Items are converted to dicts to allow Pydantic's discriminated union validation
        to work properly when the target field uses union types with discriminators.

        Args:
            value: The value to convert (must be ListContent or list)
            field_name: The name of the target field
            path: The path the value was read from, which a refusal names
            key_attr: The attribute name to use as the dict key

        Returns:
            A dict mapping the key_attr values to the items (converted to dicts)

        Raises:
            StructuredContentComposerTypeError: If value is not a ListContent or list
            StructuredContentComposerValueError: If an item doesn't have the key_attr
        """
        # Extract items from ListContent if needed
        items: list[Any]
        if isinstance(value, ListContent):
            list_content = cast("ListContent[StuffContent]", value)
            items = values_for_a_field(content=list_content, list_label="the list a construct reads").items
        elif isinstance(value, list):
            items = cast("list[Any]", value)
        else:
            msg = f"list_to_dict_keyed_by requires ListContent or list, got {type(value).__name__}"
            raise StructuredContentComposerTypeError(msg)

        if find_private_path_segment(path=key_attr):
            msg = f"list_to_dict_keyed_by names '{key_attr}', which starts with an underscore: it names a public field only"
            raise self._make_unresolved_path_error(message=msg, path=path, segment=key_attr, available_fields=[])

        self.construct_work.before_copies(values=(item for item in items if isinstance(item, StuffContent)))
        result: dict[str, Any] = {}
        items_by_key: dict[str, object] = {}
        for idx, item in enumerate(items):
            # Try to get the key attribute
            if hasattr(item, key_attr):
                key = getattr(item, key_attr)
            elif isinstance(item, dict) and key_attr in item:
                key = item[key_attr]  # pyright: ignore[reportUnknownVariableType]
            else:
                msg = f"Item at index {idx} does not have attribute '{key_attr}'"
                raise self._make_unresolved_path_error(message=msg, path=path, segment=key_attr, available_fields=list_available_fields(value=item))

            if not isinstance(key, str):
                msg = f"Key attribute '{key_attr}' at index {idx} must be a string, got {type(key).__name__}"  # pyright: ignore[reportUnknownArgumentType]
                raise StructuredContentComposerTypeError(msg)

            items_by_key[key] = item
            # Convert StuffContent items to dicts for proper discriminated union validation
            if isinstance(item, StuffContent):
                result[key] = item.model_dump(exclude_none=False, serialize_as_any=True)
            elif isinstance(item, dict):
                result[key] = item
            else:
                result[key] = item  # pyright: ignore[reportUnknownVariableType]

        # The items handed over as they are, which `before_copies` was not told of, are built again at validation.
        plain_items = {key: item for key, item in items_by_key.items() if not isinstance(item, StuffContent)}
        if plain_items:
            self.construct_work.before_plain_copy(value=plain_items, annotation=self._get_field_expected_type(field_name=field_name))
        self._values_read[field_name] = items_by_key
        return result

    def _resolve_dotted_path(self, path: str, *, field_name: str, expected_type: type[Any] | None) -> Any:
        """Resolve a dotted path by navigating through object attributes.

        Handles paths like "deal.customer_name" by getting the base object
        from working memory and then navigating through its attributes.
        Applies type conversion based on expected_type (same as non-dotted paths).
        A path reaching or crossing a field that holds nothing resolves to `None`.

        Args:
            path: The dotted path (e.g., "deal.customer_name")
            field_name: The name of the target field
            expected_type: The expected type annotation for the target field

        Returns:
            The value at the end of the attribute path, converted as appropriate, or `None` when the path meets nothing

        Raises:
            StoredValueNotLoadedError: The path reads the value of a stored content that was never loaded.
        """
        # The blueprint refuses these at load; the walk below is raw `getattr`, so it refuses them again.
        if private_segment := find_private_path_segment(path=path):
            msg = f"Cannot resolve path '{path}': '{private_segment}' starts with an underscore, and a path reads public fields only"
            raise self._make_unresolved_path_error(message=msg, path=path, segment=private_segment, available_fields=[])
        parts = path.split(".", 1)
        base_name = parts[0]
        attr_path = parts[1]

        stuff = self.working_memory.get_stuff(base_name)
        stuff_content: StuffContent = stuff.content

        # Navigate the attribute path - this is dynamic attribute access at runtime. A stored content's value field holds
        # `None`, its value living at its URL, so the value is read through the content, as the template sandbox does.
        current_value: Any = stuff_content
        for attr in attr_path.split("."):
            if current_value is None:
                # The path crosses a field that holds nothing, so it reaches nothing.
                return None
            if isinstance(current_value, StoredValueContent) and current_value.is_value_field(field_name=attr):
                current_value = current_value.require_value()
            elif hasattr(current_value, attr):  # pyright: ignore[reportUnknownArgumentType]
                current_value = getattr(current_value, attr)  # pyright: ignore[reportUnknownArgumentType]
            elif isinstance(current_value, dict) and attr in current_value:  # pyright: ignore[reportUnknownVariableType]
                current_value = current_value[attr]  # pyright: ignore[reportUnknownVariableType]
            else:
                msg = f"Cannot resolve path '{path}': attribute '{attr}' not found"
                raise self._make_unresolved_path_error(
                    message=msg, path=path, segment=attr, available_fields=list_available_fields(value=current_value)
                )

        self._values_read[field_name] = current_value
        # Apply type conversion if the resolved value is a StuffContent
        if isinstance(current_value, StuffContent):
            return self._convert_for_target_type(stuff_content=current_value, expected_type=expected_type)
        else:
            return current_value  # pyright: ignore[reportUnknownVariableType]

    def _resolve_from_stuff_name(
        self, name: str, *, field_name: str, expected_type: type[Any] | None
    ) -> StuffContent | list[dict[str, Any]] | list[NativeScalarValue] | NativeScalarValue:
        """Resolve a simple (non-dotted) path and convert content based on expected type.

        Args:
            name: A non-dotted path, hence it's the stuff name in working memory
            field_name: The name of the target field
            expected_type: The expected type annotation for the target field

        Returns:
            The content, converted as appropriate for the target field type
        """
        stuff = self.working_memory.get_stuff(name=name)
        stuff_content: StuffContent = stuff.content
        self._values_read[field_name] = stuff_content
        return self._convert_for_target_type(stuff_content=stuff_content, expected_type=expected_type)

    def _convert_for_target_type(
        self, stuff_content: StuffContent, *, expected_type: type[Any] | None
    ) -> StuffContent | list[dict[str, Any]] | list[NativeScalarValue] | NativeScalarValue:
        """Convert content based on the expected target field type.

        Central dispatcher for type-aware conversion. Native scalar wrappers are unwrapped
        first (TextContent -> str, NumberContent -> float/int, YesNoContent -> bool,
        DateContent -> date, TimeContent -> time) when the target expects the native type;
        otherwise routes to specific conversion methods based on content type.

        Args:
            stuff_content: The content to convert
            expected_type: The expected type annotation for the target field

        Returns:
            The content, converted as appropriate for the target field type
        """
        if expected_type is not None:
            extraction = self._extract_native_scalar(stuff_content=stuff_content, expected_type=expected_type)
            if extraction.matched and extraction.value is not None:
                return extraction.value
        if isinstance(stuff_content, TextContent):
            return self._convert_text_content(text_content=stuff_content, expected_type=expected_type)
        elif isinstance(stuff_content, ListContent):
            list_content = cast("ListContent[StuffContent]", stuff_content)
            return self._convert_list_content(list_content=list_content, expected_type=expected_type)
        elif expected_type is not None and self._expects_type(expected_type=expected_type, target_type=StuffContent):
            return self._convert_content_for_field(stuff_content=stuff_content, expected_type=expected_type)
        else:
            # Fallback: return as-is
            return stuff_content

    def _convert_text_content(self, text_content: TextContent, *, expected_type: Any) -> TextContent:
        """Convert TextContent based on expected type (TextContent or subclass).

        The str target case is handled upstream by the native scalar extraction
        in _convert_for_target_type.

        Args:
            text_content: The TextContent to convert
            expected_type: The expected type annotation for the target field

        Returns:
            The TextContent object (potentially converted to the expected subclass)
        """
        if self._expects_type(expected_type=expected_type, target_type=TextContent):
            # Target field expects TextContent or subclass
            converted_text_content = self._convert_content_for_field(stuff_content=text_content, expected_type=expected_type)
            assert isinstance(converted_text_content, TextContent)
            return converted_text_content
        else:
            # Default: return the object as-is
            return text_content

    def _extract_native_scalar(self, *, stuff_content: StuffContent, expected_type: type[Any]) -> NativeScalarExtraction:
        """Extract the native scalar value from a scalar content wrapper when the target expects it.

        Conversion matrix (wrapper -> native target):
        - TextContent -> str (or str subclass, or a choice field's `Literal` of strings): extract the text, loaded when stored
        - NumberContent -> float or int (never bool, an int subclass): extract .number
        - YesNoContent -> bool: extract .yes_no
        - DateContent -> date (exactly, never datetime, a date subclass): extract .date,
          but only when the Date carries no time of day — truncating a timestamped Date
          to a bare date would silently drop the time and its UTC offset, so it raises
        - TimeContent -> time (exactly): extract .time, with no fidelity guard — unlike the
          Date bullet above, the copy is lossless: a TimeContent holds exactly one field and
          its UTC offset rides inside the time's own tzinfo, so there is nothing to drop

        A whole Date deliberately does not convert into a bare `time` field: that would drop
        the date. The authored route to that value is the dotted path, e.g. `from = "deadline.time"`.

        A wrapper-typed target (e.g. a NumberContent field) deliberately does not match here:
        it is handled by the generic StuffContent conversion path so the object is kept.

        Args:
            stuff_content: The content wrapper to extract from
            expected_type: The expected type annotation for the target field or list item

        Returns:
            A NativeScalarExtraction with matched=True and the scalar value when the
            wrapper/target pair is in the matrix, matched=False otherwise

        Raises:
            StructuredContentComposerTypeError: If a Date carrying a time of day targets a bare `date`
        """
        if isinstance(stuff_content, TextContent):
            if self._expects_type(expected_type=expected_type, target_type=str):
                return NativeScalarExtraction(matched=True, value=stuff_content.require_text())
        elif isinstance(stuff_content, NumberContent):
            if expected_type is not bool and (
                self._expects_type(expected_type=expected_type, target_type=float) or self._expects_type(expected_type=expected_type, target_type=int)
            ):
                return NativeScalarExtraction(matched=True, value=stuff_content.number)
        elif isinstance(stuff_content, YesNoContent):
            if self._expects_type(expected_type=expected_type, target_type=bool):
                return NativeScalarExtraction(matched=True, value=stuff_content.yes_no)
        elif isinstance(stuff_content, DateContent):
            if expected_type is datetime.date:
                if stuff_content.time is not None:
                    # The date is the run's data, so the message says what it carries, never its value.
                    msg = (
                        "Cannot copy a Date carrying a time of day into a bare `date` field: "
                        "it would silently drop the time and its UTC offset. Target a Date-typed field to keep the time."
                    )
                    raise StructuredContentComposerTypeError(msg)
                return NativeScalarExtraction(matched=True, value=stuff_content.date)
        elif isinstance(stuff_content, TimeContent):
            if expected_type is datetime.time:
                return NativeScalarExtraction(matched=True, value=stuff_content.time)
        return NativeScalarExtraction(matched=False, value=None)

    def _convert_list_content(
        self, list_content: ListContent[StuffContent], *, expected_type: type[Any] | None
    ) -> ListContent[StuffContent] | list[dict[str, Any]] | list[NativeScalarValue]:
        """Convert ListContent based on expected type (list[X] or ListContent[X]).

        Args:
            list_content: The ListContent to convert
            expected_type: The expected type annotation for the target field

        Returns:
            Either a list of dicts, a list of native scalars, or a ListContent object with converted items
        """
        # A construct reads no input declared `X?[]`, but a list held in a composite, or given to a single `Anything`, may have gaps.
        list_content = values_for_a_field(content=list_content, list_label="the list a construct reads")
        expected_item_type: type[Any] | None
        if expected_type and self._expects_list_content_type(expected_type=expected_type):
            # Target field expects ListContent[X], check item compatibility and return as ListContent
            expected_item_type = self._get_list_item_type(expected_type=expected_type)
            converted_items = self._convert_list_items_as_objects(items=list_content.items, expected_item_type=expected_item_type)
            return ListContent(items=converted_items)
        elif expected_type and self._expects_list_type(expected_type=expected_type):
            expected_item_type = self._get_list_item_type(expected_type=expected_type)
            if expected_item_type is not None and expected_item_type in NATIVE_SCALAR_TARGET_TYPES:
                # Target expects list of native scalars, extract the scalar from each item wrapper
                scalars = self._convert_list_items_as_scalars(items=list_content.items, expected_item_type=expected_item_type)
                self.construct_work.before_plain_copy(value=scalars, annotation=expected_type)
                return scalars
            # Target expects list[X] with structured items, extract items as dicts for Pydantic reconstruction
            return self._convert_list_items_as_dicts(items=list_content.items, expected_item_type=expected_item_type)
        else:
            # Default: return the object as-is
            return list_content

    def _get_field_expected_type(self, field_name: str) -> type[Any] | None:
        """Get the expected type annotation for a field from the output class.

        Optional annotations (`Optional[X]` / `X | None`) are unwrapped to their non-None
        arm, so an optional field converts exactly like its required counterpart. Genuine
        multi-arm unions are returned unchanged.

        Args:
            field_name: The name of the field

        Returns:
            The type annotation for the field
        """
        field_info = self.output_class.model_fields.get(field_name)
        if field_info and field_info.annotation:
            return cast("type[Any]", unwrap_optional(field_info.annotation))
        else:
            return None

    def _expects_type(self, *, expected_type: type[Any], target_type: type) -> bool:
        """Check if the expected type matches or is a subclass of target_type.

        Args:
            expected_type: The type annotation to check
            target_type: The type to match against (e.g., str, TextContent, StuffContent)

        Returns:
            True if expected_type is target_type or a subclass of it; for `str`, also a choice field, a `Literal` of strings
        """
        if expected_type is target_type:
            return True
        if target_type is str and is_str_choice(expected_type=expected_type):
            # A `choices` field is generated as a `Literal` of its strings: a Text copied into it is its text, which
            # pydantic then checks against the choices. A `str`-based Enum is a `str` subclass, matched below.
            return True
        try:
            return issubclass(expected_type, target_type)
        except TypeError:
            # expected_type is not a class (e.g., it's a generic like list[X])
            return False

    def _convert_content_for_field(self, stuff_content: StuffContent, *, expected_type: type[StuffContent]) -> StuffContent:
        """Convert any StuffContent to the expected type if needed.

        This is a generic conversion method that handles class compatibility for
        any StuffContent subclass (TextContent, StructuredContent, etc.):
        1. If actual class is the expected class or a subclass -> return as-is
        2. If the content was rebuilt as the expected class earlier in the step -> return that one
        3. If classes are structurally equivalent -> rebuild using expected class
        4. Otherwise -> attempt rebuild, error on failure

        Args:
            stuff_content: The StuffContent object to convert
            expected_type: The expected StuffContent class/subclass

        Returns:
            The content object, potentially rebuilt as the expected class

        Raises:
            ValueError: If the content cannot be converted to the expected type
            WorkRefusedError: The work policy refuses the values the step rebuilds
        """
        self._ask_to_rebuild(contents=[stuff_content], expected_type=expected_type)
        return self._converted_content(stuff_content=stuff_content, expected_type=expected_type)

    def _ask_to_rebuild(self, *, contents: list[StuffContent], expected_type: type[Any]) -> None:
        """Ask the work policy about those of the contents `_converted_content` is about to rebuild, each counted once."""

        def to_rebuild() -> Iterator[StuffContent]:
            seen: set[int] = set()
            for content in contents:
                if isinstance(content, expected_type) or id(content) in seen:
                    continue
                seen.add(id(content))
                if self.construct_work.recall(source=content, target_class=expected_type) is None:
                    yield content

        self.construct_work.before_copies(values=to_rebuild())

    def _converted_content(self, *, stuff_content: StuffContent, expected_type: type[StuffContent]) -> StuffContent:
        """The content as the expected class: itself when it is of it, else built from its dump, once for the whole step."""
        actual_type = type(stuff_content)

        if isinstance(stuff_content, expected_type):
            # Exact match or subclass - return as-is
            return stuff_content
        already_built = self.construct_work.recall(source=stuff_content, target_class=expected_type)
        if already_built is not None:
            return already_built
        converted_content: StuffContent
        if are_classes_equivalent(class_1=actual_type, class_2=expected_type):
            # Check structural equivalence and rebuild if compatible
            content_dict = stuff_content.model_dump(exclude_none=False, serialize_as_any=True)
            converted_content = expected_type.model_validate(content_dict)
        else:
            # Try to rebuild anyway if expected_type accepts the content's fields
            try:
                content_dict = stuff_content.model_dump(exclude_none=False, serialize_as_any=True)
                converted_content = expected_type.model_validate(content_dict)
            except ValidationError as exc:
                formatted_error = format_validation_error_without_input(validation_error=exc, validated_type=expected_type)
                msg = f"Cannot convert {actual_type.__name__} to {expected_type.__name__}: classes are not compatible. {formatted_error}"
                raise StructuredContentComposerTypeError(msg) from exc
        self.construct_work.remember(source=stuff_content, target_class=expected_type, built=converted_content)
        return converted_content

    def _expects_list_content_type(self, expected_type: type[Any]) -> bool:
        """Check if the expected type is ListContent (not list[X]).

        Args:
            expected_type: The type annotation to check

        Returns:
            True if the expected type is ListContent or a subclass
        """
        # Check if it's a generic ListContent[X]
        origin = get_origin(expected_type)
        if origin is not None:
            try:
                return isinstance(origin, type) and issubclass(origin, ListContent)
            except TypeError:
                return False

        # Check if it's the ListContent class itself
        try:
            return issubclass(expected_type, ListContent)
        except TypeError:
            return False

    def _expects_list_type(self, expected_type: type[Any]) -> bool:
        """Check if the expected type is list[X] (not ListContent).

        Args:
            expected_type: The type annotation to check

        Returns:
            True if the expected type is list[X]
        """
        origin = get_origin(expected_type)
        return origin is list

    def _get_list_item_type(self, expected_type: type[Any]) -> type[Any] | None:
        """Extract the item type from list[X] or ListContent[X].

        A nullable item annotation (`list[X | None]`) is normalized to its non-None arm,
        so nullable items convert exactly like their non-nullable counterparts.

        Args:
            expected_type: The type annotation (e.g., list[Address] or ListContent[TeamMember])

        Returns:
            The item type X, or None if not determinable
        """
        args = get_args(expected_type)
        if args:
            return cast("type[Any]", unwrap_optional(args[0]))
        else:
            return None

    def _convert_list_items_as_dicts(self, items: list[StuffContent], *, expected_item_type: type[Any] | None) -> list[dict[str, Any]]:
        """Convert list items to dicts for Pydantic model_validate reconstruction.

        Used when target is list[X] - items are returned as dicts so Pydantic
        can reconstruct them during model_validate().

        Args:
            items: The list of items to convert
            expected_item_type: The expected type for each item

        Returns:
            List of item dicts
        """
        if expected_item_type is None:
            self.construct_work.before_copies(values=items)
            return [item.model_dump(exclude_none=False, serialize_as_any=True) for item in items]

        # An item whose class does not settle that it fits is written out twice: to check it, then for the output.
        items_to_check = {idx: item for idx, item in enumerate(items) if not self._is_item_of_type(item=item, expected_type=expected_item_type)}
        self.construct_work.before_copies(values=items, checked_values=items_to_check.values())
        converted_items: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if idx in items_to_check:
                self._validate_item_compatibility(item=item, expected_type=expected_item_type, idx=idx)
            # Written out again after the check, never the dict it validated: a validator of the item's class may edit what it is given.
            converted_items.append(item.model_dump(exclude_none=False, serialize_as_any=True))

        return converted_items

    def _convert_list_items_as_scalars(self, *, items: list[StuffContent], expected_item_type: type[Any]) -> list[NativeScalarValue]:
        """Extract native scalar values from list item wrappers.

        Used when target is list[X] with X a native scalar type (str/float/int/bool/date/time):
        each item wrapper is unwrapped to its scalar value (e.g. TextContent -> str).

        Args:
            items: The list of item wrappers to convert
            expected_item_type: The native scalar type expected for each item

        Returns:
            List of native scalar values

        Raises:
            StructuredContentComposerTypeError: If an item is not a wrapper of the expected scalar type
        """
        converted_items: list[NativeScalarValue] = []
        for idx, item in enumerate(items):
            extraction = self._extract_native_scalar(stuff_content=item, expected_type=expected_item_type)
            if not extraction.matched or extraction.value is None:
                expected_type_name = getattr(expected_item_type, "__name__", str(expected_item_type))
                msg = f"Cannot convert item[{idx}] from {type(item).__name__} to {expected_type_name}: no native scalar extraction applies"
                raise StructuredContentComposerTypeError(msg)
            converted_items.append(extraction.value)

        return converted_items

    def _convert_list_items_as_objects(self, items: list[StuffContent], *, expected_item_type: type[Any] | None) -> list[StuffContent]:
        """Convert list items while keeping them as objects (for ListContent target).

        Used when target is ListContent[X] - items are validated and potentially
        rebuilt as the expected type, but returned as actual objects.

        Args:
            items: The list of items to convert
            expected_item_type: The expected type for each item

        Returns:
            List of StuffContent objects
        """
        if expected_item_type is None:
            return items

        self._ask_to_rebuild(contents=items, expected_type=expected_item_type)
        converted_items: list[StuffContent] = []
        for idx, item in enumerate(items):
            converted_item = self._convert_single_item_as_object(item, expected_type=expected_item_type, idx=idx)
            converted_items.append(converted_item)

        return converted_items

    def _is_item_of_type(self, *, item: StuffContent, expected_type: type[Any]) -> bool:
        """Whether the item's class alone settles that the item fits the expected type, with nothing to validate."""
        actual_type = type(item)
        # isinstance() only works with actual classes, not ForwardRef, GenericAlias, or strings
        if inspect.isclass(expected_type):
            try:
                if isinstance(item, expected_type):
                    return True
            except TypeError:
                # isinstance() failed - expected_type is not a valid type for this check
                pass
        return (
            hasattr(actual_type, "model_fields")
            and hasattr(expected_type, "model_fields")
            and are_classes_equivalent(class_1=actual_type, class_2=expected_type)
        )

    def _validate_item_compatibility(self, item: StuffContent, *, expected_type: type[Any], idx: int) -> None:
        """Validate that an item whose class does not settle it can be converted to the expected type.

        Args:
            item: The item to validate
            expected_type: The expected type for the item
            idx: The item index (for error messages)

        Raises:
            ValueError: If the item cannot be converted to the expected type
        """
        actual_type = type(item)
        expected_type_name = getattr(expected_type, "__name__", str(expected_type))

        # A native scalar item type - a wrapper dump can never validate into a bare scalar,
        # so fail loudly here instead of letting Pydantic produce a cryptic downstream error.
        # (The list[native-scalar] path normally extracts scalars before reaching this method.)
        if expected_type in NATIVE_SCALAR_TARGET_TYPES:
            msg = (
                f"Cannot convert item[{idx}] from {actual_type.__name__} to {expected_type_name}: "
                f"a native scalar item cannot be built from a {actual_type.__name__} dump"
            )
            raise StructuredContentComposerTypeError(msg)

        # Try to validate via dict
        item_dict = item.model_dump(exclude_none=False, serialize_as_any=True)

        if inspect.isclass(expected_type) and issubclass(expected_type, BaseModel):
            try:
                expected_type.model_validate(item_dict)
            except ValidationError as exc:
                formatted_error = format_validation_error_without_input(validation_error=exc, validated_type=expected_type)
                msg = f"Cannot convert item[{idx}] from {actual_type.__name__} to {expected_type_name}: {formatted_error}"
                raise StructuredContentComposerTypeError(msg) from exc

    def _convert_single_item_as_object(self, item: StuffContent, *, expected_type: type[Any], idx: int) -> StuffContent:
        """Convert a single list item while keeping it as an object.

        Delegates to the generic _converted_content method, its list's rebuilds having been asked about together,
        adding item index information to error messages.

        Args:
            item: The item to convert
            expected_type: The expected type for the item
            idx: The item index (for error messages)

        Returns:
            The item, potentially rebuilt as the expected type

        Raises:
            ValueError: If the item cannot be converted to the expected type
        """
        try:
            return self._converted_content(stuff_content=item, expected_type=expected_type)
        except StructuredContentComposerTypeError as exc:
            # Re-raise with item index in message
            msg = f"Item[{idx}]: {exc}"
            raise StructuredContentComposerTypeError(msg) from exc

    async def _resolve_template(self, field_blueprint: ConstructFieldBlueprint) -> str:
        """Resolve a TEMPLATE field by rendering the Jinja2 template.

        The context is built consistently with _run_template_mode in PipeCompose:
        1. Working memory context (stuffs as variables)
        2. Runtime params from PipeRunParams.params (keys prefixed with _)
        3. Extra context from PipeCompose.extra_context

        This ensures templates in construct fields can access the same variables
        as templates in template mode.

        Args:
            field_blueprint: The field blueprint with template

        Returns:
            The rendered template string
        """
        if not field_blueprint.template:
            msg = "template is required for TEMPLATE method"
            raise StructuredContentComposerValueError(msg)

        # The same three-layer context PipeCompose's template mode renders against, built by the same
        # kernel function so the layering order cannot fork between the two paths.
        # TODO: dry-run templating is being removed — this direct render_template call is intentional
        return await render_template(
            template=field_blueprint.template,
            category=TemplateCategory.BASIC,
            templating_style=self.templating_style,
            context=build_compose_context(
                memory=self.working_memory,
                runtime_params=self.runtime_params,
                extra_context=self.extra_context,
            ),
        )

    async def _resolve_nested(self, field_blueprint: ConstructFieldBlueprint, *, field_name: str) -> StuffContent:
        """Resolve a NESTED field by recursively composing a nested StructuredContent.

        Args:
            field_blueprint: The field blueprint with nested ConstructBlueprint
            field_name: The field name (used to look up the expected class from output_class)

        Returns:
            The composed nested StructuredContent
        """
        if not field_blueprint.nested:
            msg = "nested is required for NESTED method"
            raise StructuredContentComposerValueError(msg)

        nested_composer = self._make_nested_composer(nested_blueprint=field_blueprint.nested, field_name=field_name)
        return await nested_composer.compose()

    def _make_nested_composer(self, *, nested_blueprint: ConstructBlueprint, field_name: str) -> "StructuredContentComposer":
        """The composer of a nested table, building the structure its field holds with all the context of this one.

        Raises:
            StructuredContentComposerTypeError: The output class has no such field.
            ConstructFieldBlueprintTypeError: The field is not a structure, so no nested table can build it.
        """
        nested_type = self._get_nested_field_class(field_name)
        nested_class = get_structure_class(annotation=nested_type)
        if nested_class is None:
            finding = (
                "a table with neither a `from` nor a `template` key builds one structure, and "
                f"the field is a `{display_annotation(annotation=nested_type)}`: give it its whole value with a single "
                '`{ from = "..." }`, or make it a concept whose structure has the keys of the table'
            )
            msg = f"A nested table cannot build the field '{field_name}' of {self.output_class.__name__}: {finding}."
            raise ConstructFieldBlueprintTypeError(msg).with_params(field_path=f"{self.construct_path}.{field_name}", finding=finding)
        return StructuredContentComposer(
            construct_blueprint=nested_blueprint,
            working_memory=self.working_memory,
            # A Python class may nest a plain model, which is composed as a content is.
            output_class=cast("type[StuffContent]", nested_class),
            templating_style=self.templating_style,
            runtime_params=self.runtime_params,
            extra_context=self.extra_context,
            construct_path=f"{self.construct_path}.{field_name}",
            construct_work=self.construct_work,
        )

    def _get_nested_field_class(self, field_name: str) -> type[Any]:
        """Get the type a nested field is declared with in the output class, which may not be a structure.

        Args:
            field_name: The name of the nested field

        Returns:
            The field's type, its `Optional` taken off: a class, or a generic such as `list[Address]`
        """
        # Get the field info from the Pydantic model
        field_info = self.output_class.model_fields.get(field_name)
        if field_info and field_info.annotation:
            return cast("type[Any]", unwrap_optional(field_info.annotation))
        else:
            msg = f"Cannot determine class for nested field '{field_name}' in {self.output_class.__name__}"
            raise StructuredContentComposerTypeError(msg)
