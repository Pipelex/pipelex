import hashlib
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import ClassVar, Literal, NamedTuple

from mthds.protocol.problem.registry import CoreCode

from pipelex.system.read_stand_ins import ensure_reads_not_stood_in
from pipelex.tools.misc.filetype_utils import is_single_media_type
from pipelex.tools.storage.exceptions import (
    StorageChecksumMismatchError,
    StorageFileNotFoundError,
    StorageInvalidKeyError,
    StorageInvalidMetadataError,
    StorageKeyedWriteUnsupportedError,
)

PIPELEX_STORAGE_SCHEME = "pipelex-storage://"

# The kind of storage a provider is, as the `scheme` parameter of the `pipelex.storage.*` codes names it: one Pipelex
# ships, or `plugin` for a storage plugin's own.
StorageKind = Literal["local", "s3", "gcs", "memory", "pipelex_api", "plugin"]


class StoredData(NamedTuple):
    """Data returned from storage with optional MIME type metadata."""

    data: bytes
    mime_type: str | None = None


class CappedStoredData(NamedTuple):
    """What a read under a cap found: the object, or, for one past the cap, how large the provider could tell it is.

    ``stored`` is ``None`` for an object past the cap. ``size`` is then its size when the provider sized it or read it
    whole, and the bytes read when it stopped reading one past the cap, which ``is_size_exact`` tells apart.
    """

    stored: StoredData | None
    size: int
    is_size_exact: bool = True


