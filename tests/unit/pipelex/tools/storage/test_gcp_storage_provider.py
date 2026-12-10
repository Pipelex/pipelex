from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.tools.storage.exceptions import (
    StorageFileNotFoundError,
    StorageGcpCredentialsError,
    StorageGcpError,
    StorageInvalidKeyError,
)
from pipelex.tools.storage.gcp_storage_provider import GCS_SIGNED_URL_VERSION, GcpStorageProvider
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME


@pytest.mark.asyncio(loop_scope="class")
class TestGcpStorageProvider:
    """Unit tests for GcpStorageProvider using mocks for google.cloud.storage."""

    @pytest.fixture
    def gcp_bucket_name(self) -> str:
        """Return the test bucket name."""
        return "test-pipelex-bucket"

    @pytest.fixture
    def gcp_project_id(self) -> str:
        """Return the test GCP project ID."""
        return "test-project-id"

    @pytest.fixture
    def gcp_credentials_file(self, tmp_path: Path) -> str:
        """Create a mock credentials file and return its path."""
        credentials_path = tmp_path / "credentials.json"
        credentials_path.write_text('{"type": "service_account"}')
        return str(credentials_path)

    @pytest.fixture
    def mock_gcp_storage(self, mocker: MockerFixture) -> dict[str, Any]:
        """Mock the google.cloud.storage module.

        Returns a dict containing the mocked client, bucket, and blob objects
        for test assertions.
        """
        # Import the module first so it can be patched
        from google.cloud import storage  # type: ignore[import-untyped, attr-defined]  # ruff: ignore[import-outside-top-level]

        # Create mock objects
        mock_blob = mocker.MagicMock()
        mock_blob.exists.return_value = True
        mock_blob.download_as_bytes.return_value = b""
        mock_blob.upload_from_string = mocker.MagicMock()
        mock_blob.generate_signed_url.return_value = "https://storage.googleapis.com/signed-url"

        mock_bucket = mocker.MagicMock()
        mock_bucket.blob.return_value = mock_blob

        mock_client = mocker.MagicMock()
        mock_client.bucket.return_value = mock_bucket

        # Patch the Client.from_service_account_json method directly
        mock_from_service_account = mocker.patch.object(
            storage.Client,
            "from_service_account_json",
            return_value=mock_client,
        )

        return {
            "client": mock_client,
            "bucket": mock_bucket,
            "blob": mock_blob,
            "from_service_account_json": mock_from_service_account,
        }

    @pytest.fixture
    def gcp_provider_no_signed_urls(
        self,
        gcp_bucket_name: str,
        gcp_project_id: str,
        gcp_credentials_file: str,
        mock_gcp_storage: dict[str, Any],  # ruff: ignore[unused-method-argument]
    ) -> GcpStorageProvider:
        """Create a GcpStorageProvider with signed URLs disabled."""
        return GcpStorageProvider(
            bucket_name=gcp_bucket_name,
            project_id=gcp_project_id,
            credentials_file_path=gcp_credentials_file,
            signed_urls_lifespan=None,
        )

    @pytest.fixture
    def gcp_provider_with_signed_urls(
        self,
        gcp_bucket_name: str,
        gcp_project_id: str,
        gcp_credentials_file: str,
        mock_gcp_storage: dict[str, Any],  # ruff: ignore[unused-method-argument]
    ) -> GcpStorageProvider:
        """Create a GcpStorageProvider with signed URLs enabled (1 hour lifespan)."""
        return GcpStorageProvider(
            bucket_name=gcp_bucket_name,
            project_id=gcp_project_id,
            credentials_file_path=gcp_credentials_file,
            signed_urls_lifespan=3600,
        )

    async def test_store_returns_uri_with_scheme(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
    ) -> None:
        """Test that store() returns a URI with the pipelex-storage:// scheme prefix."""
        test_data = b"Hello, World!"
        key = "test/file.bin"

        returned_uri = await gcp_provider_no_signed_urls.store(data=test_data, key=key)

        assert returned_uri == f"{PIPELEX_STORAGE_SCHEME}{key}"
        assert returned_uri.startswith(PIPELEX_STORAGE_SCHEME)

    async def test_store_calls_upload_from_string(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test that store() correctly calls the GCS upload method."""
        test_data = b"Test data"
        key = "test/file.bin"
        content_type = "application/octet-stream"

        await gcp_provider_no_signed_urls.store(data=test_data, key=key, content_type=content_type)

        mock_gcp_storage["bucket"].blob.assert_called_once_with(key)
        mock_gcp_storage["blob"].upload_from_string.assert_called_once_with(
            test_data,
            content_type=content_type,
        )

    async def test_load_returns_data(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test that load() returns the data from GCS."""
        expected_data = b"Test data \x00\x01\x02\xff"
        mock_gcp_storage["blob"].download_as_bytes.return_value = expected_data

        uri = f"{PIPELEX_STORAGE_SCHEME}test/file.bin"
        loaded_data = await gcp_provider_no_signed_urls.load(uri=uri)

        assert loaded_data == expected_data

    async def test_load_with_nonexistent_key_raises_error(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test that loading a non-existent object raises StorageFileNotFoundError."""
        from google.api_core.exceptions import NotFound  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level]

        mock_gcp_storage["blob"].download_as_bytes.side_effect = NotFound("Object not found")
        nonexistent_uri = f"{PIPELEX_STORAGE_SCHEME}nonexistent/file.bin"

        with pytest.raises(StorageFileNotFoundError) as exc_info:
            await gcp_provider_no_signed_urls.load(uri=nonexistent_uri)

        assert "nonexistent/file.bin" in str(exc_info.value)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == PipelexErrorCode.STORAGE_NOT_FOUND
        assert problem.params is not None
        assert problem.params.as_wire() == {"scheme": "gcs"}

    @pytest.mark.parametrize(
        ("failure_name", "expected_code"),
        [
            ("Forbidden", PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED),
            ("Unauthorized", PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED),
            ("ServiceUnavailable", PipelexErrorCode.STORAGE_UNAVAILABLE),
        ],
    )
    async def test_load_failure_code_tells_a_refusal_from_an_outage(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
        failure_name: str,
        expected_code: PipelexErrorCode,
    ) -> None:
        """GCS refusing the credentials is the operator's configuration; any other GCS failure is storage unavailable."""
        from google.api_core import exceptions as google_exceptions  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level]

        failure_class = getattr(google_exceptions, failure_name)
        mock_gcp_storage["blob"].download_as_bytes.side_effect = failure_class("refused or down")

        with pytest.raises(StorageGcpError) as exc_info:
            await gcp_provider_no_signed_urls.load(uri=f"{PIPELEX_STORAGE_SCHEME}test/file.bin")

        assert exc_info.value.resolve_error_code() == expected_code

    async def test_store_raises_if_key_has_scheme_prefix(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
    ) -> None:
        """Test that passing a key with pipelex-storage:// prefix raises an error."""
        invalid_key = f"{PIPELEX_STORAGE_SCHEME}already/prefixed.bin"

        with pytest.raises(StorageInvalidKeyError) as exc_info:
            await gcp_provider_no_signed_urls.store(data=b"test", key=invalid_key)

        assert "should not include scheme prefix" in str(exc_info.value).lower()

    async def test_public_url_returns_public_url_when_signed_urls_disabled(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        gcp_bucket_name: str,
    ) -> None:
        """Test that public_url() returns a public URL when signed URLs are disabled."""
        key = "display/test.bin"
        uri = f"{PIPELEX_STORAGE_SCHEME}{key}"

        display = await gcp_provider_no_signed_urls.public_url(uri=uri)

        expected_url = f"https://storage.googleapis.com/{gcp_bucket_name}/{key}"
        assert display == expected_url

    async def test_public_url_percent_encodes_the_key_when_signed_urls_disabled(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        gcp_bucket_name: str,
    ) -> None:
        """A key holding a space, '+', '#' or '?' is percent-encoded as GCS signs it, so the link names the object and not a fragment or query."""
        uri = f"{PIPELEX_STORAGE_SCHEME}org/uploads/My Photo+#1?.png"

        display = await gcp_provider_no_signed_urls.public_url(uri=uri)

        assert display == f"https://storage.googleapis.com/{gcp_bucket_name}/org/uploads/My%20Photo%2B%231%3F.png"

    async def test_public_url_returns_signed_url_when_signed_urls_enabled(
        self,
        gcp_provider_with_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test that public_url() returns a signed URL when signed URLs are enabled."""
        key = "presigned/test.bin"
        uri = f"{PIPELEX_STORAGE_SCHEME}{key}"
        expected_signed_url = "https://storage.googleapis.com/signed-url?signature=xyz"
        mock_gcp_storage["blob"].generate_signed_url.return_value = expected_signed_url

        display = await gcp_provider_with_signed_urls.public_url(uri=uri)

        assert display == expected_signed_url
        mock_gcp_storage["blob"].generate_signed_url.assert_called_once_with(
            version=GCS_SIGNED_URL_VERSION,
            expiration=timedelta(seconds=3600),
            method="GET",
        )

    async def test_credentials_file_not_found_raises_error(
        self,
        gcp_bucket_name: str,
        gcp_project_id: str,
    ) -> None:
        """Test that a missing credentials file raises StorageGcpCredentialsError."""
        provider = GcpStorageProvider(
            bucket_name=gcp_bucket_name,
            project_id=gcp_project_id,
            credentials_file_path="/nonexistent/credentials.json",
            signed_urls_lifespan=None,
        )

        with pytest.raises(StorageGcpCredentialsError) as exc_info:
            await provider.store(data=b"test", key="test.bin")

        assert "credentials file not found" in str(exc_info.value).lower()

    async def test_store_with_nested_path(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test storing data in a deeply nested path structure."""
        test_data = b"nested content"
        key = "level1/level2/level3/deep_file.bin"

        returned_uri = await gcp_provider_no_signed_urls.store(data=test_data, key=key)

        assert returned_uri == f"{PIPELEX_STORAGE_SCHEME}{key}"
        mock_gcp_storage["bucket"].blob.assert_called_with(key)

    async def test_store_empty_bytes(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test storing empty bytes."""
        key = "empty.bin"

        returned_uri = await gcp_provider_no_signed_urls.store(data=b"", key=key)

        assert returned_uri == f"{PIPELEX_STORAGE_SCHEME}{key}"
        mock_gcp_storage["blob"].upload_from_string.assert_called_once_with(b"", content_type=None)

    async def test_multiple_operations_use_same_bucket(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Test that multiple operations reuse the same bucket (lazy initialization)."""
        await gcp_provider_no_signed_urls.store(data=b"data1", key="file1.bin")
        await gcp_provider_no_signed_urls.store(data=b"data2", key="file2.bin")

        # Client should only be created once (lazy initialization)
        mock_gcp_storage["from_service_account_json"].assert_called_once()

    async def test_load_head_downloads_a_byte_range(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """A head read asks GCS for the first bytes only, through an inclusive end offset."""
        mock_gcp_storage["blob"].download_as_bytes.return_value = b"%PDF-1.7"

        head = await gcp_provider_no_signed_urls.load_head(uri=f"{PIPELEX_STORAGE_SCHEME}test/file.pdf", nb_bytes=8192)

        assert head == b"%PDF-1.7"
        mock_gcp_storage["bucket"].blob.assert_called_with("test/file.pdf")
        mock_gcp_storage["blob"].download_as_bytes.assert_called_once_with(start=0, end=8191)

    async def test_a_head_read_reports_the_type_its_download_answers(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """The ranged download fills the blob's recorded type, which the head read reports beside the bytes."""
        mock_gcp_storage["blob"].download_as_bytes.return_value = b"%PDF-1.7"
        mock_gcp_storage["blob"].content_type = "application/pdf"

        stored_head = await gcp_provider_no_signed_urls.load_head_with_metadata(uri=f"{PIPELEX_STORAGE_SCHEME}test/file.pdf", nb_bytes=8192)

        assert stored_head.data == b"%PDF-1.7"
        assert stored_head.mime_type == "application/pdf"

    async def test_load_head_of_an_empty_object_is_empty(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """GCS answers a range over an empty object with 416, which is an empty head and not a failure."""
        from google.api_core.exceptions import RequestRangeNotSatisfiable  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level]

        mock_gcp_storage["blob"].download_as_bytes.side_effect = RequestRangeNotSatisfiable("Requested range not satisfiable")

        head = await gcp_provider_no_signed_urls.load_head(uri=f"{PIPELEX_STORAGE_SCHEME}test/empty.bin", nb_bytes=8192)

        assert head == b""

    async def test_load_head_of_a_missing_object_raises_not_found(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        from google.api_core.exceptions import NotFound  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level]

        mock_gcp_storage["blob"].download_as_bytes.side_effect = NotFound("Object not found")

        with pytest.raises(StorageFileNotFoundError, match=r"missing/file\.pdf"):
            await gcp_provider_no_signed_urls.load_head(uri=f"{PIPELEX_STORAGE_SCHEME}missing/file.pdf", nb_bytes=8192)

    async def test_load_size_reads_the_object_s_metadata(
        self,
        mocker: MockerFixture,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """A size read fetches the object's metadata alone, never its bytes."""
        held = mocker.MagicMock()
        held.size = 4096
        mock_gcp_storage["bucket"].get_blob.return_value = held

        size = await gcp_provider_no_signed_urls.load_size(uri=f"{PIPELEX_STORAGE_SCHEME}test/file.pdf")

        assert size == 4096
        mock_gcp_storage["bucket"].get_blob.assert_called_once_with("test/file.pdf")
        mock_gcp_storage["blob"].download_as_bytes.assert_not_called()

    async def test_load_size_of_a_missing_object_raises_not_found(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        mock_gcp_storage["bucket"].get_blob.return_value = None

        with pytest.raises(StorageFileNotFoundError, match=r"missing/file\.pdf"):
            await gcp_provider_no_signed_urls.load_size(uri=f"{PIPELEX_STORAGE_SCHEME}missing/file.pdf")

    async def test_store_if_absent_uploads_only_over_no_object(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """Generation 0 matches only a key holding no object, so GCS itself refuses to replace one."""
        created = await gcp_provider_no_signed_urls.store_if_absent(
            data=b"blob bytes", key="scope/blobs/one", content_type="application/octet-stream"
        )

        assert created is True
        mock_gcp_storage["bucket"].blob.assert_called_with("scope/blobs/one")
        mock_gcp_storage["blob"].upload_from_string.assert_called_once_with(
            b"blob bytes", content_type="application/octet-stream", if_generation_match=0
        )

    async def test_store_if_absent_over_a_held_object_is_no_error(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        from google.api_core.exceptions import PreconditionFailed  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level]

        mock_gcp_storage["blob"].upload_from_string.side_effect = PreconditionFailed("conditionNotMet")

        assert await gcp_provider_no_signed_urls.store_if_absent(data=b"blob bytes", key="scope/blobs/one") is False

    async def test_store_if_absent_maps_other_failures(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        from google.api_core.exceptions import Forbidden  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level]

        mock_gcp_storage["blob"].upload_from_string.side_effect = Forbidden("denied")

        with pytest.raises(StorageGcpError, match="denied"):
            await gcp_provider_no_signed_urls.store_if_absent(data=b"blob bytes", key="scope/blobs/one")

    async def test_store_and_store_if_absent_set_the_custom_metadata_before_the_upload(
        self,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        """The blob's custom metadata is set before the upload, which sends it with the object."""
        metadata = {"converter-version": "0.1.0", "export-options": "printed-pages"}
        uploaded_metadata: list[Any] = []
        blob = mock_gcp_storage["blob"]

        def record_metadata(*args: Any, **kwargs: Any) -> None:  # ruff: ignore[unused-function-argument]
            uploaded_metadata.append(blob.metadata)

        blob.upload_from_string.side_effect = record_metadata

        await gcp_provider_no_signed_urls.store(data=b"%PDF-", key="scope/report.docx.pdf", content_type="application/pdf", metadata=metadata)
        created = await gcp_provider_no_signed_urls.store_if_absent(data=b"%PDF-", key="scope/other.xlsx.pdf", metadata=metadata)

        assert created is True
        assert uploaded_metadata == [metadata, metadata]
        assert blob.upload_from_string.call_args_list[1].kwargs["if_generation_match"] == 0

    async def test_load_metadata_reads_the_blob_s_custom_metadata_lowercase(
        self,
        mocker: MockerFixture,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        held = mocker.MagicMock()
        held.metadata = {"Converter-Version": "0.1.0", "export-options": "printed-pages"}
        mock_gcp_storage["bucket"].get_blob.return_value = held

        metadata = await gcp_provider_no_signed_urls.load_metadata(uri=f"{PIPELEX_STORAGE_SCHEME}scope/report.docx.pdf")

        assert metadata == {"converter-version": "0.1.0", "export-options": "printed-pages"}
        mock_gcp_storage["bucket"].get_blob.assert_called_once_with("scope/report.docx.pdf")
        mock_gcp_storage["blob"].download_as_bytes.assert_not_called()

    async def test_load_metadata_of_a_blob_with_none_is_empty_and_of_a_missing_one_not_found(
        self,
        mocker: MockerFixture,
        gcp_provider_no_signed_urls: GcpStorageProvider,
        mock_gcp_storage: dict[str, Any],
    ) -> None:
        held = mocker.MagicMock()
        held.metadata = None
        mock_gcp_storage["bucket"].get_blob.return_value = held
        assert await gcp_provider_no_signed_urls.load_metadata(uri=f"{PIPELEX_STORAGE_SCHEME}scope/plain.pdf") == {}

        mock_gcp_storage["bucket"].get_blob.return_value = None
        with pytest.raises(StorageFileNotFoundError, match=r"scope/missing\.pdf"):
            await gcp_provider_no_signed_urls.load_metadata(uri=f"{PIPELEX_STORAGE_SCHEME}scope/missing.pdf")
