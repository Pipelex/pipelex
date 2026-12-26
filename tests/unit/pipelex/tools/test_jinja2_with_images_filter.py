"""Unit tests for the with_images Jinja2 filter - validation and error handling.

Note: Core functionality tests using real Stuff classes are in integration tests:
- tests/integration/pipelex/pipes/llm_prompt_inputs/test_prompt_image_extraction.py
"""

from typing import Any

import pytest
from jinja2.runtime import Context, Undefined
from pytest_mock import MockerFixture, MockType

from pipelex.tools.jinja2.exceptions import Jinja2ContextError
from pipelex.tools.jinja2.image_registry import ImageRegistry
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.jinja2.jinja2_with_images_filter import (
    _render_sequence_with_images,  # pyright: ignore[reportPrivateUsage]
    with_images,
)
from pipelex.tools.templating.text_format import TextFormat


class TestWithImagesFilterValidation:
    """Tests for with_images filter error handling and edge cases."""

    def _make_context(self, mocker: MockerFixture, registry: ImageRegistry | None = None, text_format: TextFormat = TextFormat.PLAIN) -> Context:
        """Create a mock Jinja2 context."""
        context_dict: dict[str, Any] = {}
        if registry is not None:
            context_dict[Jinja2ContextKey.IMAGE_REGISTRY] = registry
        context_dict[Jinja2ContextKey.TEXT_FORMAT] = text_format

        mock_env = mocker.MagicMock()
        mock_env.undefined = Undefined

        context: MockType = mocker.MagicMock(spec=Context)
        context.get = lambda key, default=None: context_dict.get(key, default)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
        context.environment = mock_env
        # The variables the render was given, which hold the inputs a registered image may have come from.
        context.parent = context_dict

        return context

    def test_with_images_raises_on_undefined(self, mocker: MockerFixture) -> None:
        """Test with_images raises error for undefined value."""
        registry = ImageRegistry()
        context = self._make_context(mocker, registry=registry)

        with pytest.raises(Jinja2ContextError, match="undefined"):
            with_images(context, value=Undefined())

    def test_with_images_raises_on_wrong_registry_type(self, mocker: MockerFixture) -> None:
        """Test with_images raises if registry is wrong type."""
        context_dict: dict[str, Any] = {
            Jinja2ContextKey.IMAGE_REGISTRY: "not_a_registry",
            Jinja2ContextKey.TEXT_FORMAT: TextFormat.PLAIN,
        }

        context = mocker.MagicMock(spec=Context)
        context.get = lambda key, default=None: context_dict.get(key, default)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]

        # Pass a list (which is accepted by the filter) to trigger the registry type check
        with pytest.raises(Jinja2ContextError, match="Expected ImageRegistry"):
            with_images(context, value=[])

    @pytest.mark.parametrize(
        "value",
        [
            # The common mistake of chaining filters in the wrong order, {{ pages | tag | with_images }}, where tag converts to a string first.
            pytest.param("This is a plain string", id="string"),
            pytest.param(42, id="number"),
            pytest.param({"key": "value"}, id="dict"),
        ],
    )
    def test_with_images_raises_on_a_value_that_cannot_render_images(self, mocker: MockerFixture, value: Any) -> None:
        """Test with_images raises error when receiving a value with no way to render its images."""
        registry = ImageRegistry()
        context = self._make_context(mocker, registry=registry)

        with pytest.raises(Jinja2ContextError, match="does not implement the ImageRenderable protocol"):
            with_images(context, value=value)

    @pytest.mark.parametrize("value", [pytest.param([], id="empty_list"), pytest.param((), id="empty_tuple")])
    def test_with_images_accepts_an_empty_sequence(self, mocker: MockerFixture, value: list[Any] | tuple[Any, ...]) -> None:
        """Test with_images renders an empty list or tuple as an empty string."""
        registry = ImageRegistry()
        context = self._make_context(mocker, registry=registry)

        result = with_images(context, value=value)

        assert result == ""
        assert len(registry.images) == 0


class TestRenderSequenceWithImages:
    """Tests for _render_sequence_with_images helper function."""

    def test_non_image_renderable_items_converted_to_string(self) -> None:
        """Test that non-ImageRenderable items are converted to string."""
        registry = ImageRegistry()

        result = _render_sequence_with_images(["hello", 42, None], registry=registry, text_format=TextFormat.PLAIN)

        # Items that convert to truthy strings are included
        assert "hello" in result
        assert "42" in result
        # None converts to "None" which is truthy
        assert "None" in result
