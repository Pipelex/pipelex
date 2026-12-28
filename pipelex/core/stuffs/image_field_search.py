"""Where a structure class holds images: the paths of its image fields, at any depth.

A path names an `ImageContent` field, a list or tuple field holding images at any depth, or a `ListContent` field whose
items hold images; a field typed by another structure class contributes that class's paths under its own name.

**One search remembers each class it answered** (`NestedImageSearch`), so a class reached through several fields is
searched once, whatever the number of paths reaching it: a structure whose every level holds two fields of the level
below is searched in time proportional to its classes, not to its paths.

**The paths a class holds are bounded.** Their number grows with each level that holds the level below more than once,
so a search refuses a class holding more than `[interpreter.method_limits] max_nested_image_paths` with
`NestedImagePathLimitError`, a fault of the method, before it builds any more of them.
"""

import types
import typing
from collections.abc import Sequence
from typing import Any, cast

from pipelex.config import get_config
from pipelex.core.stuffs.exceptions import NestedImagePathLimitError
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent


def get_max_nested_image_paths() -> int:
    """The most image paths one structure class may hold, `[interpreter.method_limits] max_nested_image_paths`."""
    return get_config().interpreter.method_limits.max_nested_image_paths


def field_member_types(*, field_type: Any) -> list[Any]:
    """The types a field annotation may hold: each member of a union (`X | None`, `Optional[X]`), else the annotation itself."""
    is_typing_union = getattr(field_type, "__origin__", None) is typing.Union
    is_types_union = isinstance(field_type, types.UnionType)
    if is_typing_union or is_types_union:
        union_args = getattr(field_type, "__args__", ())
        if union_args:
            return list(union_args)
    return [field_type]


class NestedImageSearch:
    """One search for image fields, remembering what it found for each structure class so it searches each class once.

    The classes searched must not change while the search is in use, which holds within one analysis of a template.
    """

    def __init__(self, *, max_paths: int | None = None) -> None:
        self._max_paths = max_paths if max_paths is not None else get_max_nested_image_paths()
        self._paths_by_class: dict[type[StuffContent], tuple[str, ...]] = {}
        self._holds_image_by_class: dict[type[StuffContent], bool] = {}
        self._path_list_by_classes: dict[tuple[type[StuffContent], ...], list[str]] = {}
        # The classes whose search is under way, which a class reaching itself again finds there and reads as holding no
        # image: concept cycles are refused when a method loads, so this only keeps a search from never ending.
        self._paths_in_progress: set[type[StuffContent]] = set()
        self._holds_in_progress: set[type[StuffContent]] = set()

    def image_paths(self, *, content_class: type[StuffContent]) -> tuple[str, ...]:
        """The paths of the image fields `content_class` holds, at any depth.

        Raises:
            NestedImagePathLimitError: The class holds more image paths than the search allows.
        """
        known_paths = self._paths_by_class.get(content_class)
        if known_paths is not None:
            return known_paths
        if content_class in self._paths_in_progress:
            return ()
        self._paths_in_progress.add(content_class)
        try:
            paths: list[str] = []
            for field_name, field_info in content_class.model_fields.items():
                # A path counts once, however many members of a union field reach it.
                field_paths: dict[str, None] = {}
                for member_type in field_member_types(field_type=field_info.annotation):
                    if self.is_image_field_type(member_type=member_type):
                        field_paths[field_name] = None
                        self._ensure_within_limit(content_class=content_class, path_count=len(paths) + len(field_paths))
                        continue
                    nested_class = structure_class_of(member_type=member_type)
                    if nested_class is None:
                        continue
                    nested_paths = self.image_paths(content_class=nested_class)
                    self._ensure_within_limit(content_class=content_class, path_count=len(paths) + len(field_paths) + len(nested_paths))
                    field_paths.update(dict.fromkeys(f"{field_name}.{nested_path}" for nested_path in nested_paths))
                paths.extend(field_paths)
        finally:
            self._paths_in_progress.discard(content_class)
        found_paths = tuple(paths)
        self._paths_by_class[content_class] = found_paths
        return found_paths

    def shared_image_paths(self, *, content_classes: Sequence[type[StuffContent]]) -> list[str]:
        """The paths of the image fields any of `content_classes` holds, each once, in the order the search reaches them.

        The same classes always give the same list, so however many references of a template reach a structure, its paths
        are held once. The list is not to be changed.

        Raises:
            NestedImagePathLimitError: One of the classes holds more image paths than the search allows.
        """
        key = tuple(content_classes)
        known_paths = self._path_list_by_classes.get(key)
        if known_paths is None:
            known_paths = list(dict.fromkeys(path for content_class in key for path in self.image_paths(content_class=content_class)))
            self._path_list_by_classes[key] = known_paths
        return known_paths

    def holds_image(self, *, content_class: type[StuffContent]) -> bool:
        """Whether `content_class` holds an image field at any depth, answered without listing the paths."""
        known_answer = self._holds_image_by_class.get(content_class)
        if known_answer is not None:
            return known_answer
        known_paths = self._paths_by_class.get(content_class)
        if known_paths is not None:
            return bool(known_paths)
        if content_class in self._holds_in_progress:
            return False
        self._holds_in_progress.add(content_class)
        try:
            holds = False
            for field_info in content_class.model_fields.values():
                for member_type in field_member_types(field_type=field_info.annotation):
                    if self.is_image_field_type(member_type=member_type):
                        holds = True
                        break
                    nested_class = structure_class_of(member_type=member_type)
                    if nested_class is not None and self.holds_image(content_class=nested_class):
                        holds = True
                        break
                if holds:
                    break
        finally:
            self._holds_in_progress.discard(content_class)
        self._holds_image_by_class[content_class] = holds
        return holds

    def is_image_field_type(self, *, member_type: Any) -> bool:
        """Whether a field holding `member_type` is itself an image path: an image, or a list holding images at any depth."""
        if getattr(member_type, "__origin__", None) in {list, tuple}:
            return self.container_holds_image(container_type=member_type)
        if not isinstance(member_type, type) or member_type is type(None):
            return False
        try:
            if issubclass(member_type, ImageContent):
                return True
            if issubclass(member_type, ListContent):
                list_content_type = cast("type[Any]", member_type)
                item_types = list_content_item_types(list_content_type=list_content_type)
                return any(self._item_type_holds_image(item_type=item_type) for item_type in item_types)
        except TypeError:
            # Some generic aliases pass isinstance(type) but fail issubclass()
            return False
        return False

    def container_holds_image(self, *, container_type: Any) -> bool:
        """Whether a generic list or tuple type holds an image at any depth, as `list[tuple[list[Photo]]]` may."""
        if not hasattr(container_type, "__origin__"):
            return False
        for arg_type in getattr(container_type, "__args__", ()):
            if getattr(arg_type, "__origin__", None) in {list, tuple}:
                if self.container_holds_image(container_type=arg_type):
                    return True
            elif self._item_type_holds_image(item_type=arg_type):
                return True
        return False

    def _item_type_holds_image(self, *, item_type: Any) -> bool:
        if not isinstance(item_type, type):
            return False
        try:
            if issubclass(item_type, ImageContent):
                return True
            if issubclass(item_type, StuffContent) and not issubclass(item_type, ListContent):
                return self.holds_image(content_class=item_type)
        except TypeError:
            return False
        return False

    def _ensure_within_limit(self, *, content_class: type[StuffContent], path_count: int) -> None:
        if path_count <= self._max_paths:
            return
        msg = (
            f"The structure '{content_class.__name__}' holds more than {self._max_paths} image fields, counting each place a "
            "nested structure is held, which is more than this runtime analyzes for a template. Hold the images in a list "
            "rather than in separate fields, or raise `max_nested_image_paths` under `[interpreter.method_limits]` in "
            "`.pipelex/pipelex.toml`."
        )
        raise NestedImagePathLimitError(msg, structure_name=content_class.__name__, limit=self._max_paths)


