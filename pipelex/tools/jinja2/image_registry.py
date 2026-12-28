"""Image registry for tracking images in Jinja2 templates.

This module is kept separate to avoid circular imports.
The ImageContent type is referenced using Any to prevent import cycles.
"""

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel

# What holds no image, and is never walked into.
_LEAF_TYPES = (str, bytes, bytearray, int, float, type(None))


class ImageRegistry:
    """Registry for tracking images and their assigned numbers in templates.

    Used by the `with_images` filter to:
    1. Track images that have been encountered
    2. Assign unique numbers to each image
    3. Provide the final list of images in order

    Note: Images are stored as Any to avoid circular imports with ImageContent.
    At runtime, they are expected to be ImageContent instances with a `url` attribute.
    """

    def __init__(self) -> None:
        self._images: list[Any] = []
        self._index_by_url: dict[str, int] = {}
        # The input each image was first registered from, by its index, when the registering knew it.
        self._input_names: dict[int, str] = {}
        self._registering_input_name: str | None = None
        # The input holding each image's URL, among the variables the render was given, once they are indexed.
        self._input_name_by_url: dict[str, str] | None = None

    @contextmanager
    def registering_from(self, *, input_name: str | None) -> Generator[None, None, None]:
        """Record ``input_name`` as the input every image registered within the block came from, unless one was recorded first.

        The `with_images` filter registers the images a value holds without knowing which input the value is, so it
        names the input around the call, and an image a later registration finds again keeps the first input named.
        """
        previous_input_name = self._registering_input_name
        self._registering_input_name = input_name
        try:
            yield
        finally:
            self._registering_input_name = previous_input_name

    def index_inputs(self, *, variables: Mapping[str, Any]) -> None:
        """Index, once per render, which of the variables the render was given holds each image, by the image's URL.

        A value the `with_images` filter renders may be a field of an input, an item of a list input or a name the
        template set to one, none of which is an input itself: its images then name the input that holds them. The
        variables are walked through their models' fields, their sequences, their mappings and their slots, which is
        how a template's wrapper holds its content, and an image two inputs hold names the first.
        """
        if self._input_name_by_url is None:
            self._input_name_by_url = _input_name_by_image_url(variables=variables)

    def input_name_of(self, *, index: int) -> str | None:
        """The input the image at ``index`` was first registered from, or ``None`` when its registering named none."""
        return self._input_names.get(index)

    def register_image(self, image: Any) -> int:
        """Register an image and return its 0-based index.

        Args:
            image: An ImageContent instance with a `url` attribute

        Returns:
            The 0-based index of the image in the registry.
            Convert to 1-based display number only at render time.

        Note: If the image URL was already registered, returns the existing index.
        """
        index = self._index_by_url.get(image.url)
        if index is None:
            index = len(self._images)
            self._images.append(image)
            self._index_by_url[image.url] = index
        input_name = self._registering_input_name
        if input_name is None and self._input_name_by_url is not None:
            input_name = self._input_name_by_url.get(image.url)
        if input_name is not None:
            self._input_names.setdefault(index, input_name)
        return index

    def get_image_placeholder(self, image: Any) -> str | None:
        """Return the placeholder string for a registered image.

        Args:
            image: An ImageContent instance with a `url` attribute

        Returns:
            The placeholder string (e.g., "[Image 1]") if the image is registered,
            or None if the image is not in the registry.
        """
        url = image.url
        # A template prints values of any class through here, and one that is no image may hold anything as its `url`.
        index = self._index_by_url.get(url) if isinstance(url, str) else None
        return f"[Image {index + 1}]" if index is not None else None

    def make_finalize(self) -> Callable[[Any], Any]:
        """Create a Jinja2 finalize function that converts registered images to placeholders.

        The returned function is called by Jinja2 on every expression output,
        before str() conversion. If the value is a registered image, it returns
        the placeholder string (e.g., "[Image 1]") instead.

        Returns:
            A callable suitable for use as the Jinja2 Environment finalize parameter.
        """

        def finalize(value: Any) -> Any:
            if hasattr(value, "url"):
                placeholder = self.get_image_placeholder(value)
                if placeholder is not None:
                    return placeholder
            return value

        return finalize

    @property
    def image_count(self) -> int:
        """How many images are registered, each URL once."""
        return len(self._images)

    @property
    def images(self) -> list[Any]:
        """Return all registered images in order.

        Returns:
            A copy of the list of registered ImageContent instances.
        """
        return self._images.copy()


def _input_name_by_image_url(*, variables: Mapping[str, Any]) -> dict[str, str]:
    """The variable holding each URL its values hold, the first one holding it, walking each value once."""
    input_name_by_url: dict[str, str] = {}
    walked: set[int] = set()
    for name, root in variables.items():
        pending: list[Any] = [root]
        while pending:
            held = pending.pop()
            if isinstance(held, (*_LEAF_TYPES, type)) or id(held) in walked:
                continue
            walked.add(id(held))
            if isinstance(held, BaseModel):
                fields = vars(held)
                url = fields.get("url")
                if isinstance(url, str):
                    input_name_by_url.setdefault(url, name)
                pending.extend(fields.values())
            elif isinstance(held, Mapping):
                pending.extend(held.values())  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
            elif isinstance(held, (list, tuple, set, frozenset)):
                pending.extend(held)  # pyright: ignore[reportUnknownArgumentType]
            else:
                pending.extend(_slot_values(held=held))
    return input_name_by_url


def _slot_values(*, held: Any) -> list[Any]:
    """The values an object holds in its slots, as a template's wrapper holds the content it delegates to."""
    values: list[Any] = []
    for klass in type(held).__mro__:
        slots = klass.__dict__.get("__slots__", ())
        values.extend(getattr(held, slot, None) for slot in ((slots,) if isinstance(slots, str) else slots))
    return values
