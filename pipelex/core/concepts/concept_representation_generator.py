"""Generator for concept representation values in JSON and Python formats.

This module provides recursive generation of example representations for concept structures.
It supports two output formats: JSON (dict) and Python (class instantiation strings).
"""

import datetime
import inspect
import random
import types
import typing
from enum import StrEnum
from typing import Any, Union, cast, get_args, get_origin

from pydantic import BaseModel
from pydantic.dataclasses import dataclass

from pipelex.core.concepts.published_shape import published_fields
from pipelex.core.stuffs.stored_value_content import STORED_VALUE_REFERENCE_FIELDS, StoredValueContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.misc.python_literals import escape_py_string


class ConceptRepresentationFormat(StrEnum):
    """Output format for concept representations."""

    JSON = "json"
    PYTHON = "python"
    SCHEMA = "schema"


@dataclass(frozen=True)
class PythonClassCall:
    """A class instantiation in the Python representation, kept as a typed node until it is rendered as source.

    A nested class is carried as this node rather than as a string of code, so the renderer never has to guess
    whether a string is an expression to emit as-is or a value to quote: every string is a value, and is escaped.
    """

    class_name: str
    fields: dict[str, Any]


@dataclass(frozen=True)
class PythonUnexpandedClass:
    """A nested class the Python representation names without expanding, once the generator's field budget is spent.

    It renders as `ClassName(...)`, which reads as a placeholder for a value of that class rather than as an empty one.
    """

    class_name: str


def unexpanded_class_placeholder(*, class_name: str) -> str:
    """What stands for a nested class the generator does not expand: `ClassName(...)`, in both formats."""
    return f"{class_name}(...)"