def structure_class_of(*, member_type: Any) -> type[StuffContent] | None:
    """The structure class a field holding `member_type` nests, whose image paths the field holds under its own name."""
    if not isinstance(member_type, type) or member_type is type(None):
        return None
    try:
        if issubclass(member_type, ImageContent) or issubclass(member_type, ListContent):
            return None
        if issubclass(member_type, StuffContent):
            return member_type
    except TypeError:
        return None
    return None


def types_reached(*, content_class: type[StuffContent], field_names: list[str]) -> list[Any]:
    """The types the field at the end of `field_names` may hold, following each field through the structures it nests.

    A union field is followed through each of its members, and a path stops at a list or an image, whose image fields a
    template reads as a whole: no path continues past one. The image and document analyzers of a template both follow a
    dotted reference through here, so they agree on the field it names.
    """
    current_classes: list[type[StuffContent]] = [content_class]
    reached_types: list[Any] = []
    for index_field, field_name in enumerate(field_names):
        is_last_field = index_field == len(field_names) - 1
        next_classes: list[type[StuffContent]] = []
        for current_class in current_classes:
            field_info = current_class.model_fields.get(field_name)
            if field_info is None:
                continue
            for member_type in field_member_types(field_type=field_info.annotation):
                if is_last_field:
                    reached_types.append(member_type)
                    continue
                nested_class = structure_class_of(member_type=member_type)
                if nested_class is not None:
                    next_classes.append(nested_class)
        current_classes = next_classes
    return reached_types


def list_content_item_types(*, list_content_type: type[Any]) -> tuple[Any, ...]:
    """The item types of a `ListContent` subclass, from the generic metadata pydantic gives its parametrized classes."""
    generic_metadata = getattr(list_content_type, "__pydantic_generic_metadata__", None)
    if generic_metadata is not None:
        return tuple(generic_metadata.get("args", ()))
    return tuple(getattr(list_content_type, "__args__", ()))


def search_for_nested_image_fields(content_class: type[StuffContent]) -> list[str]:
    """The paths of the image fields a structure class holds, at any depth, from a search of its own.

    Raises:
        NestedImagePathLimitError: The class holds more image paths than `max_nested_image_paths`.
    """
    return list(NestedImageSearch().image_paths(content_class=content_class))
