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
        """Any kind of image reference can be created from its path and kind."""
        ref = ImageReference(variable_path=variable_path, kind=kind)

        assert ref.variable_path == variable_path
        assert ref.kind == kind

    def test_a_nested_reference_keeps_its_path_and_kind_only(self) -> None:
        """What a reference writes, in a run's graph included, does not grow with the structure it reads."""
        ref = ImageReference(variable_path="page", kind=ImageReferenceKind.NESTED)

        assert ref.model_dump(mode="json") == {"variable_path": "page", "kind": "nested", "is_optional": False}

    @pytest.mark.parametrize(
        ("variable_path", "kind", "expected_kind"),
        [
            pytest.param("avatar", ImageReferenceKind.DIRECT, "DIRECT", id="direct"),
            pytest.param("gallery", ImageReferenceKind.DIRECT_LIST, "DIRECT_LIST", id="direct_list"),
            pytest.param("document", ImageReferenceKind.NESTED, "NESTED", id="nested"),
        ],
    )
    def test_str_representation(self, variable_path: str, kind: ImageReferenceKind, expected_kind: str) -> None:
        """A reference reads as its kind and its path."""
        assert str(ImageReference(variable_path=variable_path, kind=kind)) == f"ImageReference({expected_kind}: {variable_path})"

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
