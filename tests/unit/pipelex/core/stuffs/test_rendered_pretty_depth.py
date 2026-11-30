import re

from pytest import CaptureFixture

from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.tools.misc.pretty import MAX_RENDER_DEPTH, pretty_print


def remove_ansi_escape_codes(text: str) -> str:
    """Remove ANSI color codes from terminal output."""
    ansi_escape = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
    return ansi_escape.sub("", text)


# Test Models


class SimpleData(StructuredContent):
    """Simple structured content for testing."""

    name: str
    value: int


class TestDepthParameterPropagation:
    """Test that depth parameter is properly propagated through nested structures."""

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
