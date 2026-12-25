import os

import pytest

from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import (
    ResolvedBase64DataUrl,
    ResolvedHttpUrl,
    ResolvedLocalPath,
    ResolvedPipelexStorage,
    UriKind,
)
from pipelex.tools.uri.uri_resolver import resolve_uri
from pipelex.urls import URLs


class TestResolveUriHttpUrls:
    """Tests for resolving HTTP/HTTPS URLs."""

    @pytest.mark.parametrize(
        "uri",
        [
            pytest.param(URLs.png_example_1, id="png"),
            pytest.param(URLs.txt_example, id="txt"),
            pytest.param("https://example.com/api?key=value&other=123", id="query-params"),
            pytest.param("https://example.com/page#section", id="fragment"),
        ],
    )
    def test_resolve_http_url(self, uri: str) -> None:
        """HTTP and HTTPS URLs resolve to ResolvedHttpUrl, their query and fragment preserved."""
        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.HTTP_URL
        assert isinstance(resolved_uri, ResolvedHttpUrl)
        assert resolved_uri.url == uri
        assert resolved_uri.original == uri


class TestResolveUriLocalPaths:
    """Tests for resolving local file paths."""

    @pytest.mark.parametrize(
        "uri",
        [
            pytest.param("/home/user/documents/file.txt", id="absolute-unix-path"),
            pytest.param(f"user{os.sep}documents{os.sep}file.txt", id="relative-path-with-separator"),
            pytest.param("document.pdf", id="file-name-only"),
            pytest.param("readme", id="file-name-without-extension"),
            pytest.param("/path/to/http_config.txt", id="http-in-file-name"),
            pytest.param("", id="empty-string"),
        ],
    )
    def test_resolve_local_path(self, uri: str) -> None:
        """Paths, file names and the empty string resolve to ResolvedLocalPath, unchanged."""
        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.LOCAL_PATH
        assert isinstance(resolved_uri, ResolvedLocalPath)
        assert resolved_uri.path == uri
        assert resolved_uri.original == uri


class TestResolveUriFileUri:
    """Tests for resolving file:// URIs."""

    @pytest.mark.parametrize(
        ("uri", "expected_path"),
        [
            pytest.param("file:///home/user/file.txt", "/home/user/file.txt", id="unix"),
            pytest.param("file:///home/user/my%20document.txt", "/home/user/my document.txt", id="encoded-space"),
            pytest.param("file:///home/user/file%20%26%20more.txt", "/home/user/file & more.txt", id="encoded-special-chars"),
            # The path includes the leading slash from the URI
            pytest.param("file:///C:/Users/user/file.txt", "/C:/Users/user/file.txt", id="windows-style"),
        ],
    )
    def test_resolve_file_uri(self, uri: str, expected_path: str) -> None:
        """file:// URIs are converted to local paths, percent-decoded."""
        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.LOCAL_PATH
        assert isinstance(resolved_uri, ResolvedLocalPath)
        assert resolved_uri.path == expected_path
        assert resolved_uri.original == uri


class TestResolveUriPipelexStorage:
    """Tests for resolving pipelex-storage:// URIs."""

    def test_resolve_pipelex_storage_uri(self) -> None:
        """Test that pipelex-storage:// URIs are resolved_uri to ResolvedPipelexStorage."""
        uri = f"{PIPELEX_STORAGE_SCHEME}images/photo.png"

        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.PIPELEX_STORAGE
        assert isinstance(resolved_uri, ResolvedPipelexStorage)
        assert resolved_uri.storage_uri == uri
        assert resolved_uri.original == uri

    def test_resolve_pipelex_storage_uri_nested_path(self) -> None:
        """Test pipelex-storage:// URIs with nested paths."""
        uri = f"{PIPELEX_STORAGE_SCHEME}user123/run456/outputs/image.jpg"

        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.PIPELEX_STORAGE
        assert isinstance(resolved_uri, ResolvedPipelexStorage)
        assert resolved_uri.storage_uri == uri

    def test_resolve_pipelex_storage_takes_precedence(self) -> None:
        """Test that pipelex-storage:// is detected before path separator check."""
        uri = f"{PIPELEX_STORAGE_SCHEME}path/with/separators/file.bin"

        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.PIPELEX_STORAGE
        assert isinstance(resolved_uri, ResolvedPipelexStorage)


