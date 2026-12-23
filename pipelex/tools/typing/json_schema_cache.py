"""The JSON schema of a pydantic model class, generated once per class and kept with the class.

Pydantic generates a class's JSON schema afresh at every `model_json_schema()` call, and a library's validation asks for
the same classes' schemas many times: comparing concept structures, rendering a concept's schema, describing a pipe's
inputs and outputs. `json_schema_of` generates each once and hands every caller its own copy.

A schema can depend on a context variable as well as on the class, as `generation_schema()` makes a stored-value
content's schema its value alone: such a variable is declared with `vary_json_schemas_by`, and its value joins the key.
"""

import threading
import weakref
from contextvars import ContextVar
from typing import Any, TypeVar, cast

from pydantic import BaseModel
from pydantic.json_schema import DEFAULT_REF_TEMPLATE, GenerateJsonSchema, JsonSchemaMode

# The context variables whose values change the JSON schemas pydantic writes, declared by `vary_json_schemas_by`.
_SCHEMA_CONTEXT_VARS: list[ContextVar[Any]] = []

# The schemas generated for each class, by the key `json_schema_of` describes, each beside the identity of the core schema
# it was generated from: the identity alone, a core schema holding its class. A class is only weakly referenced, so its
# schemas are released with it, a library's classes with their library.
_SCHEMAS: "weakref.WeakKeyDictionary[type[BaseModel], dict[tuple[Any, ...], tuple[int, dict[str, Any]]]]" = weakref.WeakKeyDictionary()
_SCHEMAS_LOCK = threading.Lock()

_ContextValue = TypeVar("_ContextValue")


def vary_json_schemas_by(*, context_var: ContextVar[_ContextValue]) -> ContextVar[_ContextValue]:
    """Declare a context variable whose value changes the JSON schemas pydantic writes, so that the value joins the key.

    Returns the variable, so that a module declares it where it creates it.
    """
    _SCHEMA_CONTEXT_VARS.append(context_var)
    return context_var


def _copy_json(*, value: Any) -> Any:
    """A copy of a JSON value deep enough that changing it changes nothing kept: its dictionaries and lists are new."""
    if isinstance(value, dict):
        return {key: _copy_json(value=item) for key, item in value.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list):
        return [_copy_json(value=item) for item in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def json_schema_of(
    *,
    model_class: type[BaseModel],
    schema_generator: type[GenerateJsonSchema] = GenerateJsonSchema,
    by_alias: bool = True,
    ref_template: str = DEFAULT_REF_TEMPLATE,
    mode: JsonSchemaMode = "validation",
) -> dict[str, Any]:
    """`model_class.model_json_schema(...)`, generated once and kept: the caller gets its own copy to change at will.

    The cache key is the class, the arguments, and the values of the context variables declared with
    `vary_json_schemas_by`. A kept schema is used only while the class still has the core schema it was generated from,
    so a class rebuilt since (`model_rebuild`) has its schema generated again. The schemas of a class are released with
    the class. A class pydantic cannot describe raises as `model_json_schema()` does, at every call, nothing being kept.
    """
    key = (schema_generator, by_alias, ref_template, mode, tuple(context_var.get() for context_var in _SCHEMA_CONTEXT_VARS))
    core_schema_id = id(getattr(model_class, "__pydantic_core_schema__", None))
    with _SCHEMAS_LOCK:
        kept = _SCHEMAS.get(model_class, {}).get(key)
    if kept is not None and kept[0] == core_schema_id:
        return cast("dict[str, Any]", _copy_json(value=kept[1]))
    json_schema = model_class.model_json_schema(by_alias=by_alias, ref_template=ref_template, schema_generator=schema_generator, mode=mode)
    with _SCHEMAS_LOCK:
        _SCHEMAS.setdefault(model_class, {})[key] = (id(getattr(model_class, "__pydantic_core_schema__", None)), json_schema)
    return cast("dict[str, Any]", _copy_json(value=json_schema))


def kept_json_schema_count(*, model_class: type[BaseModel]) -> int:
    """How many schemas are kept for a class, one for each key it was asked for."""
    with _SCHEMAS_LOCK:
        return len(_SCHEMAS.get(model_class, {}))
