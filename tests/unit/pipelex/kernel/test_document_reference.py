import pytest

from pipelex.kernel.prompt_references import DocumentReference, DocumentReferenceKind


class TestDocumentReference:
    """Tests for DocumentReference and DocumentReferenceKind models."""

    @pytest.mark.parametrize(
        ("variable_path", "kind"),
        [
            pytest.param("report", DocumentReferenceKind.DIRECT, id="direct"),
            pytest.param("documents", DocumentReferenceKind.DIRECT_LIST, id="direct_list"),
        ],
    )
    def test_create_reference(self, variable_path: str, kind: DocumentReferenceKind) -> None:
        """Test creating a document reference of each kind."""
        ref = DocumentReference(variable_path=variable_path, kind=kind)

        assert ref.variable_path == variable_path
        assert ref.kind == kind

    @pytest.mark.parametrize(
        ("variable_path", "kind", "expected_kind"),
        [
            pytest.param("contract", DocumentReferenceKind.DIRECT, "DIRECT", id="direct"),
            pytest.param("attachments", DocumentReferenceKind.DIRECT_LIST, "DIRECT_LIST", id="direct_list"),
        ],
    )
    def test_str_representation(self, variable_path: str, kind: DocumentReferenceKind, expected_kind: str) -> None:
        """Test string representation for a reference without nested paths."""
        result = str(DocumentReference(variable_path=variable_path, kind=kind))

        assert expected_kind in result
        assert variable_path in result

    def test_nested_path_variable(self) -> None:
        """Test creating a reference with dotted variable path (e.g., submission.pdf)."""
        ref = DocumentReference(
            variable_path="submission.pdf",
            kind=DocumentReferenceKind.DIRECT,
        )

        assert ref.variable_path == "submission.pdf"
        assert ref.kind == DocumentReferenceKind.DIRECT


class TestDocumentReferenceKind:
    """Tests for DocumentReferenceKind enum."""

    def test_kind_is_strenum(self) -> None:
        """Test that the kind can be used as a string directly."""
        kind = DocumentReferenceKind.DIRECT

        # StrEnum allows direct comparison with strings
        assert kind == "direct"
        # And can be used in string formatting
        assert f"Kind: {kind}" == "Kind: direct"

    @pytest.mark.parametrize(
        ("kind", "expected_str"),
        [
            (DocumentReferenceKind.DIRECT, "direct"),
            (DocumentReferenceKind.DIRECT_LIST, "direct_list"),
        ],
    )
    def test_all_kinds_have_string_values(self, kind: DocumentReferenceKind, expected_str: str) -> None:
        """Test all DocumentReferenceKind values have expected string representations."""
        assert kind == expected_str
