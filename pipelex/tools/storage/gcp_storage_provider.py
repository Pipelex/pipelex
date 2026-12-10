import asyncio
import importlib.util
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote

from typing_extensions import override

from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.exceptions import MissingDependencyError
from pipelex.tools.storage.exceptions import (
    StorageFileNotFoundError,
    StorageGcpCredentialsError,
    StorageGcpError,
)
from pipelex.tools.storage.storage_provider_abstract import StorageKind, StorageProviderAbstract, StoredData

# GCS signed URL signing process version (v4 is recommended, v2 is deprecated)
GCS_SIGNED_URL_VERSION = "v4"


class GcpStorageProvider(StorageProviderAbstract):
    """Storage provider implementation for Google Cloud Storage.

    Files are stored in a GCS bucket with keys being path strings.
    Uses asyncio.to_thread to wrap sync GCS operations.
    """

    storage_kind: ClassVar[StorageKind] = "gcs"

    def __init__(
        self,
        bucket_name: str,
        project_id: str,
        credentials_file_path: str,
        signed_urls_lifespan: int | None,
    ) -> None:
        """Initialize the GCP storage provider.

        Args:
            bucket_name: The GCS bucket name.
            project_id: The GCP project ID.
            credentials_file_path: Path to the service account credentials JSON file.
            signed_urls_lifespan: Lifespan in seconds for signed URLs, or None if disabled.
        """
        self._bucket_name = bucket_name
        self._project_id = project_id
        self._credentials_file_path = credentials_file_path
        self._signed_urls_lifespan = signed_urls_lifespan
        self._bucket: Any = None

    def _get_bucket(self) -> Any:
        """Get or create the GCS bucket client (lazy initialization).

        Returns:
            The GCS bucket object.

        Raises:
            MissingDependencyError: If google-cloud-storage is not installed.
            StorageGcpCredentialsError: If credentials file is not found.
        """
        if self._bucket is None:
            if importlib.util.find_spec("google.cloud.storage") is None:
                lib_name = "google-cloud-storage"
                lib_extra_name = "gcp-storage"
                msg = "google-cloud-storage is required for GCP storage."
                raise MissingDependencyError(
                    lib_name,
                    lib_extra_name,
                    msg,
                )

            from google.cloud import storage  # type: ignore[import-untyped, attr-defined]  # ruff: ignore[import-outside-top-level]

            credentials_path = Path(self._credentials_file_path)
            if not credentials_path.exists():
                msg = f"GCP credentials file not found: '{self._credentials_file_path}'"
                raise StorageGcpCredentialsError(msg)

            client = storage.Client.from_service_account_json(  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType]
                self._credentials_file_path,
                project=self._project_id,
            )
            self._bucket = client.bucket(self._bucket_name)  # pyright: ignore[reportUnknownMemberType]
        return self._bucket  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType]

    def _load_with_metadata_sync(self, key: str) -> StoredData:
        """Synchronous implementation of load with metadata for use with to_thread.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            StoredData containing object contents and content_type.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        bucket = self._get_bucket()

        from google.api_core.exceptions import (  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            Forbidden,
            GoogleAPIError,
            NotFound,
            Unauthorized,
        )

        try:
            blob = bucket.blob(key)
            data: bytes = blob.download_as_bytes()
            # Reload blob metadata to get content_type
            blob.reload()
            content_type: str | None = blob.content_type
            return StoredData(data=data, mime_type=content_type)
        except NotFound as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Object not found in GCS: '{key}'"
            raise StorageFileNotFoundError(msg).with_params(scheme=self.storage_kind) from exc
        except (Forbidden, Unauthorized) as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to load object from GCS: '{key}': {exc}"
            raise StorageGcpError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED) from exc
        except GoogleAPIError as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to load object from GCS: '{key}': {exc}"
            raise StorageGcpError(msg) from exc

    @override
    async def _load_with_metadata(self, key: str) -> StoredData:
        """Load bytes from a GCS object with MIME type metadata.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            StoredData containing object contents and content_type.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        return await asyncio.to_thread(self._load_with_metadata_sync, key)

    def _load_head_sync(self, key: str, *, nb_bytes: int) -> StoredData:
        """Synchronous implementation of the head read for use with to_thread.

        Args:
            key: Storage key (without scheme prefix).
            nb_bytes: How many leading bytes to read.

        Returns:
            At most `nb_bytes` leading bytes of the object, and the type the download's response reports for it.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        bucket = self._get_bucket()

        from google.api_core.exceptions import (  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            Forbidden,
            GoogleAPIError,
            NotFound,
            RequestRangeNotSatisfiable,
            Unauthorized,
        )

        try:
            blob = bucket.blob(key)
            # The end offset is inclusive.
            data: bytes = blob.download_as_bytes(start=0, end=nb_bytes - 1)
            # The download fills the blob's properties from its response's headers, the object's recorded type included.
            content_type: str | None = blob.content_type
            return StoredData(data=data[:nb_bytes], mime_type=content_type)
        except NotFound as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Object not found in GCS: '{key}'"
            raise StorageFileNotFoundError(msg).with_params(scheme=self.storage_kind) from exc
        except RequestRangeNotSatisfiable:  # pyright: ignore[reportUnknownVariableType]
            # GCS refuses any range over an empty object: its head is empty.
            return StoredData(data=b"")
        except (Forbidden, Unauthorized) as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to load object from GCS: '{key}': {exc}"
            raise StorageGcpError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED) from exc
        except GoogleAPIError as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to load object from GCS: '{key}': {exc}"
            raise StorageGcpError(msg) from exc

    @override
    async def _load_head(self, key: str, *, nb_bytes: int) -> bytes:
        """Load the first bytes of a GCS object with a ranged download, instead of the whole object.

        Args:
            key: Storage key (without scheme prefix).
            nb_bytes: How many leading bytes to read. An object shorter than this is read whole.

        Returns:
            At most `nb_bytes` leading bytes of the object.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        stored_head = await asyncio.to_thread(self._load_head_sync, key, nb_bytes=nb_bytes)
        return stored_head.data

    @override
    async def _load_head_with_metadata(self, key: str, *, nb_bytes: int) -> StoredData:
        """Load the first bytes of a GCS object with a ranged download, with the type its response reports for it."""
        return await asyncio.to_thread(self._load_head_sync, key, nb_bytes=nb_bytes)

    def _get_existing_blob_sync(self, key: str) -> Any:
        """The blob at `key` with its metadata fetched, not its bytes.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        bucket = self._get_bucket()

        from google.api_core.exceptions import (  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            Forbidden,
            GoogleAPIError,
            Unauthorized,
        )

        try:
            # Fetches the object's metadata alone, None when there is no such object.
            blob = bucket.get_blob(key)
        except (Forbidden, Unauthorized) as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to read the metadata of the GCS object '{key}': {exc}"
            raise StorageGcpError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED) from exc
        except GoogleAPIError as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to read the metadata of the GCS object '{key}': {exc}"
            raise StorageGcpError(msg) from exc
        if blob is None:
            msg = f"Object not found in GCS: '{key}'"
            raise StorageFileNotFoundError(msg).with_params(scheme=self.storage_kind)
        return blob

    def _load_size_sync(self, key: str) -> int:
        """Synchronous implementation of the size read for use with to_thread.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        blob = self._get_existing_blob_sync(key)
        size: int = blob.size
        return size

    @override
    async def _load_size(self, key: str) -> int:
        """The size of a GCS object, read from its metadata instead of its bytes.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        return await asyncio.to_thread(self._load_size_sync, key)

    def _load_metadata_sync(self, key: str) -> Mapping[str, str]:
        """Synchronous implementation of the metadata read for use with to_thread.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        blob = self._get_existing_blob_sync(key)
        blob_metadata: dict[str, str] = blob.metadata or {}
        return {meta_key.lower(): meta_value for meta_key, meta_value in blob_metadata.items()}

    @override
    async def _load_metadata(self, key: str) -> Mapping[str, str]:
        """The custom metadata of a GCS object, read without its bytes, keys lowercase.

        Returns:
            The object's custom metadata, empty when it was stored with none.

        Raises:
            StorageFileNotFoundError: If the object does not exist.
            StorageGcpError: If the GCS operation fails.
        """
        return await asyncio.to_thread(self._load_metadata_sync, key)

    def _store_sync(self, data: bytes, *, key: str, content_type: str | None, metadata: Mapping[str, str] | None) -> None:
        """Synchronous implementation of store for use with to_thread.

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the object.
            metadata: String pairs to keep as the object's custom metadata, or None for none.

        Raises:
            StorageGcpError: If the GCS operation fails.
        """
        bucket = self._get_bucket()

        from google.api_core.exceptions import (  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            Forbidden,
            GoogleAPIError,
            Unauthorized,
        )

        try:
            blob = bucket.blob(key)
            if metadata:
                blob.metadata = dict(metadata)
            blob.upload_from_string(data, content_type=content_type)
        except (Forbidden, Unauthorized) as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to store object to GCS: '{key}': {exc}"
            raise StorageGcpError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED) from exc
        except GoogleAPIError as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to store object to GCS: '{key}': {exc}"
            raise StorageGcpError(msg) from exc

    @override
    async def _store(self, data: bytes, *, key: str, content_type: str | None, checksum_sha256_hex: str | None) -> None:
        """Store bytes to a GCS object.

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the object.
            checksum_sha256_hex: Ignored: GCS takes no SHA-256 checksum, and the client library checks the upload's own
                CRC32C or MD5 on the way.

        Raises:
            StorageGcpError: If the GCS operation fails.
        """
        await asyncio.to_thread(self._store_sync, data, key=key, content_type=content_type, metadata=None)

    @override
    async def _store_with_metadata(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,
    ) -> None:
        """Store bytes to a GCS object with its custom metadata.

        Raises:
            StorageGcpError: If the GCS operation fails.
        """
        await asyncio.to_thread(self._store_sync, data, key=key, content_type=content_type, metadata=metadata)

    def _store_if_absent_sync(self, *, data: bytes, key: str, content_type: str | None, metadata: Mapping[str, str] | None) -> bool:
        """Synchronous implementation of the create-only store for use with to_thread.

        Raises:
            StorageGcpError: If the GCS operation fails other than on the key already holding an object.
        """
        bucket = self._get_bucket()

        from google.api_core.exceptions import (  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            Forbidden,
            GoogleAPIError,
            PreconditionFailed,
            Unauthorized,
        )

        try:
            blob = bucket.blob(key)
            if metadata:
                blob.metadata = dict(metadata)
            # Generation 0 matches only an object that does not exist, so GCS creates it or answers 412.
            blob.upload_from_string(data, content_type=content_type, if_generation_match=0)
        except PreconditionFailed:  # pyright: ignore[reportUnknownVariableType]
            return False
        except (Forbidden, Unauthorized) as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to store object to GCS: '{key}': {exc}"
            raise StorageGcpError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED) from exc
        except GoogleAPIError as exc:  # pyright: ignore[reportUnknownVariableType]
            msg = f"Failed to store object to GCS: '{key}': {exc}"
            raise StorageGcpError(msg) from exc
        return True

    @override
    async def _store_if_absent(self, *, data: bytes, key: str, content_type: str | None, checksum_sha256_hex: str | None) -> bool:
        """Create a GCS object unless one exists at the key, with GCS checking the condition.

        The upload is conditional on the object's generation being 0, which only a key holding no object matches, so
        GCS creates it or refuses with `412`, the key already held. GCS checks no SHA-256: the bytes were checked
        against it before this call, and the client library checks the upload's own CRC32C or MD5 on the way.

        Args:
            data: The bytes to store, already checked against their checksum.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the object.
            checksum_sha256_hex: Checked before this call; GCS takes no SHA-256 checksum.

        Returns:
            True when this call created the object, False when the key already held one.

        Raises:
            StorageGcpError: If the GCS operation fails.
        """
        return await asyncio.to_thread(self._store_if_absent_sync, data=data, key=key, content_type=content_type, metadata=None)

    @override
    async def _store_if_absent_with_metadata(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,
    ) -> bool:
        """Create a GCS object with its custom metadata unless one exists at the key, with GCS checking the condition.

        Returns:
            True when this call created the object, False when the key already held one.

        Raises:
            StorageGcpError: If the GCS operation fails.
        """
        return await asyncio.to_thread(self._store_if_absent_sync, data=data, key=key, content_type=content_type, metadata=metadata)

    def _make_public_url(self, key: str) -> str:
        """Build a public URL for a GCS object.

        The key is percent-encoded as GCS signs it, since a caller's own upload can name a key holding
        a space, a `#` or a `?`, which a raw URL would misread.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            Public URL for the object.
        """
        return f"https://storage.googleapis.com/{self._bucket_name}/{quote(key, safe='/~')}"

    def _generate_signed_url_sync(self, key: str) -> str | None:
        """Synchronous implementation of signed URL generation for use with to_thread.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            Signed URL or public URL if signing fails.
        """
        bucket = self._get_bucket()

        from google.api_core.exceptions import (  # type: ignore[import-untyped]  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            GoogleAPIError,
        )

        try:
            blob = bucket.blob(key)
            signed_url: str = blob.generate_signed_url(
                version=GCS_SIGNED_URL_VERSION,
                expiration=timedelta(seconds=self._signed_urls_lifespan or 0),
                method="GET",
            )
            return signed_url
        except (GoogleAPIError, ValueError, TypeError, AttributeError):
            # GoogleAPIError: GCS API failures
            # ValueError/TypeError: invalid arguments
            # AttributeError: credentials that cannot sign (e.g., Application Default Credentials)
            return self._make_public_url(key)

    @override
    async def public_url(self, uri: str) -> str | None:
        """Return a URL for this storage URI.

        Args:
            uri: Full URI including pipelex-storage:// scheme.

        Returns:
            Signed URL if signed_urls_lifespan is configured, otherwise a public URL.
        """
        key = self._strip_scheme(uri)

        if self._signed_urls_lifespan is None:
            return self._make_public_url(key)

        return await asyncio.to_thread(self._generate_signed_url_sync, key)
