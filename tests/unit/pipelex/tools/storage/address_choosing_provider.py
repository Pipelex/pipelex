"""An in-memory storage that chooses each file's address, as the Pipelex platform does."""

import hashlib
from collections.abc import Mapping
from typing import ClassVar

from pydantic import PrivateAttr
from typing_extensions import override

from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider


class AddressChoosingStorageProvider(InMemoryStorageProvider):
    """Stores under the hash of the bytes and answers that address, recording the keys it was handed."""

    chooses_addresses: ClassVar[bool] = True

    _handed_keys: list[str] = PrivateAttr(default_factory=list)

    @property
    def handed_keys(self) -> list[str]:
        return self._handed_keys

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
        address = f"org/ws/assets/{hashlib.sha256(data).hexdigest()}.{key.rpartition('.')[2]}"
        await self._store(data, key=address, content_type=content_type, checksum_sha256_hex=checksum_sha256_hex)
        return self._add_scheme(address)
