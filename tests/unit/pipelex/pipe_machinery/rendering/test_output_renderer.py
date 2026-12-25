"""Unit tests for output_renderer module.

Tests the render_output function to ensure it generates proper output representations
in JSON, Python, and Schema formats.
"""

import json
from unittest.mock import MagicMock

import pytest
from kajson.kajson_manager import KajsonManager
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_machinery.rendering.output_renderer import render_output


@pytest.fixture(autouse=True)
def register_image_content() -> None:
    """Register ImageContent with the class registry."""
    KajsonManager.get_class_registry().register_class(ImageContent)


def _make_image_concept() -> Concept:
    """Create an Image concept for testing."""
    return Concept(
        code="Image",
        domain_code="native",
        description="An image",
        structure_class_name="ImageContent",
    )


@pytest.fixture
def image_output_pipe(mocker: MockerFixture) -> MagicMock:
    """A mock pipe whose output is one Image, a real concept and stuff spec."""
    pipe: MagicMock = mocker.MagicMock(spec=PipeAbstract)
    pipe.type = "PipeLLM"
    pipe.output = StuffSpec(concept=_make_image_concept(), multiplicity=None)
    return pipe


class TestRenderOutputPythonFormat:
    """Tests for render_output with PYTHON format.

    The Python format should return executable Python code, not JSON containing
    Python code strings.
    """

    def test_python_format_returns_python_code_not_json(self, image_output_pipe: MagicMock) -> None:
        """Python format returns a Python instantiation, not JSON holding one in a string."""
        result = render_output(image_output_pipe, output_format=ConceptRepresentationFormat.PYTHON)

        with pytest.raises(json.JSONDecodeError):
            json.loads(result)
        assert "ImageContent(" in result, f"Expected Python instantiation syntax. Got: {result}"


class TestRenderOutputJsonFormat:
    """Tests for render_output with JSON format."""

    def test_json_format_returns_valid_json(self, image_output_pipe: MagicMock) -> None:
        """JSON format should return valid JSON."""
        result = render_output(image_output_pipe, output_format=ConceptRepresentationFormat.JSON)

        # Should be valid JSON
        parsed = json.loads(result)
        assert "concept" in parsed
        assert "content" in parsed
        assert parsed["concept"] == "native.Image"
        assert "url" in parsed["content"]


class TestRenderOutputSchemaFormat:
    """Tests for render_output with SCHEMA format."""

    def test_schema_format_returns_json_schema(self, image_output_pipe: MagicMock) -> None:
        """Schema format should return a JSON schema definition."""
        result = render_output(image_output_pipe, output_format=ConceptRepresentationFormat.SCHEMA)

        # Should be valid JSON
        parsed = json.loads(result)
        assert "concept" in parsed
        assert "content" in parsed
        # Schema should contain JSON Schema keywords
        assert "type" in parsed["content"] or "properties" in parsed["content"]