class ConceptRepresentationGenerator:
    """Generates representation values for concepts in different formats.

    Supports two output formats (JSON and Python).
    The generation is recursive: nested StuffContent classes are fully expanded.

    JSON format:
        {"concept": "domain.ConceptCode", "content": {"field1": "value1", ...}}

    Python format:
        {"concept": "domain.ConceptCode", "content": "MyClass(field1='value1', ...)"}

    Inside the Python format, a nested class is a `PythonClassCall` node until the whole instantiation is rendered,
    and every string value is rendered through `escape_py_string`.

    A nested class is expanded every time a field reaches it, so a few classes that each hold several fields of the next
    one describe an example whose size multiplies at every level. `max_fields` bounds it: once the generator has
    rendered that many fields, a nested class it reaches next is not expanded but named, as `ClassName(...)`, a string
    in the JSON format and a `PythonUnexpandedClass` node in the Python one. The classes already being expanded finish
    their own fields, so the example stays well formed. Without `max_fields`, every nested class is expanded.
    """

    def __init__(self, output_format: ConceptRepresentationFormat, *, max_fields: int | None = None):
        """Initialize the generator.

        Args:
            output_format: The representation format to generate.
            max_fields: The most fields to render before a nested class is named rather than expanded; `None` for no bound.
        """
        self.output_format = output_format
        self._imports_needed: set[str] = set()
        self._max_fields = max_fields
        self._fields_rendered = 0

    @property
    def imports_needed(self) -> set[str]:
        """Returns the set of class names that need to be imported."""
        return self._imports_needed

    def generate_representation(
        self,
        concept_ref: str,
        *,
        structure_class: type[StuffContent],
        include_optional: bool = True,
    ) -> dict[str, Any]:
        """Generate a representation value for a concept.

        This is the main entry point. It wraps the generated content with concept.

        Args:
            concept_ref: The concept string (e.g., "domain.ConceptCode")
            structure_class: The StuffContent class to generate representation for
            include_optional: If False, exclude fields with default values (optional fields)

        Returns:
            Dict with concept and content keys
        """
        self._imports_needed.clear()
        self._fields_rendered = 0

        content = self.generate_class_representation(structure_class, include_optional=include_optional)

        return {"concept": concept_ref, "content": content}

    def generate_class_representation(
        self,
        content_class: type[StuffContent],
        *,
        include_optional: bool = True,
    ) -> dict[str, Any] | str:
        """Generate representation for a StuffContent class (recursive).

        The class itself is always expanded; the field budget applies to the classes nested in it.

        For JSON format: returns a dict with all fields
        For Python format: returns a string like "ClassName(field1=..., field2=...)"

        Args:
            content_class: The StuffContent class to generate representation for
            include_optional: If False, exclude fields with default values (optional fields)

        Returns:
            Dict (JSON) or string (Python) representing the class
        """
        class_value = self._expand_class_value(content_class=content_class, include_optional=include_optional)
        if isinstance(class_value, PythonClassCall):
            return self._format_python_value(class_value)
        return class_value

    def _is_field_budget_spent(self) -> bool:
        return self._max_fields is not None and self._fields_rendered >= self._max_fields

    def _unexpanded_class_value(self, *, class_name: str) -> str | PythonUnexpandedClass:
        """What stands for a nested class once the field budget is spent: its name, never its fields."""
        self._imports_needed.add(class_name)
        match self.output_format:
            case ConceptRepresentationFormat.JSON:
                return unexpanded_class_placeholder(class_name=class_name)
            case ConceptRepresentationFormat.PYTHON:
                return PythonUnexpandedClass(class_name=class_name)
            case ConceptRepresentationFormat.SCHEMA:
                msg = "Schema format is not supported by ConceptRepresentationGenerator. Use render_concept_representation on Concept instead."
                raise ValueError(msg)

    def _generate_class_value(
        self,
        *,
        content_class: type[StuffContent],
        include_optional: bool = True,
    ) -> dict[str, Any] | PythonClassCall | str | PythonUnexpandedClass:
        """The representation of a nested StuffContent class, or its name once the field budget is spent."""
        if self._is_field_budget_spent():
            return self._unexpanded_class_value(class_name=content_class.__name__)
        return self._expand_class_value(content_class=content_class, include_optional=include_optional)

    def _expand_class_value(
        self,
        *,
        content_class: type[StuffContent],
        include_optional: bool = True,
    ) -> dict[str, Any] | PythonClassCall:
        """The representation of a StuffContent class: a dict (JSON) or a `PythonClassCall` node (Python)."""
        class_name = content_class.__name__
        self._imports_needed.add(class_name)

        fields_dict = self._generate_fields_dict(content_class, include_optional=include_optional)

        match self.output_format:
            case ConceptRepresentationFormat.JSON:
                return fields_dict
            case ConceptRepresentationFormat.PYTHON:
                return PythonClassCall(class_name=class_name, fields=fields_dict)
            case ConceptRepresentationFormat.SCHEMA:
                msg = "Schema format is not supported by ConceptRepresentationGenerator. Use render_concept_representation on Concept instead."
                raise ValueError(msg)

    def _generate_fields_dict(
        self,
        content_class: type[StuffContent],
        *,
        include_optional: bool = True,
    ) -> dict[str, Any]:
        """Generate a dict with field values for a class.

        Args:
            content_class: The class to generate fields for
            include_optional: If False, exclude fields with default values (optional fields)

        Returns:
            Dict mapping field names to their generated values
        """
        fields_dict: dict[str, Any] = {}
        # A content that may hold its value stored is represented inline: its value, never the reference fields, since a
        # value carries exactly one of the two forms and an example is written by hand.
        stored_value_field_name: str | None = None
        if issubclass(content_class, StoredValueContent):
            stored_value_field_name = content_class.value_field_name

        for field_name, field_info in published_fields(model_class=content_class).items():
            if stored_value_field_name is not None and field_name in STORED_VALUE_REFERENCE_FIELDS:
                continue
            # Skip optional fields if include_optional is False, but never the value of a stored-value content
            if not include_optional and not field_info.is_required() and field_name != stored_value_field_name:
                continue

            field_type = field_info.annotation
            self._fields_rendered += 1
            field_value = self.generate_field_value(field_type, field_name=field_name)
            fields_dict[field_name] = field_value

        return fields_dict

    def generate_field_value(self, field_type: Any, *, field_name: str) -> Any:
        """Generate a representation value for a field based on its type (recursive).

        Handles:
        - Basic types (str, int, float, bool)
        - StrEnum types (returns first enum value)
        - list[T] types (recursively generates item)
        - dict types (generates placeholder)
        - Nested StuffContent/BaseModel classes (recursive call): a dict in JSON format, a `PythonClassCall` node in
          Python format

        Args:
            field_type: The type annotation of the field
            field_name: Name of the field (used for generating placeholder values)

        Returns:
            Generated value appropriate for the field type
        """
        actual_type = self._unwrap_optional(field_type)
        origin = get_origin(actual_type)
        args = get_args(actual_type)

        # Handle list types
        if origin is list:
            return self._generate_list_value(args, field_name=field_name)

        # Handle dict types
        if origin is dict:
            return self._generate_dict_value(field_name)

        # Handle Literal types (fields with choices)
        if origin is typing.Literal:
            return self._generate_literal_value(args, field_name=field_name)

        # Handle StrEnum types
        if inspect.isclass(actual_type) and issubclass(actual_type, StrEnum):
            return self._generate_enum_value(actual_type, field_name=field_name)

        # Handle nested StuffContent (recursive)
        if inspect.isclass(actual_type) and issubclass(actual_type, StuffContent):
            return self._generate_class_value(content_class=actual_type)

        # Handle nested BaseModel that is NOT StuffContent
        if inspect.isclass(actual_type) and issubclass(actual_type, BaseModel):
            return self._generate_basemodel_representation(actual_type)

        # Handle basic types
        return self._generate_basic_value(actual_type, field_name=field_name)

    def _unwrap_optional(self, field_type: Any) -> Any:
        """Unwrap Optional[T] to get T.

        Args:
            field_type: The type to unwrap

        Returns:
            The inner type if Optional, otherwise the original type
        """
        origin = get_origin(field_type)
        args = get_args(field_type)

        if origin is type(None) or (args and type(None) in args):
            return next((arg for arg in args if arg is not type(None)), field_type) if args else field_type
        return field_type

    def _generate_list_value(self, args: tuple[Any, ...], *, field_name: str) -> list[Any]:
        """Generate a list value with one example item.

        Args:
            args: Type arguments of the list (e.g., (str,) for list[str])
            field_name: Name of the field

        Returns:
            List with one generated item
        """
        if not args:
            return [f"{field_name}_item"]

        item_type = args[0]

        # Handle list of StuffContent (recursive)
        if inspect.isclass(item_type) and issubclass(item_type, StuffContent):
            item_repr = self._generate_class_value(content_class=item_type)
            return [item_repr]

        # Handle list of BaseModel (not StuffContent)
        if inspect.isclass(item_type) and issubclass(item_type, BaseModel):
            item_repr = self._generate_basemodel_representation(item_type)
            return [item_repr]

        # Handle list of basic types
        return [self._generate_basic_value(item_type, field_name=f"{field_name}_item")]

    def _generate_dict_value(self, field_name: str) -> dict[str, str]:
        """Generate a placeholder dict value.

        Args:
            field_name: Name of the field

        Returns:
            Dict with placeholder key/value
        """
        return {f"{field_name}_key": f"{field_name}_value"}

    def _generate_literal_value(self, literal_args: tuple[Any, ...], *, field_name: str) -> Any:
        """Generate a value from a Literal type by randomly picking one of its choices.

        Args:
            literal_args: The literal values (e.g., ('Casual', 'Professional', 'Humorous') for Literal['Casual', 'Professional', 'Humorous'])
            field_name: Name of the field (used as fallback)

        Returns:
            One of the literal values chosen at random, or a placeholder if empty
        """
        # TODO: use polyfactory example
        if literal_args:
            return random.choice(literal_args)
        return f"{field_name}_value"

    def _generate_enum_value(self, enum_type: type[StrEnum], *, field_name: str) -> str:
        """Generate a value from a StrEnum type.

        Args:
            enum_type: The StrEnum class
            field_name: Name of the field (used as fallback)

        Returns:
            First enum value or placeholder if empty
        """
        enum_values = list(enum_type)
        return enum_values[0].value if enum_values else f"{field_name}_enum"

    def _generate_basemodel_representation(self, model_class: type[BaseModel]) -> dict[str, Any] | PythonClassCall | str | PythonUnexpandedClass:
        """Generate representation for a BaseModel that is not StuffContent.

        Args:
            model_class: The BaseModel class

        Returns:
            Dict (JSON) or `PythonClassCall` node (Python), or the class's name once the field budget is spent
        """
        class_name = model_class.__name__
        if self._is_field_budget_spent():
            return self._unexpanded_class_value(class_name=class_name)
        self._imports_needed.add(class_name)

        fields_dict: dict[str, Any] = {}
        for field_name, field_info in published_fields(model_class=model_class).items():
            field_type = field_info.annotation
            self._fields_rendered += 1
            field_value = self.generate_field_value(field_type, field_name=field_name)
            fields_dict[field_name] = field_value

        match self.output_format:
            case ConceptRepresentationFormat.JSON:
                return fields_dict
            case ConceptRepresentationFormat.PYTHON:
                return PythonClassCall(class_name=class_name, fields=fields_dict)
            case ConceptRepresentationFormat.SCHEMA:
                msg = "Schema format is not supported by ConceptRepresentationGenerator. Use render_concept_representation on Concept instead."
                raise ValueError(msg)

    def _generate_basic_value(self, actual_type: Any, *, field_name: str) -> Any:
        """Generate a value for basic Python types.

        Args:
            actual_type: The type (str, int, float, bool, union types, or unknown)
            field_name: Name of the field (used for generating placeholder)

        Returns:
            Appropriate placeholder value for the type
        """
        if actual_type is str:
            if field_name == "url" or field_name.endswith("_url"):
                # Deterministic on purpose: these placeholders land in committed inputs templates
                # (`codegen inputs` / `build inputs`), where a random URL would churn on every regen.
                # `.invalid` is a reserved TLD, so the URL can never resolve.
                return f"https://mock.invalid/{field_name}"
            return f"{field_name}_value"
        elif actual_type is int:
            return 0
        elif actual_type is float:
            return 0.0
        elif actual_type is bool:
            return False
        elif actual_type is datetime.datetime:
            # ISO example that DateContent (and a `type = "datetime"` structure field) accepts,
            # so the `build inputs` -> `run` round-trip holds.
            return "2026-01-01T12:00:00"
        elif actual_type is datetime.date:
            return "2026-01-01"
        elif actual_type is datetime.time:
            return "12:00:00"
        else:
            # Handle union types like int | float (used by NumberContent)
            origin = get_origin(actual_type)
            if origin is Union or origin is types.UnionType:
                union_args = get_args(actual_type)
                # Filter out NoneType (already handled by _unwrap_optional)
                non_none_args = [arg for arg in union_args if arg is not type(None)]
                if non_none_args:
                    # Check if it's a numeric union (int | float or float | int)
                    if set(non_none_args) == {int, float}:
                        return 1  # Return a sensible default for number types
                    # For other unions, try to generate a value for the first type
                    return self._generate_basic_value(non_none_args[0], field_name=field_name)
            type_name = getattr(actual_type, "__name__", str(actual_type))
            return f"{field_name}_{type_name}"

    def _format_as_python(self, *, class_name: str, fields: dict[str, Any]) -> str:
        """Format a class instantiation as Python code string.

        The class and field names are Python identifiers, since they name a generated class and its fields; only the
        values are rendered, each through `_format_python_value`.

        Args:
            class_name: Name of the class
            fields: Dict of field names to values

        Returns:
            String like "ClassName(field1=..., field2=...)"
        """
        args_parts: list[str] = []
        for field_name, value in fields.items():
            formatted_value = self._format_python_value(value)
            args_parts.append(f"{field_name}={formatted_value}")

        args = ", ".join(args_parts)
        return f"{class_name}({args})"

    def _format_python_value(self, value: Any) -> str:
        """Format a value for Python code representation.

        Args:
            value: The value to format

        Returns:
            Python code string representation

        Examples:
            >>> self._format_python_value("hello")
            '"hello"'
            >>> self._format_python_value("MyClass(arg=value)")  # A string is always a value, never code
            '"MyClass(arg=value)"'
            >>> self._format_python_value(PythonClassCall(class_name="MyClass", fields={"arg": "value"}))
            'MyClass(arg="value")'
            >>> self._format_python_value(True)
            'True'
            >>> self._format_python_value(42)
            '42'
            >>> self._format_python_value(3.14)
            '3.14'
            >>> self._format_python_value({"key": "val"})
            '{"key": "val"}'
            >>> self._format_python_value([1, 2, 3])
            '[1, 2, 3]'
        """
        if isinstance(value, PythonClassCall):
            return self._format_as_python(class_name=value.class_name, fields=value.fields)
        elif isinstance(value, PythonUnexpandedClass):
            return unexpanded_class_placeholder(class_name=value.class_name)
        elif isinstance(value, str):
            # Every string is a value, whatever it holds: a choice or a placeholder is never emitted as code.
            return escape_py_string(value)
        elif isinstance(value, (bool, int, float)):
            return repr(value)
        elif isinstance(value, dict):
            dict_value = cast("dict[str, Any]", value)
            items = ", ".join(f"{self._format_python_value(key)}: {self._format_python_value(val)}" for key, val in dict_value.items())
            return "{" + items + "}"
        elif isinstance(value, list):
            list_value = cast("list[Any]", value)
            items = ", ".join(self._format_python_value(item) for item in list_value)
            return "[" + items + "]"
        else:
            return repr(value)


# Convenience functions


def generate_json_representation(
    concept_ref: str,
    *,
    structure_class: type[StuffContent],
) -> dict[str, Any]:
    """Convenience function to generate a JSON format representation.

    Args:
        concept_ref: The concept string (e.g., "domain.ConceptCode")
        structure_class: The StuffContent class

    Returns:
        Dict with concept and content
    """
    generator = ConceptRepresentationGenerator(ConceptRepresentationFormat.JSON)
    return generator.generate_representation(concept_ref, structure_class=structure_class)


def generate_python_representation(
    concept_ref: str,
    *,
    structure_class: type[StuffContent],
) -> tuple[dict[str, Any], set[str]]:
    """Convenience function to generate a Python format representation.

    Args:
        concept_ref: The concept string (e.g., "domain.ConceptCode")
        structure_class: The StuffContent class

    Returns:
        Tuple of (representation dict, imports_needed set)
    """
    generator = ConceptRepresentationGenerator(ConceptRepresentationFormat.PYTHON)
    representation = generator.generate_representation(concept_ref, structure_class=structure_class)
    return representation, generator.imports_needed
