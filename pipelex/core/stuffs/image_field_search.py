"""Where a structure class holds images: the paths of its image fields, at any depth.

A path names an `ImageContent` field, a list or tuple field holding images at any depth, or a `ListContent` field whose
items hold images; a field typed by another structure class contributes that class's paths under its own name.

**One search remembers each class it answered** (`NestedImageSearch`), so a class reached through several fields is
searched once, whatever the number of paths reaching it: a structure whose every level holds two fields of the level
below is searched in time proportional to its classes, not to its paths.

**The paths a class holds are counted without being written out** (`NestedImageSearch.image_path_count`), which is all the
analysis of a template asks for. Only a union field whose members nest several structures has their paths compared, since a
path several of them hold counts once.

**The paths a class holds are bounded.** Their number grows with each level that holds the level below more than once,
so a search refuses a class holding more than `[interpreter.method_limits] max_nested_image_paths` with
`NestedImagePathLimitError`, a fault of the method, before it counts any more of them.
"""

import types
import typing
from dataclasses import dataclass
from functools import cached_property
from typing import Any, cast

from pipelex.config import get_config
from pipelex.core.stuffs.exceptions import NestedImagePathLimitError
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.jinja2.item_paths import LIST_ITEM_SEGMENT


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


@dataclass(frozen=True)
class _HeldImages:
    """What a search found in one structure class: how many image paths it holds, and the fields they start from."""

    path_count: int
    image_fields: tuple[str, ...]
    """The fields that are image paths themselves."""
    nesting_fields: "tuple[tuple[str, tuple[_HeldImages, ...]], ...]"
    """The fields nesting structures that hold images, with what each of them holds: several for a union field."""

    @cached_property
    def paths(self) -> tuple[str, ...]:
        """The image paths, each once: the fields that are images, then the paths below the fields that nest some.

        Written out only when asked for, and then kept, so a structure nested by several others is written out once.
        """
        paths = list(self.image_fields)
        for field_name, nested in self.nesting_fields:
            # The structures of a union field may hold the same path, which counts once.
            nested_paths = dict.fromkeys(path for held_images in nested for path in held_images.paths)
            paths.extend(f"{field_name}.{nested_path}" for nested_path in nested_paths)
        return tuple(paths)


