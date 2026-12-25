"""Unit tests for the tag Jinja2 filter - validation and error handling.

Note: Core functionality tests using real Stuff classes are in integration tests.
"""

from typing import Any

import pytest
from jinja2.runtime import Context, Undefined
from pytest_mock import MockerFixture

from pipelex.tools.jinja2.exceptions import Jinja2ContextError
from pipelex.tools.jinja2.jinja2_filters import apply_tag_style, tag
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.templating.templating_style import TagStyle


class _TagRenderableStub:
    """Implements TagRenderable in its class: the tag filter never calls a rendering method an instance merely holds."""

    def __init__(self, *, rendered: str, default_tag_name: str) -> None:
        self.rendered = rendered
        self.name = default_tag_name
        self.render_calls = 0

    async def render_for_tag_async(self) -> str:
        self.render_calls += 1
        return self.rendered

    @property
    def default_tag_name(self) -> str:
        return self.name


@pytest.mark.asyncio(loop_scope="class")
class TestTagFilterValidation:
    """Tests for tag filter error handling and edge cases."""

    def _make_context(self, mocker: MockerFixture, *, tag_style: TagStyle) -> Any:
        """Create a mock Jinja2 context. The style is explicit: no filter supplies one any more."""
        context_dict: dict[str, Any] = {
            Jinja2ContextKey.TAG_STYLE: tag_style,
        }

        mock_env = mocker.MagicMock()
        mock_env.undefined = Undefined

        context = mocker.MagicMock(spec=Context)
        context.get = lambda key, default=None: context_dict.get(key, default)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
        context.environment = mock_env

        return context

    async def test_tag_raises_on_undefined(self, mocker: MockerFixture) -> None:
        """Test tag raises error for undefined value."""
        context = self._make_context(mocker, tag_style=TagStyle.TICKS)

        with pytest.raises(Jinja2ContextError, match="undefined"):
            await tag(context, value=Undefined())

    async def test_tag_raises_on_undefined_with_tag_name_and_never_names_it(self, mocker: MockerFixture) -> None:
        """The tag name a template hands the filter can be the run's data: the refusal of an undefined value never names it."""
        context = self._make_context(mocker, tag_style=TagStyle.TICKS)

        with pytest.raises(Jinja2ContextError, match="Cannot use tag filter on undefined value") as exc_info:
            await tag(context, value=Undefined(), tag_name="jane.doe@acme.example")
        assert "jane.doe@acme.example" not in str(exc_info.value)

    async def test_tag_with_string_converts_to_string(self, mocker: MockerFixture) -> None:
        """Test tag filter converts plain string input."""
        context = self._make_context(mocker, tag_style=TagStyle.TICKS)

        result = await tag(context, value="hello world")

        assert "hello world" in result
        assert "```" in result

    async def test_tag_with_number_converts_to_string(self, mocker: MockerFixture) -> None:
        """Test tag filter converts number input to string."""
        context = self._make_context(mocker, tag_style=TagStyle.TICKS)

        result = await tag(context, value=42)

        assert "42" in result

    async def test_tag_with_custom_name(self, mocker: MockerFixture) -> None:
        """Test tag filter uses provided custom tag name."""
        context = self._make_context(mocker, tag_style=TagStyle.XML)

        result = await tag(context, value="content", tag_name="custom")

        assert "<custom>" in result
        assert "</custom>" in result
        assert "content" in result

    async def test_tag_with_tag_renderable(self, mocker: MockerFixture) -> None:
        """Test tag filter uses TagRenderable protocol."""
        context = self._make_context(mocker, tag_style=TagStyle.TICKS)
        renderable = _TagRenderableStub(rendered="rendered content", default_tag_name="my_stuff")

        result = await tag(context, value=renderable)

        assert renderable.render_calls == 1
        assert "rendered content" in result
        assert "my_stuff" in result  # Uses default_tag_name

    async def test_tag_with_tag_renderable_custom_name_overrides(self, mocker: MockerFixture) -> None:
        """Test custom tag name overrides TagRenderable.default_tag_name."""
        context = self._make_context(mocker, tag_style=TagStyle.XML)

        renderable = _TagRenderableStub(rendered="content", default_tag_name="default_name")

        result = await tag(context, value=renderable, tag_name="override_name")

        assert renderable.render_calls == 1
        assert "<override_name>" in result
        assert "default_name" not in result


class TestApplyTagStyle:
    """Tests for apply_tag_style helper function."""

    def _make_context(self, mocker: MockerFixture, *, tag_style: TagStyle) -> Any:
        """Create a mock Jinja2 context with specific tag style."""
        context_dict: dict[str, Any] = {
            Jinja2ContextKey.TAG_STYLE: tag_style,
        }

        context = mocker.MagicMock(spec=Context)
        context.get = lambda key, default=None: context_dict.get(key, default)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]

        return context

    @pytest.mark.parametrize(
        ("tag_style", "value", "tag_name", "expected"),
        [
            pytest.param(TagStyle.NO_TAG, "hello", "my_tag", "hello", id="no-tag-returns-the-value-unchanged"),
            pytest.param(TagStyle.TICKS, "content", None, "```\ncontent\n```", id="ticks-without-tag-name"),
            pytest.param(TagStyle.TICKS, "content", "my_tag", "my_tag: ```\ncontent\n```", id="ticks-with-tag-name"),
            pytest.param(TagStyle.XML, "content", None, "<data>\ncontent\n</data>", id="xml-defaults-to-data"),
            pytest.param(TagStyle.XML, "content", "my_tag", "<my_tag>\ncontent\n</my_tag>", id="xml-with-tag-name"),
            pytest.param(TagStyle.SQUARE_BRACKETS, "content", None, "[data]\ncontent\n[/data]", id="square-brackets-defaults-to-data"),
            pytest.param(TagStyle.SQUARE_BRACKETS, "content", "my_tag", "[my_tag]\ncontent\n[/my_tag]", id="square-brackets-with-tag-name"),
        ],
    )
    def test_apply_tag_style(self, mocker: MockerFixture, tag_style: TagStyle, value: str, tag_name: str | None, expected: str) -> None:
        context = self._make_context(mocker, tag_style=tag_style)

        assert apply_tag_style(context=context, value=value, tag_name=tag_name) == expected
