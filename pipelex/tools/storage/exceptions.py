from typing import Any, ClassVar

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexConfigError, ProblemFacts
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.exceptions import ToolError


class StorageError(ToolError):
    """Base exception for storage-related errors."""

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class StorageConfigError(PipelexConfigError, StorageError):
    """Raised when a storage configuration is invalid.

    It shares the configuration code rather than a storage one: an operator handles it like any other
    configuration error.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = PipelexErrorCode.CONFIG_INVALID


class StorageFileNotFoundError(StorageError):
    """Raised when a requested file does not exist in storage.

    A stored file a run wrote or was handed has vanished, which is nobody's input, so the default is
    ``pipelex.storage.not_found``. A URI of the wrong scheme reaching a provider is a routing fault of the
    runtime, ``runtime.unexpected``.
    """

    error_code = ErrorCodeSet(default=PipelexErrorCode.STORAGE_NOT_FOUND, others=(CoreCode.RUNTIME_UNEXPECTED,))


class StorageNotConfiguredError(StorageError):
    """Raised when a ``pipelex-storage://`` URI must be read on a runtime that has no storage provider."""

    error_code = PipelexErrorCode.STORAGE_NOT_CONFIGURED


class StorageInvalidUriError(StorageError):
    """Raised when a URI is invalid (e.g., path traversal attempt or absolute path).

    The provider cannot tell who supplied the key, so the default is ``security.input_path_refused``, the
    reading of the input seam where a caller passes a storage key. A site that knows a pipe or a function
    produced the key chooses ``security.method_url_refused``, and a payload codec that finds a reference it did
    not write chooses ``runtime.unexpected``.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.SECURITY_INPUT_PATH_REFUSED,
        others=(CoreCode.SECURITY_METHOD_URL_REFUSED, CoreCode.RUNTIME_UNEXPECTED),
    )


class StorageInvalidKeyError(StorageError):
    """Raised when a storage key is invalid (e.g., contains scheme prefix)."""

    error_code = CoreCode.RUNTIME_UNEXPECTED


class StorageInvalidMetadataError(StorageError):
    """Raised when the metadata handed to a write is not what every provider can keep: an empty key, or a key or value that is not ASCII.

    The caller writes the metadata, so it is a bug of the caller, refused before anything is stored by any provider,
    as S3 would refuse it.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class StorageChecksumMismatchError(StorageError):
    """Raised when the bytes a create-only write was handed do not hash to the checksum it was handed with them.

    The caller hashes the bytes it hands over, so a mismatch is a bug of the caller, never the storage's fault.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class StorageKeyedWriteUnsupportedError(StorageError):
    """Raised when an object must be stored at a key of its writer's choosing, on a storage that chooses each address itself.

    Whoever runs the runtime chose the storage, and what needs a key, such as a delivery of a run's result files, needs
    another one.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"component": "runtime.storage.method"}


class StorageLocalError(StorageError):
    """Raised when a local filesystem storage operation fails.

    A permission or disk-full error does not heal on retry: whoever runs the runtime fixes the directory.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED


class StorageS3Error(StorageError):
    """Raised when an S3 storage operation fails.

    An S3 failure is ``pipelex.storage.unavailable`` unless S3 names its cause: a missing bucket is the
    configured bucket name, ``pipelex.config.invalid``; credentials S3 refuses are
    ``pipelex.config.credential_refused``; and credentials the runtime could not find are
    ``pipelex.config.credential_missing``.
    """

    error_code = ErrorCodeSet(
        default=PipelexErrorCode.STORAGE_UNAVAILABLE,
        others=(
            PipelexErrorCode.CONFIG_INVALID,
            PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED,
            PipelexErrorCode.CONFIG_CREDENTIAL_MISSING,
        ),
    )

    @override
    def problem_params(self) -> dict[str, Any]:
        # The kind of storage `pipelex.storage.unavailable` names; a configuration code declares no such parameter.
        return {"scheme": "s3"}


class StorageGcpError(StorageError):
    """Raised when a GCP storage operation fails.

    A GCS failure is ``pipelex.storage.unavailable`` unless GCS refuses the credentials, which is
    ``pipelex.config.credential_refused``.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = ErrorCodeSet(
        default=PipelexErrorCode.STORAGE_UNAVAILABLE, others=(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED,)
    )

    @override
    def problem_params(self) -> dict[str, Any]:
        # The kind of storage `pipelex.storage.unavailable` names; a configuration code declares no such parameter.
        return {"scheme": "gcs"}


class StorageGcpCredentialsError(StorageGcpError):
    """Raised when GCP credentials file is not found or invalid."""

    error_code = PipelexErrorCode.CONFIG_FILE_MISSING


class StoragePipelexApiError(StorageError):
    """Raised when storing or reading a file on the Pipelex platform, through its API, fails.

    A failure is ``pipelex.storage.unavailable`` unless its cause is known: an API key the platform refuses, that may not
    do what was asked, or whose workspace is gone or left by its owner, is ``pipelex.config.credential_refused``; a base
    URL that serves no such route, ``pipelex.config.invalid``; a file past the plan's size limit, or one the platform's store
    refuses, ``pipelex.storage.upload_refused``; and a request the platform calls wrong, ``runtime.unexpected``.

    No message quotes the API key, an upload grant or a file's link, each of which is a secret.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = ErrorCodeSet(
        default=PipelexErrorCode.STORAGE_UNAVAILABLE,
        others=(
            PipelexErrorCode.CONFIG_INVALID,
            PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED,
            PipelexErrorCode.STORAGE_UPLOAD_REFUSED,
            CoreCode.RUNTIME_UNEXPECTED,
        ),
    )

    def __init__(self, message: str, *, is_transient: bool = False, retry_after: float | None = None) -> None:
        """Build the failure.

        Args:
            message: What failed and why, for whoever runs the runtime.
            is_transient: Whether the same operation may succeed shortly, so that the provider tries it again.
            retry_after: How many seconds the platform asked to wait before that, when it said.
        """
        super().__init__(message)
        self.is_transient = is_transient
        self.retry_after = retry_after

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"scheme": "pipelex_api", "surface": "storage", "service": "pipelex_api"}

    @override
    def problem_facts(self) -> ProblemFacts:
        """How long the platform asked to wait before a retry, when it said."""
        return ProblemFacts(retry_after=self.retry_after)