class TestResolveUriBase64DataUrl:
    """Tests for resolving base64 data URLs."""

    @pytest.mark.parametrize(
        ("topic", "uri", "expected_mime_type", "expected_base64_data"),
        [
            (
                "png",
                "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
                "image/png",
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
            ),
            (
                "jpeg",
                "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof",
                "image/jpeg",
                "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof",
            ),
            (
                "pdf",
                "data:application/pdf;base64,JVBERi0xLjQKJeLjz9MKMyAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFI+PgplbmRvYmo=",
                "application/pdf",
                "JVBERi0xLjQKJeLjz9MKMyAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFI+PgplbmRvYmo=",
            ),
            ("webp", "data:image/webp;base64,UklGRhYAAABXRUJQVlA4TAoAAAAvAAAAABPpAA==", "image/webp", "UklGRhYAAABXRUJQVlA4TAoAAAAvAAAAABPpAA=="),
            ("header with a charset", "data:text/plain;charset=utf-8;base64,aGVsbG8=", "text/plain;charset=utf-8", "aGVsbG8="),
            ("uppercase scheme and marker", "DATA:text/plain;BASE64,aGVsbG8=", "text/plain", "aGVsbG8="),
            ("empty header", "data:;base64,aGVsbG8=", None, "aGVsbG8="),
            ("payload holding a comma", "data:text/plain;base64,aGVs,bG8=", "text/plain", "aGVs,bG8="),
        ],
    )
    def test_resolve_base64_data_url_reads_the_header_up_to_the_first_comma(
        self, topic: str, uri: str, expected_mime_type: str | None, expected_base64_data: str
    ) -> None:
        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.BASE64_DATA_URL, topic
        assert isinstance(resolved_uri, ResolvedBase64DataUrl), topic
        assert resolved_uri.mime_type == expected_mime_type, topic
        assert resolved_uri.base64_data == expected_base64_data, topic
        assert resolved_uri.original == uri


class TestResolveUriEdgeCases:
    """Tests for edge cases and validation."""

    def test_resolve_file_in_http_url(self) -> None:
        """Test that 'file' in an HTTP URL doesn't trigger file path detection."""
        uri = "https://example.com/download/file.txt"

        resolved_uri = resolve_uri(uri)

        assert resolved_uri.kind == UriKind.HTTP_URL
        assert isinstance(resolved_uri, ResolvedHttpUrl)

    @pytest.mark.parametrize(
        "uri",
        [
            "data:text/plain,Hello%20World",
            "data:application/pdf;,text/plain;base64,aGVsbG8=",
            "data:image/png;base64aGVsbG8=",
        ],
    )
    def test_data_url_that_is_not_base64_is_refused(self, uri: str) -> None:
        """A data URL that is not base64, its header ending at its first comma, resolves to nothing: no reader takes it."""
        with pytest.raises(DataUrlError):
            resolve_uri(uri)


class TestUriKindEnum:
    """Tests for the UriKind StrEnum."""

    def test_uri_kind_values(self) -> None:
        """Test that UriKind has the expected values."""
        assert UriKind.HTTP_URL == "http_url"
        assert UriKind.LOCAL_PATH == "local_path"
        assert UriKind.PIPELEX_STORAGE == "pipelex_storage"
        assert UriKind.BASE64_DATA_URL == "base64_data_url"

    def test_uri_kind_is_string(self) -> None:
        """Test that UriKind values work as strings."""
        assert str(UriKind.HTTP_URL) == "http_url"
        assert f"{UriKind.LOCAL_PATH}" == "local_path"

    def test_uri_kind_desc_property(self) -> None:
        """Test that UriKind.desc returns human-readable descriptions."""
        assert UriKind.HTTP_URL.desc == "HTTP URL"
        assert UriKind.LOCAL_PATH.desc == "Local path"
        assert UriKind.PIPELEX_STORAGE.desc == "Pipelex Storage"
        assert UriKind.BASE64_DATA_URL.desc == "Base64 data URL"


class TestResolvedUriTypeUnion:
    """Tests for the ResolvedUri union type."""

    @pytest.mark.parametrize(
        ("uri", "expected_kind"),
        [
            ("https://example.com", UriKind.HTTP_URL),
            ("http://example.com", UriKind.HTTP_URL),
            ("/absolute/path.txt", UriKind.LOCAL_PATH),
            ("relative/path.txt", UriKind.LOCAL_PATH),
            ("filename.txt", UriKind.LOCAL_PATH),
            ("file:///home/user/file.txt", UriKind.LOCAL_PATH),
            (f"{PIPELEX_STORAGE_SCHEME}key/file.bin", UriKind.PIPELEX_STORAGE),
            ("data:image/png;base64,abc", UriKind.BASE64_DATA_URL),
        ],
    )
    def test_resolve_uri_returns_correct_kind(self, uri: str, expected_kind: UriKind) -> None:
        """Test that resolve_uri returns the correct kind for various URIs."""
        resolved_uri = resolve_uri(uri)
        assert resolved_uri.kind == expected_kind


