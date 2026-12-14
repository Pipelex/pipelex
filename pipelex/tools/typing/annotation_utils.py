import types
from typing import Annotated, Any, Literal, Union, get_args, get_origin


def unwrap_optional(annotation: Any) -> Any:
    """Unwrap an Optional annotation to its single non-None arm.

    Handles both `Optional[X]` / `Union[X, None]` (origin `typing.Union`) and the
    PEP 604 form `X | None` (origin `types.UnionType`). Only the Optional shape is
    unwrapped: a union with two or more non-None arms (e.g. `str | int | None`) is
    returned unchanged, as are non-union annotations.

    Args:
        annotation: The type annotation to unwrap

    Returns:
        The single non-None arm when the annotation is Optional-shaped, otherwise
        the annotation unchanged
    """
    origin = get_origin(annotation)
    if origin is not Union and origin is not types.UnionType:
        return annotation
    args = get_args(annotation)
    non_none_args = [arg for arg in args if arg is not type(None)]
    if len(non_none_args) < len(args) and len(non_none_args) == 1:
        return non_none_args[0]
    return annotation


def unwrap_optional_and_annotated(*, annotation: Any) -> Any:
    """The type an annotation holds once its `Optional` shapes and `Annotated` metadata are taken off, at whatever depth they alternate.

    `Annotated[Slip, ...] | None` and `Annotated[Slip | None, ...]` both hold `Slip`. A union of several types is returned
    unchanged, as `unwrap_optional` returns it.
    """
    unwrapped = unwrap_optional(annotation)
    while get_origin(unwrapped) is Annotated:
        unwrapped = unwrap_optional(get_args(unwrapped)[0])
    return unwrapped


def display_annotation(*, annotation: Any) -> str:
    """An annotation as a person writes it, `dict[str, Slip] | None`, its classes named without their module and its metadata left out."""
    if annotation is None or annotation is type(None):
        return "None"
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is None:
        return annotation.__name__ if isinstance(annotation, type) else str(annotation).removeprefix("typing.")
    if origin is Annotated:
        return display_annotation(annotation=args[0])
    if origin is Union or origin is types.UnionType:
        return " | ".join(display_annotation(annotation=arm) for arm in args)
    if origin is Literal:
        return f"Literal[{', '.join(repr(choice) for choice in args)}]"
    return f"{display_annotation(annotation=origin)}[{', '.join(display_annotation(annotation=arg) for arg in args)}]"


def annotation_admits_none(*, annotation: Any) -> bool:
    """Whether an annotation admits `None`: `None` itself, `Any`, `object`, a `Literal` listing `None`, or a union or `Annotated` holding one."""
    if annotation is None or annotation is type(None) or annotation is Any or annotation is object:
        return True
    origin = get_origin(annotation)
    if origin is Annotated:
        return annotation_admits_none(annotation=get_args(annotation)[0])
    if origin is Literal:
        return None in get_args(annotation)
    if origin is Union or origin is types.UnionType:
        return any(annotation_admits_none(annotation=arm) for arm in get_args(annotation))
    return False
