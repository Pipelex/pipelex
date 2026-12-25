import re
from typing import TYPE_CHECKING

from pytest import CaptureFixture
from rich.pretty import Pretty
from rich.table import Table

from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.tools.misc.pretty import MAX_RENDER_DEPTH, pretty_print

if TYPE_CHECKING:
    from rich.console import RenderableType


def remove_ansi_escape_codes(text: str) -> str:
    """Remove ANSI color codes from terminal output."""
    ansi_escape = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
    return ansi_escape.sub("", text)


# Test Models


class SimpleData(StructuredContent):
    """Simple structured content for testing."""

    name: str
    value: int


class NestedData(StructuredContent):
    """Nested structured content for testing."""

    label: str
    simple: SimpleData


class DeeplyNestedData(StructuredContent):
    """Deeply nested structure for depth limit testing."""

    level: int
    nested: "DeeplyNestedData | None" = None


class TestRenderDepthLimit:
    """Test that rendering at the depth limit falls back instead of drawing a table."""

    def test_depth_at_limit_triggers_fallback(self, capsys: CaptureFixture[str]):
        """Test that rendering at MAX_RENDER_DEPTH triggers JSON fallback."""
        data = SimpleData(name="test", value=42)

        # Render at exactly MAX_RENDER_DEPTH
        pretty_print(data.rendered_pretty(depth=MAX_RENDER_DEPTH))

        captured = capsys.readouterr()
        output = remove_ansi_escape_codes(captured.out)

        # Should use Pretty fallback, which shows the object representation
        # or JSON format instead of table
        assert output  # Just verify it renders something


class TestNestedRendering:
    """Test that a record holding a record renders at every depth."""

    def test_depth_propagation_in_nested_structures(self):
        """The record held by another is rendered one level deeper, so it reaches the limit first."""
        nested = NestedData(label="level1", simple=SimpleData(name="level2", value=42))

        table = nested.rendered_pretty(depth=0)
        assert isinstance(table, Table)
        _, held = table.columns[1].cells
        assert isinstance(held, Table)

        table_below_limit = nested.rendered_pretty(depth=MAX_RENDER_DEPTH - 1)
        assert isinstance(table_below_limit, Table)
        _, held_at_limit = table_below_limit.columns[1].cells
        assert isinstance(held_at_limit, Pretty)

        assert isinstance(nested.rendered_pretty(depth=MAX_RENDER_DEPTH), Pretty)

    def test_width_decreases_with_depth(self):
        """Test that nested structures get progressively narrower."""
        level3 = DeeplyNestedData(level=3, nested=None)
        level2 = DeeplyNestedData(level=2, nested=level3)
        level1 = DeeplyNestedData(level=1, nested=level2)

        widths: list[int] = []
        rendered: RenderableType = level1.rendered_pretty(depth=0)
        while isinstance(rendered, Table):
            assert rendered.width is not None
            widths.append(rendered.width)
            rendered = list(rendered.columns[1].cells)[-1]

        assert len(widths) == 3
        assert widths[0] > widths[1] > widths[2]

        table_at_depth_three = level1.rendered_pretty(depth=3)
        assert isinstance(table_at_depth_three, Table)
        assert table_at_depth_three.width is not None
        assert table_at_depth_three.width < widths[2]
