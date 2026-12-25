import pytest

from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind


class TestImageReference:
    """Tests for ImageReference and ImageReferenceKind models."""

    @pytest.mark.parametrize(
        ("variable_path", "kind"),
        [
            pytest.param("portrait", ImageReferenceKind.DIRECT, id="direct"),
            pytest.param("photos", ImageReferenceKind.DIRECT_LIST, id="direct_list"),
            pytest.param("document", ImageReferenceKind.NESTED, id="nested"),
        ],
    )
    def test_create_reference(self, variable_path: str, kind: ImageReferenceKind) -> None:
        """Any kind of image reference can be created without nested paths, NESTED included (edge case)."""
        ref = ImageReference(variable_path=variable_path, kind=kind)

        assert ref.variable_path == variable_path
        assert ref.kind == kind
        assert ref.nested_image_paths is None

    def test_create_nested_reference_with_paths(self) -> None:
        """Test creating a NESTED image reference with nested paths."""
        ref = ImageReference(
            variable_path="page",
            kind=ImageReferenceKind.NESTED,
            nested_image_paths=["text_and_images.images", "page_view"],
        )

        assert ref.variable_path == "page"
        assert ref.kind == ImageReferenceKind.NESTED
        assert ref.nested_image_paths == ["text_and_images.images", "page_view"]

    @pytest.mark.parametrize(
        ("variable_path", "kind", "expected_kind"),
        [
            pytest.param("avatar", ImageReferenceKind.DIRECT, "DIRECT", id="direct"),
            pytest.param("gallery", ImageReferenceKind.DIRECT_LIST, "DIRECT_LIST", id="direct_list"),
        ],
    )
    def test_str_representation(self, variable_path: str, kind: ImageReferenceKind, expected_kind: str) -> None:
        """Test string representation for a reference without nested paths."""
        result = str(ImageReference(variable_path=variable_path, kind=kind))

        assert expected_kind in result
        assert variable_path in result

    def test_str_representation_nested(self) -> None:
        """Test string representation for NESTED reference."""
        ref = ImageReference(
            variable_path="document",
            kind=ImageReferenceKind.NESTED,
            nested_image_paths=["cover", "pages.images"],
        )

        result = str(ref)

        assert "NESTED" in result
        assert "document" in result
        assert "cover" in result
        assert "pages.images" in result

    def test_nested_path_variable(self) -> None:
        """Test creating a reference with dotted variable path (e.g., doc.cover)."""
        ref = ImageReference(
            variable_path="doc.cover",
            kind=ImageReferenceKind.DIRECT,
        )

        assert ref.variable_path == "doc.cover"
        assert ref.kind == ImageReferenceKind.DIRECT


class TestImageReferenceKind:
    """Tests for ImageReferenceKind enum."""

    def test_kind_is_strenum(self) -> None:
        """Test that the kind can be used as a string directly."""
        kind = ImageReferenceKind.DIRECT

        # StrEnum allows direct comparison with strings
        assert kind == "direct"
        # And can be used in string formatting
        assert f"Kind: {kind}" == "Kind: direct"

    @pytest.mark.parametrize(
        ("kind", "expected_str"),
        [
            (ImageReferenceKind.DIRECT, "direct"),
            (ImageReferenceKind.DIRECT_LIST, "direct_list"),
            (ImageReferenceKind.NESTED, "nested"),
        ],
    )
    def test_all_kinds_have_string_values(self, kind: ImageReferenceKind, expected_str: str) -> None:
        """Test all ImageReferenceKind values have expected string representations."""
        assert kind == expected_str
