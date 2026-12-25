"""Tests for TemplateImageAnalyzer service."""

from pathlib import Path
from typing import Callable

import pytest

from pipelex.kernel.prompt_references import ImageReferenceKind
from pipelex.pipe_operators.shared.exceptions import WithImagesFilterError
from pipelex.pipe_operators.shared.template_image_analyzer import TemplateImageAnalyzer


class TestTemplateImageAnalyzer:
    """Tests for TemplateImageAnalyzer.analyze_template_for_images()."""

    # --------------------------------------------------------------------------
    # Direct Image References
    # --------------------------------------------------------------------------

    def test_single_image_variable_creates_direct_reference(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test that a single Image variable creates a DIRECT reference."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Describe this image:\n@image",
            input_specs={"image": "Image"},
            domain_code="test_pipes",
        )

        assert len(result) == 1
        assert result[0].variable_path == "image"
        assert result[0].kind == ImageReferenceKind.DIRECT
        assert result[0].nested_image_paths is None

    def test_nested_path_to_image_creates_direct_reference(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test that a nested path to an Image field creates a DIRECT reference."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Look at this:\n@page.page_view",
            input_specs={"page": "Page"},
            domain_code="test_pipes",
        )

        assert len(result) == 1
        assert result[0].variable_path == "page.page_view"
        assert result[0].kind == ImageReferenceKind.DIRECT

    def test_image_list_input_creates_direct_list_reference(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test that Image[] input creates a DIRECT_LIST reference."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Analyze these images: $images",
            input_specs={"images": "Image[]"},
            domain_code="test_pipes",
        )

        assert len(result) == 1
        assert result[0].variable_path == "images"
        assert result[0].kind == ImageReferenceKind.DIRECT_LIST

    def test_multiple_direct_images(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test multiple direct image references in same template."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Compare:\n@image_a\nwith:\n@image_b",
            input_specs={"image_a": "Image", "image_b": "Image"},
            domain_code="test_pipes",
        )

        assert len(result) == 2
        paths = {ref.variable_path for ref in result}
        assert paths == {"image_a", "image_b"}
        for ref in result:
            assert ref.kind == ImageReferenceKind.DIRECT

    # --------------------------------------------------------------------------
    # Nested References (with_images filter)
    # --------------------------------------------------------------------------

    def test_struct_with_filter_creates_nested_reference(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test that struct with | with_images filter creates NESTED reference."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Describe: {{ page | with_images }}",
            input_specs={"page": "Page"},
            domain_code="test_pipes",
        )

        assert len(result) == 1
        assert result[0].variable_path == "page"
        assert result[0].kind == ImageReferenceKind.NESTED
        assert result[0].nested_image_paths is not None

    def test_nested_reference_includes_image_paths(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test that NESTED reference includes the paths to nested images."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="{{ page | with_images }}",
            input_specs={"page": "Page"},
            domain_code="test_pipes",
        )

        assert len(result) == 1
        nested_paths = result[0].nested_image_paths
        assert nested_paths is not None
        # Page has text_and_images.images and page_view fields
        assert "page_view" in nested_paths
        assert "text_and_images.images" in nested_paths

    # --------------------------------------------------------------------------
    # No Images Cases
    # --------------------------------------------------------------------------

    @pytest.mark.parametrize(
        ("template_source", "input_specs"),
        [
            # The page has nested images, which only the with_images filter attaches.
            pytest.param("Describe the page:\n@page", {"page": "Page"}, id="struct_without_filter"),
            pytest.param("Process this:\n@text", {"text": "Text"}, id="text"),
            pytest.param("Hello $name, your age is $age", {"name": "Text", "age": "Text"}, id="several_texts"),
        ],
    )
    def test_no_image_reference(self, load_test_library: Callable[[list[Path]], None], template_source: str, input_specs: dict[str, str]) -> None:
        """A template that reads no Image, nor a structure's images through the filter, yields no image reference."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source=template_source,
            input_specs=input_specs,
            domain_code="test_pipes",
        )

        assert result == []

    # --------------------------------------------------------------------------
    # Template Syntax Variations
    # --------------------------------------------------------------------------

    @pytest.mark.parametrize(
        "template_source",
        [
            pytest.param("Look at: $portrait", id="dollar"),
            pytest.param("Look at:\n@portrait", id="at"),
            pytest.param("Look at: {{ portrait }}", id="jinja2"),
        ],
    )
    def test_every_syntax_creates_a_direct_reference(self, load_test_library: Callable[[list[Path]], None], template_source: str) -> None:
        """An Image read with `$`, `@` or bare Jinja2 is a DIRECT reference."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source=template_source,
            input_specs={"portrait": "Image"},
            domain_code="test_pipes",
        )

        assert len(result) == 1
        assert result[0].kind == ImageReferenceKind.DIRECT

    # --------------------------------------------------------------------------
    # Validation Errors
    # --------------------------------------------------------------------------

    @pytest.mark.parametrize(
        ("template_source", "input_specs"),
        [
            pytest.param("{{ text | with_images }}", {"text": "Text"}, id="structure_without_images"),
            pytest.param("{{ image | with_images }}", {"image": "Image"}, id="image_itself"),
            # The nested images of a Dynamic are statically unknowable: refused, not guessed.
            pytest.param("Process: {{ dynamic_in | with_images }}", {"dynamic_in": "Dynamic"}, id="dynamic"),
        ],
    )
    def test_with_images_without_nested_images_raises(
        self, load_test_library: Callable[[list[Path]], None], template_source: str, input_specs: dict[str, str]
    ) -> None:
        """`| with_images` on a variable whose nested images are not known is refused, naming the filter."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        with pytest.raises(WithImagesFilterError, match="with_images"):
            TemplateImageAnalyzer.analyze_template_for_images(
                template_source=template_source,
                input_specs=input_specs,
                domain_code="test_pipes",
            )

    # --------------------------------------------------------------------------
    # Mixed References
    # --------------------------------------------------------------------------

    def test_direct_and_nested_combined(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """Test template with both direct image and nested image references."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Compare:\n@extra_photo\nwith {{ page | with_images }}",
            input_specs={"extra_photo": "Image", "page": "Page"},
            domain_code="test_pipes",
        )

        assert len(result) == 2
        kinds = {ref.kind for ref in result}
        assert kinds == {ImageReferenceKind.DIRECT, ImageReferenceKind.NESTED}

    # --------------------------------------------------------------------------
    # Dynamic concepts: no static classification
    # --------------------------------------------------------------------------

    def test_dynamic_input_yields_no_image_reference(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """A Dynamic input referenced plainly is never statically an image: its universal
        compatibility answers a different question than "is this definitely an image".
        """
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        result = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="Process this:\n@dynamic_in\nand inline $dynamic_in",
            input_specs={"dynamic_in": "Dynamic"},
            domain_code="test_pipes",
        )

        assert result == []
