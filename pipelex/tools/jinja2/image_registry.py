"""Image registry for tracking images in Jinja2 templates.

This module is kept separate to avoid circular imports.
The ImageContent type is referenced using Any to prevent import cycles.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any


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
        self._image_urls: set[str] = set()
        # The input each image was first registered from, by its index, when the registering knew it.
        self._input_names: dict[int, str] = {}
        self._registering_input_name: str | None = None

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
        index = self._index_of(image=image)
        if index is None:
            self._images.append(image)
            self._image_urls.add(image.url)
            index = len(self._images) - 1
        if self._registering_input_name is not None:
            self._input_names.setdefault(index, self._registering_input_name)
        return index

    def _index_of(self, *, image: Any) -> int | None:
        if image.url not in self._image_urls:
            return None
        return next(index for index, existing in enumerate(self._images) if existing.url == image.url)

    def get_image_placeholder(self, image: Any) -> str | None:
        """Return the placeholder string for a registered image.

        Args:
            image: An ImageContent instance with a `url` attribute

        Returns:
            The placeholder string (e.g., "[Image 1]") if the image is registered,
            or None if the image is not in the registry.
        """
        for index, existing in enumerate(self._images):
            if existing.url == image.url:
                return f"[Image {index + 1}]"
        return None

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
    def images(self) -> list[Any]:
        """Return all registered images in order.

        Returns:
            A copy of the list of registered ImageContent instances.
        """
        return self._images.copy()
