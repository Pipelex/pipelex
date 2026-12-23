"""An in-memory storage that chooses each file's address, as the Pipelex platform does."""

import hashlib
import re
from collections.abc import Mapping
from typing import ClassVar

from pydantic import PrivateAttr
from typing_extensions import override

from pipelex.tools.storage.exceptions import StorageInvalidUriError
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.storage.storage_provider_abstract import StoredData

_ADDRESS_PREFIX = "chosen/assets/"
_ADDRESS_PATTERN = re.compile(rf"{_ADDRESS_PREFIX}[0-9a-f]{{64}}\.[a-z0-9]+")


class AddressChoosingStorageProvider(InMemoryStorageProvider):
    """Stores under the hash of the bytes and answers that address, recording the keys it was handed.

    A key it did not choose reads as no address of its own, which it refuses as the platform does, rather than as a file
    not found: a caller that looks for a file at a key it derives fails on it.
    """

    chooses_addresses: ClassVar[bool] = True

    _handed_keys: list[str] = PrivateAttr(default_factory=list)

    @property
    def handed_keys(self) -> list[str]:
        return self._handed_keys

    @override
    async def _load_with_metadata(self, key: str) -> StoredData:
        self._refuse_derived_key(key=key)
        return await super()._load_with_metadata(key)

    @override
    async def _load_size(self, key: str) -> int:
        self._refuse_derived_key(key=key)
        return await super()._load_size(key)

    @override
    async def _load_metadata(self, key: str) -> Mapping[str, str]:
        self._refuse_derived_key(key=key)
        return await super()._load_metadata(key)

    def _refuse_derived_key(self, *, key: str) -> None:
        if not _ADDRESS_PATTERN.fullmatch(key):
            msg = f"'{key}' is not an address this storage gives."
            raise StorageInvalidUriError(msg)

    @override
    async def _store_returning_uri(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,
    ) -> str:
        self._handed_keys.append(key)
        address = f"{_ADDRESS_PREFIX}{hashlib.sha256(data).hexdigest()}.{key.rpartition('.')[2]}"
        await self._store(data, key=address, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex)
        return self._add_scheme(address)