class StorageProviderAbstract(ABC):
    """Abstract base class for storage providers.

    Provides common URI scheme handling (strip/add scheme) and defines
    the interface for concrete storage providers.

    Subclasses must implement:
        - _load_with_metadata(key): Load data with MIME type by key (without scheme)
        - _store(data, key, content_type, checksum_sha256_hex): Store data
        - public_url(uri): Return human-readable link for URI

    **Object metadata.** `store` and `store_if_absent` take an optional `metadata`, a few string pairs kept beside the
    object, and `load_metadata` reads them back without the body; a kept PDF records what made it this way. A provider
    that keeps metadata overrides `_store_with_metadata`, `_store_if_absent_with_metadata` and `_load_metadata`, as the
    ones Pipelex ships do. One that does not, a storage plugin written before metadata existed included, keeps working
    unchanged: what it is handed is not stored, and `load_metadata` answers None for an object it holds. Keys are read
    back lowercase, as S3 returns them, so a caller writes them lowercase; keys are non-empty and keys and values are
    ASCII, as S3 requires, which `store` and `store_if_absent` check for every provider before anything is stored.

    **Content type.** The `content_type` of `store` and `store_if_absent` is one media type, a bare `type/subtype`
    optionally followed by `;` parameters, with no comma and no control character, so a reader that serves the stored
    type, a browser among them, can read no second type out of it (`is_single_media_type`). Both check it for every provider before
    anything is stored, and refuse another as a fault of their caller: the runtime reduces every type a caller declares
    before it stores a file (`pipelex.tools.misc.filetype_utils.declared_media_type`).

    **Addresses.** A provider stores an object at the key it is handed, so its URI is that key under the scheme. One
    whose storage chooses each object's address itself, as the Pipelex platform names an upload by its bytes, sets
    `chooses_addresses` and overrides `_store_returning_uri`: the URI `store` returns is then the only address of the
    object, and nothing is ever found at the key. A caller that reads an object back uses the URI `store` returned, and
    one that must find it at a key it derives, `store_if_absent` among them, reads `chooses_addresses` first.

    A subclass holding a client open between operations overrides ``teardown`` to close it.

    A provider Pipelex ships names its kind in ``storage_kind``, the ``scheme`` its refusals carry; a plugin's provider
    keeps the default, ``plugin``.
    """

    storage_kind: ClassVar[StorageKind] = "plugin"

    # Whether the storage chooses each object's address, the key handed to `store` giving only the object's file name.
    chooses_addresses: ClassVar[bool] = False

    @property
    def keeps_metadata(self) -> bool:
        """Whether the provider keeps the metadata stored beside an object, which is what overriding `_load_metadata` says.

        A caller that trusts an object at a derived key only when its metadata vouches for it reads this before it keys
        anything that way: with a provider that keeps none, `load_metadata` answers None, which says nothing about what
        made the object.
        """
        return type(self)._load_metadata is not StorageProviderAbstract._load_metadata  # ruff: ignore[private-member-access] - the override itself is the answer

    @property
    def creates_only_when_absent(self) -> bool:
        """Whether `store_if_absent` creates an object only when its key is free, which is what overriding the hook it writes through says.

        `store_if_absent` writes through `_store_if_absent_with_metadata`, whatever metadata it is handed: a provider
        overriding that hook answers for itself, as the metadata-keeping ones are told to, and the default hands the
        write on to `_store_if_absent`, whose own override then answers. The default of `_store_if_absent` looks the key
        up, then stores, so two writers racing on one free key may both store, the last one winning: a caller whose
        racing writers could write different bytes at one key reads this before relying on it.
        """
        provider_class = type(self)
        if provider_class._store_if_absent_with_metadata is not StorageProviderAbstract._store_if_absent_with_metadata:  # ruff: ignore[private-member-access] - the override itself is the answer
            return True
        return provider_class._store_if_absent is not StorageProviderAbstract._store_if_absent  # ruff: ignore[private-member-access] - the override itself is the answer

    def _strip_scheme(self, uri: str) -> str:
        """Extract key from URI, raising error if invalid.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.

        Returns:
            The key part without the scheme prefix.

        Raises:
            StorageFileNotFoundError: If URI doesn't start with the expected scheme.
        """
        if not uri.startswith(PIPELEX_STORAGE_SCHEME):
            # A URI of another scheme reaching this provider is a routing fault of the runtime, not a missing file.
            msg = f"Invalid URI '{uri}': must start with '{PIPELEX_STORAGE_SCHEME}'"
            raise StorageFileNotFoundError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        return uri.removeprefix(PIPELEX_STORAGE_SCHEME)

    def _key_to_read(self, *, uri: str) -> str:
        """The key of an object about to be read, for which a validation's dry run has a stand-in (`pipelex.system.read_stand_ins`)."""
        ensure_reads_not_stood_in(what="a stored object")
        return self._strip_scheme(uri)

    def _add_scheme(self, key: str) -> str:
        """Build URI from key, raising error if key already has scheme.

        Args:
            key: Storage key without scheme prefix.

        Returns:
            Full URI with PIPELEX_STORAGE_SCHEME prefix.

        Raises:
            StorageInvalidKeyError: If key already contains the scheme prefix.
        """
        if key.startswith(PIPELEX_STORAGE_SCHEME):
            msg = f"Key should not include scheme prefix: '{key}'"
            raise StorageInvalidKeyError(msg)
        return f"{PIPELEX_STORAGE_SCHEME}{key}"

    async def load(self, uri: str) -> bytes:
        """Load data from storage.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.

        Returns:
            The stored bytes.
        """
        stored_data = await self.load_with_metadata(uri)
        return stored_data.data

    async def load_with_metadata(self, uri: str) -> StoredData:
        """Load data from storage with MIME type metadata.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.

        Returns:
            StoredData containing bytes and optional MIME type.
        """
        key = self._key_to_read(uri=uri)
        return await self._load_with_metadata(key)

    @abstractmethod
    async def _load_with_metadata(self, key: str) -> StoredData:
        """Load data from storage by key with MIME type metadata.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            StoredData containing bytes and optional MIME type.
        """

    async def load_head(self, uri: str, *, nb_bytes: int) -> bytes:
        """Load the first bytes of a stored object, which is all identifying its format needs.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.
            nb_bytes: How many leading bytes to read. An object shorter than this is read whole.

        Returns:
            At most `nb_bytes` leading bytes of the object.
        """
        key = self._key_to_read(uri=uri)
        return await self._load_head(key, nb_bytes=nb_bytes)

    async def _load_head(self, key: str, *, nb_bytes: int) -> bytes:
        """Load the first bytes of an object by key.

        This default loads the whole object and slices it, so a provider that cannot read a byte
        range, an external storage plugin included, keeps working unchanged. A provider that can
        read a range overrides it.

        Args:
            key: Storage key (without scheme prefix).
            nb_bytes: How many leading bytes to read.

        Returns:
            At most `nb_bytes` leading bytes of the object.
        """
        stored_data = await self._load_with_metadata(key)
        return stored_data.data[:nb_bytes]

    async def load_head_with_metadata(self, uri: str, *, nb_bytes: int) -> StoredData:
        """Load the first bytes of a stored object, with the media type the provider recorded for it when it reports one.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.
            nb_bytes: How many leading bytes to read. An object shorter than this is read whole.

        Returns:
            At most `nb_bytes` leading bytes of the object, and its recorded media type, `None` when the provider reports
            none in the read.
        """
        key = self._key_to_read(uri=uri)
        return await self._load_head_with_metadata(key, nb_bytes=nb_bytes)

    async def _load_head_with_metadata(self, key: str, *, nb_bytes: int) -> StoredData:
        """Load the first bytes of an object by key, with its recorded media type.

        This default reads a range through `_load_head` when the provider overrides it, which reports no media type, and
        otherwise loads the whole object with its metadata and slices it. A provider whose ranged read also answers the
        object's recorded type overrides this hook.
        """
        if self._overrides(hook_name="_load_head"):
            return StoredData(data=await self._load_head(key, nb_bytes=nb_bytes))
        stored_data = await self._load_with_metadata(key)
        return StoredData(data=stored_data.data[:nb_bytes], mime_type=stored_data.mime_type)

    async def load_with_metadata_capped(self, uri: str, *, max_bytes: int) -> CappedStoredData:
        """Load an object with its MIME type unless it is past ``max_bytes``, holding as little of one past it as the provider allows.

        A provider that sizes an object without reading it, by overriding ``_load_size``, has one past the cap refused
        unread. One that reads a byte range, by overriding ``_load_head``, has it read only to one byte past the cap; the
        type it recorded is then not read, and an object within the cap is returned without one. One that does neither,
        an external storage plugin written to the required methods alone, can only read the object whole, which it does
        once, and an object past the cap is dropped once read.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.
            max_bytes: The most bytes the caller takes.

        Returns:
            The object and its size, or, past the cap, no object and the size the provider could tell.
        """
        # Each read goes through its public method, which a provider wrapping another's reads may override; the hooks
        # a provider overrides say only which of the reads is cheap.
        stored: StoredData
        if self._overrides(hook_name="_load_size"):
            size = await self.load_size(uri)
            if size > max_bytes:
                return CappedStoredData(stored=None, size=size)
            stored = await self.load_with_metadata(uri)
        elif self._overrides(hook_name="_load_head"):
            head = await self.load_head(uri, nb_bytes=max_bytes + 1)
            if len(head) > max_bytes:
                return CappedStoredData(stored=None, size=len(head), is_size_exact=False)
            stored = StoredData(data=head)
        else:
            stored = await self.load_with_metadata(uri)
        # The size a provider reports can be less than what it serves, and an object can grow between the two reads.
        if len(stored.data) > max_bytes:
            return CappedStoredData(stored=None, size=len(stored.data))
        return CappedStoredData(stored=stored, size=len(stored.data))

    @classmethod
    def _overrides(cls, *, hook_name: str) -> bool:
        """Whether this provider replaces the default of one of the hooks, which says what it can read cheaply."""
        return getattr(cls, hook_name) is not getattr(StorageProviderAbstract, hook_name)

    async def load_size(self, uri: str) -> int:
        """The size of a stored object in bytes, read without its bytes where the provider can.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.

        Returns:
            The object's length in bytes.
        """
        key = self._key_to_read(uri=uri)
        return await self._load_size(key)

    async def _load_size(self, key: str) -> int:
        """The size of an object by key.

        This default loads the whole object and measures it, so a provider that cannot read an object's
        metadata alone, an external storage plugin included, keeps working unchanged. A provider that can
        overrides it, and `load_with_metadata_capped` then refuses an object past its cap unread.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            The object's length in bytes.
        """
        stored_data = await self._load_with_metadata(key)
        return len(stored_data.data)

    async def store(
        self,
        data: bytes,
        *,
        key: str,
        content_type: str | None = None,
        checksum_sha256_hex: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> str:
        """Store data and return full URI with scheme.

        A provider whose storage can check a write's checksum, as S3 can, sends the bytes' SHA-256 with every write, so
        the storage refuses a body that arrived damaged and keeps the checksum beside the object. A caller that hashed
        the bytes already, for their key, passes the digest, so they are not hashed again. Unlike `store_if_absent`,
        which checks a checksum handed to it, this trusts the caller's, which is the hash of bytes the caller holds, and
        S3 still refuses a body that does not match it.

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix), of which a provider that chooses its addresses reads the file name alone.
            content_type: Optional MIME type for the data (used by cloud providers).
            checksum_sha256_hex: The SHA-256 of `data` in lowercase hexadecimal, when the caller has it, or None.
            metadata: String pairs to keep beside the object, replacing any it had, or None for none. A provider that
                keeps no metadata ignores them.

        Returns:
            Full URI with PIPELEX_STORAGE_SCHEME prefix: the address to read the object at, which is not the key's when
            the provider chooses its addresses.

        Raises:
            StorageInvalidMetadataError: If a metadata key is empty, or a key or value is not ASCII.
            ValueError: If `content_type` is not one media type.
        """
        self._add_scheme(key)
        _check_content_type(content_type=content_type, key=key)
        _check_metadata(metadata=metadata, key=key)
        return await self._store_returning_uri(
            data=data, key=key, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex, metadata=metadata
        )

    async def _store_returning_uri(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,
    ) -> str:
        """Store data and answer the URI it is read at.

        This default stores at the key, through `_store_with_metadata`, and answers the key's URI. Only a provider that
        sets `chooses_addresses` overrides it, to answer the address its storage chose.

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the data.
            checksum_sha256_hex: The SHA-256 of `data`, or None.
            metadata: String pairs to keep beside the object, or None for none.

        Returns:
            Full URI with PIPELEX_STORAGE_SCHEME prefix.
        """
        await self._store_with_metadata(data=data, key=key, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex, metadata=metadata)
        return self._add_scheme(key)

    async def _store_with_metadata(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,  # ruff: ignore[unused-method-argument] - dropped by a provider keeping none
    ) -> None:
        """Store data and the metadata kept beside it.

        This default stores the data alone, through `_store`, so a provider that keeps no metadata, an external storage
        plugin included, keeps working: the metadata is dropped. A provider that keeps metadata overrides it.

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the data.
            checksum_sha256_hex: The SHA-256 of `data`, or None, handed on to `_store`.
            metadata: String pairs to keep beside the object, or None for none.
        """
        await self._store(data=data, key=key, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex)

    @abstractmethod
    async def _store(self, data: bytes, *, key: str, content_type: str | None, checksum_sha256_hex: str | None) -> None:
        """Store data in storage.

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the data.
            checksum_sha256_hex: The SHA-256 of `data` in lowercase hexadecimal, or None when the caller has not hashed
                the bytes. A provider whose storage checks a write's checksum sends it, hashing the bytes itself when it
                is None; another ignores it.
        """

    async def store_if_absent(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None = None,
        checksum_sha256_hex: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> bool:
        """Create the object at `key` unless one exists there, and say whether this call created it.

        A create-only write never replaces an object: when the key already holds one, nothing is written and the
        answer is False, whatever the object holds. With `checksum_sha256_hex`, the bytes are checked against it
        before anything is sent, and a provider whose storage can check a write's checksum itself sends it too, so
        the object holds exactly the bytes the checksum names (S3 checks `x-amz-checksum-sha256` against the body it
        receives).

        Args:
            data: The bytes to store.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the data (used by cloud providers).
            checksum_sha256_hex: The SHA-256 of `data` in lowercase hexadecimal, or None to send no checksum.
            metadata: String pairs to keep beside the object this call creates, or None for none. An object already at
                the key keeps its own. A provider that keeps no metadata ignores them.

        Returns:
            True when this call created the object, False when the key already held one.

        Raises:
            StorageInvalidKeyError: If the key includes the scheme prefix.
            StorageKeyedWriteUnsupportedError: If the provider chooses its addresses, so nothing can be created at the key.
            StorageChecksumMismatchError: If `data` does not hash to `checksum_sha256_hex`.
            StorageInvalidMetadataError: If a metadata key is empty, or a key or value is not ASCII.
            ValueError: If `content_type` is not one media type.
        """
        self._add_scheme(key)
        if self.chooses_addresses:
            msg = f"Nothing can be created at the key '{key}': the {self.storage_kind} storage chooses the address of each file it stores."
            raise StorageKeyedWriteUnsupportedError(msg)
        _check_content_type(content_type=content_type, key=key)
        _check_metadata(metadata=metadata, key=key)
        if checksum_sha256_hex is not None and hashlib.sha256(data).hexdigest() != checksum_sha256_hex:
            msg = f"The bytes to store under '{key}' do not hash to the checksum {checksum_sha256_hex!r} given with them: nothing was stored."
            raise StorageChecksumMismatchError(msg)
        return await self._store_if_absent_with_metadata(
            data=data, key=key, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex, metadata=metadata
        )

    async def _store_if_absent_with_metadata(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,  # ruff: ignore[unused-method-argument] - dropped by a provider keeping none
    ) -> bool:
        """Create the object at `key`, with the metadata kept beside it, unless one exists there.

        This default creates the object alone, through `_store_if_absent`, so a provider that keeps no metadata, an
        external storage plugin included, keeps working: the metadata is dropped. A provider that keeps metadata
        overrides it, and writes the metadata only with an object this call creates.

        Args:
            data: The bytes to store, already checked against `checksum_sha256_hex`.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the data.
            checksum_sha256_hex: The SHA-256 of `data`, or None.
            metadata: String pairs to keep beside the object, or None for none.

        Returns:
            True when this call created the object, False when the key already held one.
        """
        return await self._store_if_absent(data=data, key=key, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex)

    async def _store_if_absent(self, *, data: bytes, key: str, content_type: str | None, checksum_sha256_hex: str | None) -> bool:
        """Create the object at `key` unless one exists there, by key.

        This default looks the key up, then stores the bytes when it holds nothing, so a provider that cannot make a
        write conditional, an external storage plugin included, keeps working. Two writers racing on one free key may
        then both store, the last one winning, which a caller keying objects by their content, as a blob store does,
        can live with, since both write the same bytes. A provider that can create an object only when its key is
        free overrides it, and a storage that refuses unconditional writes needs that override.

        Args:
            data: The bytes to store, already checked against `checksum_sha256_hex`.
            key: Storage key (without scheme prefix).
            content_type: Optional MIME type for the data.
            checksum_sha256_hex: The SHA-256 of `data`, or None, handed on to `_store`.

        Returns:
            True when this call stored the object, False when the key already held one.
        """
        try:
            await self._load_size(key)
        except StorageFileNotFoundError:
            await self._store(data=data, key=key, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex)
            return True
        return False

    async def load_metadata(self, uri: str) -> Mapping[str, str] | None:
        """The metadata kept beside a stored object, read without its bytes where the provider can.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.

        Returns:
            The object's metadata, its keys lowercase, empty when it was stored with none; None when the provider keeps
            no metadata, which says nothing about what made the object.

        Raises:
            StorageFileNotFoundError: If no object exists at the URI.
        """
        key = self._key_to_read(uri=uri)
        return await self._load_metadata(key)

    async def _load_metadata(self, key: str) -> Mapping[str, str] | None:
        """The metadata kept beside an object, by key.

        This default keeps none: it checks the object exists, through `_load_size`, and answers None, so a provider that
        keeps no metadata, an external storage plugin included, keeps working. A provider that keeps metadata overrides
        it, answering the keys lowercase.

        Args:
            key: Storage key (without scheme prefix).

        Returns:
            The object's metadata, or None when the provider keeps none.

        Raises:
            StorageFileNotFoundError: If no object exists at the key.
        """
        await self._load_size(key)
        return None

    def teardown(self) -> None:
        """Release what the provider keeps open between operations, such as a client and its connections.

        The runtime's teardown calls it on the provider it booted with, from synchronous code, possibly on the thread
        running the event loop the provider served. This default holds nothing. A provider that keeps a client
        bound to an event loop closes it on that loop, scheduling the close on a loop still running rather than
        waiting for it, and must still work afterwards, opening a new client on its next operation.
        """

    @abstractmethod
    async def public_url(self, uri: str) -> str | None:
        """Return human-readable link for this URI.

        Args:
            uri: Full URI including PIPELEX_STORAGE_SCHEME prefix.

        Returns:
            Human-readable link for debugging/display.
        """


def _check_content_type(*, content_type: str | None, key: str) -> None:
    """Refuse a content type that is not one media type, before any provider stores it.

    A caller in the runtime never passes one, so the refusal is a programming error, raised as a `ValueError`. The
    message names the key and not the type, which can hold a caller's content.

    Raises:
        ValueError: If `content_type` is not one media type.
    """
    if content_type is None or is_single_media_type(media_type=content_type):
        return
    msg = f"The content type to store under '{key}' is not one media type: it must be <type>/<subtype>, optionally followed by ; parameters."
    raise ValueError(msg)


def _check_metadata(*, metadata: Mapping[str, str] | None, key: str) -> None:
    """Refuse metadata some provider cannot keep, so every provider refuses what S3 would.

    Raises:
        StorageInvalidMetadataError: If a metadata key is empty, or a key or value is not ASCII.
    """
    if not metadata:
        return
    for meta_key, meta_value in metadata.items():
        if not meta_key or not meta_key.isascii() or not meta_value.isascii():
            msg = f"The metadata to store under '{key}' holds the key {meta_key!r}: metadata keys are non-empty, and keys and values ASCII."
            raise StorageInvalidMetadataError(msg)