class TestResolvedUriMatchCase:
    """Tests demonstrating match/case pattern matching with ResolvedUri types.

    These tests verify that:
    1. Class pattern matching works correctly with ResolvedUri discriminated union
    2. Type narrowing allows direct attribute access without isinstance assertions
    3. All union variants are properly handled (exhaustiveness)
    """

    def test_match_case_http_url(self) -> None:
        """Test match/case correctly narrows type to ResolvedHttpUrl."""
        resolved_uri = resolve_uri("https://api.example.com/data")

        result: str
        match resolved_uri:
            case ResolvedHttpUrl():
                # Type is narrowed: can access .url directly
                result = f"HTTP: {resolved_uri.url}"
            case ResolvedLocalPath():
                result = f"Path: {resolved_uri.path}"
            case ResolvedPipelexStorage():
                result = f"Storage: {resolved_uri.storage_uri}"
            case ResolvedBase64DataUrl():
                result = f"Data: {resolved_uri.mime_type}"

        assert result == "HTTP: https://api.example.com/data"

    def test_match_case_local_path(self) -> None:
        """Test match/case correctly narrows type to ResolvedLocalPath."""
        resolved_uri = resolve_uri("/home/user/document.pdf")

        result: str
        match resolved_uri:
            case ResolvedHttpUrl():
                result = f"HTTP: {resolved_uri.url}"
            case ResolvedLocalPath():
                # Type is narrowed: can access .path directly
                result = f"Path: {resolved_uri.path}"
            case ResolvedPipelexStorage():
                result = f"Storage: {resolved_uri.storage_uri}"
            case ResolvedBase64DataUrl():
                result = f"Data: {resolved_uri.mime_type}"

        assert result == "Path: /home/user/document.pdf"

    def test_match_case_pipelex_storage(self) -> None:
        """Test match/case correctly narrows type to ResolvedPipelexStorage."""
        uri = f"{PIPELEX_STORAGE_SCHEME}run123/output.png"
        resolved_uri = resolve_uri(uri)

        result: str
        match resolved_uri:
            case ResolvedHttpUrl():
                result = f"HTTP: {resolved_uri.url}"
            case ResolvedLocalPath():
                result = f"Path: {resolved_uri.path}"
            case ResolvedPipelexStorage():
                # Type is narrowed: can access .storage_uri directly
                result = f"Storage: {resolved_uri.storage_uri}"
            case ResolvedBase64DataUrl():
                result = f"Data: {resolved_uri.mime_type}"

        assert result == f"Storage: {uri}"

    def test_match_case_base64_data_url(self) -> None:
        """Test match/case correctly narrows type to ResolvedBase64DataUrl."""
        resolved_uri = resolve_uri("data:image/webp;base64,UklGRhYA")

        result: str
        match resolved_uri:
            case ResolvedHttpUrl():
                result = f"HTTP: {resolved_uri.url}"
            case ResolvedLocalPath():
                result = f"Path: {resolved_uri.path}"
            case ResolvedPipelexStorage():
                result = f"Storage: {resolved_uri.storage_uri}"
            case ResolvedBase64DataUrl():
                # Type is narrowed: can access .mime_type and .base64_data directly
                result = f"Data: {resolved_uri.mime_type}, {len(resolved_uri.base64_data)} chars"

        assert result == "Data: image/webp, 8 chars"

    def test_match_case_combined_cases(self) -> None:
        """Test match/case with combined case patterns using | operator."""
        test_uris = [
            "https://example.com/file.txt",
            "/local/file.txt",
            f"{PIPELEX_STORAGE_SCHEME}key",
            "data:text/plain;base64,SGVsbG8=",
        ]

        results: list[str] = []
        for uri in test_uris:
            resolved_uri = resolve_uri(uri)
            match resolved_uri:
                case ResolvedHttpUrl() | ResolvedLocalPath():
                    # Both provide path-like access
                    results.append("fetchable")
                case ResolvedPipelexStorage() | ResolvedBase64DataUrl():
                    # Both require special handling
                    results.append("special")

        assert results == ["fetchable", "fetchable", "special", "special"]

    def test_match_case_access_common_attributes(self) -> None:
        """Test that common attributes (kind, original) are accessible in all cases."""
        uris = [
            "https://example.com",
            "/path/to/file",
            f"{PIPELEX_STORAGE_SCHEME}key",
            "data:image/png;base64,abc",
        ]

        for uri in uris:
            resolved_uri = resolve_uri(uri)
            # .original is always available on base class
            assert resolved_uri.original == uri
            # .kind is always available and matches the case
            match resolved_uri:
                case ResolvedHttpUrl():
                    assert resolved_uri.kind == UriKind.HTTP_URL
                case ResolvedLocalPath():
                    assert resolved_uri.kind == UriKind.LOCAL_PATH
                case ResolvedPipelexStorage():
                    assert resolved_uri.kind == UriKind.PIPELEX_STORAGE
                case ResolvedBase64DataUrl():
                    assert resolved_uri.kind == UriKind.BASE64_DATA_URL