class NestedImageSearch:
    """One search for image fields, remembering what it found for each structure class so it searches each class once.

    The classes searched must not change while the search is in use, which holds within one analysis of a template.
    """

    def __init__(self, *, max_paths: int | None = None) -> None:
        self._max_paths = max_paths if max_paths is not None else get_max_nested_image_paths()
        self._held_images_by_class: dict[type[StuffContent], _HeldImages] = {}
        self._holds_image_by_class: dict[type[StuffContent], bool] = {}
        # The classes whose search is under way, which a class reaching itself again finds there and reads as holding no
        # image: concept cycles are refused when a method loads, so this only keeps a search from never ending.
        self._held_images_in_progress: set[type[StuffContent]] = set()
        self._holds_in_progress: set[type[StuffContent]] = set()

    def image_path_count(self, *, content_class: type[StuffContent]) -> int:
        """How many image fields `content_class` holds, at any depth, counted without listing their paths.

        Raises:
            NestedImagePathLimitError: The class holds more image paths than the search allows.
        """
        return self._held_images(content_class=content_class).path_count

    def image_paths(self, *, content_class: type[StuffContent]) -> tuple[str, ...]:
        """The paths of the image fields `content_class` holds, at any depth.

        Raises:
            NestedImagePathLimitError: The class holds more image paths than the search allows.
        """
        return self._held_images(content_class=content_class).paths

    def _held_images(self, *, content_class: type[StuffContent]) -> _HeldImages:
        known = self._held_images_by_class.get(content_class)
        if known is not None:
            return known
        if content_class in self._held_images_in_progress:
            return _HeldImages(path_count=0, image_fields=(), nesting_fields=())
        self._held_images_in_progress.add(content_class)
        try:
            path_count = 0
            image_fields: list[str] = []
            nesting_fields: list[tuple[str, tuple[_HeldImages, ...]]] = []
            for field_name, field_info in content_class.model_fields.items():
                is_image = False
                nested: list[_HeldImages] = []
                nested_path_count = 0
                # A path counts once, however many members of a union field reach it: only a second structure can hold a
                # path already counted, so only then are the paths of the field's structures written out.
                compared_paths: set[str] = set()
                for member_type in field_member_types(field_type=field_info.annotation):
                    if self.is_image_field_type(member_type=member_type):
                        is_image = True
                        self._ensure_within_limit(content_class=content_class, path_count=path_count + 1 + nested_path_count)
                        continue
                    nested_class = structure_class_of(member_type=member_type)
                    if nested_class is None:
                        continue
                    member_images = self._held_images(content_class=nested_class)
                    self._ensure_within_limit(
                        content_class=content_class, path_count=path_count + int(is_image) + nested_path_count + member_images.path_count
                    )
                    if member_images.path_count == 0:
                        continue
                    if nested:
                        if not compared_paths:
                            compared_paths.update(nested[0].paths)
                        compared_paths.update(member_images.paths)
                        nested_path_count = len(compared_paths)
                    else:
                        nested_path_count = member_images.path_count
                    nested.append(member_images)
                path_count += int(is_image) + nested_path_count
                if is_image:
                    image_fields.append(field_name)
                if nested:
                    nesting_fields.append((field_name, tuple(nested)))
        finally:
            self._held_images_in_progress.discard(content_class)
        held_images = _HeldImages(path_count=path_count, image_fields=tuple(image_fields), nesting_fields=tuple(nesting_fields))
        self._held_images_by_class[content_class] = held_images
        return held_images

    def holds_image(self, *, content_class: type[StuffContent]) -> bool:
        """Whether `content_class` holds an image field at any depth, answered without listing the paths."""
        known_answer = self._holds_image_by_class.get(content_class)
        if known_answer is not None:
            return known_answer
        known_images = self._held_images_by_class.get(content_class)
        if known_images is not None:
            return known_images.path_count > 0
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

    A union field is followed through each of its members. A path crosses a list only by the segment standing for one of its
    items, `[]`, and stops at an image, whose fields a template reads as text. The image and document analyzers of a template both follow a
    dotted reference through here, so they agree on the field it names.
    """
    current_classes: list[type[StuffContent]] = [content_class]
    reached_types: list[Any] = []
    for field_name in field_names:
        if field_name == LIST_ITEM_SEGMENT:
            held_types = [item_type for list_type in reached_types for item_type in _list_item_types(list_type=list_type)]
        else:
            held_types = [
                current_class.model_fields[field_name].annotation for current_class in current_classes if field_name in current_class.model_fields
            ]
        reached_types = [member_type for held_type in held_types for member_type in field_member_types(field_type=held_type)]
        current_classes = [
            nested_class for reached_type in reached_types if (nested_class := structure_class_of(member_type=reached_type)) is not None
        ]
    return reached_types


def _list_item_types(*, list_type: Any) -> tuple[Any, ...]:
    """The types a list type's items may have, nothing for a type that is no list."""
    if typing.get_origin(list_type) in {list, tuple}:
        return typing.get_args(list_type)
    if isinstance(list_type, type) and issubclass(list_type, ListContent):
        return list_content_item_types(list_content_type=cast("type[Any]", list_type))
    return ()


def list_content_item_types(*, list_content_type: type[Any]) -> tuple[Any, ...]:
    """The item types of a `ListContent` subclass, from the generic metadata pydantic gives its parametrized classes."""
    generic_metadata = getattr(list_content_type, "__pydantic_generic_metadata__", None)
    if generic_metadata is not None:
        return tuple(generic_metadata.get("args", ()))
    return tuple(getattr(list_content_type, "__args__", ()))


def is_list_of_contents_type(*, field_type: Any, content_class: type[StuffContent]) -> bool:
    """Whether a field holding `field_type` holds a list of `content_class`: `list[ImageContent]` or a `ListContent` of them.

    A list whose items are structures holding such contents is not one: it is a list of structures.
    """
    member_types = [member_type for item_type in _list_item_types(list_type=field_type) for member_type in field_member_types(field_type=item_type)]
    return any(isinstance(member_type, type) and issubclass(member_type, content_class) for member_type in member_types)


def search_for_nested_image_fields(content_class: type[StuffContent]) -> list[str]:
    """The paths of the image fields a structure class holds, at any depth, from a search of its own.

    Raises:
        NestedImagePathLimitError: The class holds more image paths than `max_nested_image_paths`.
    """
    return list(NestedImageSearch().image_paths(content_class=content_class))
