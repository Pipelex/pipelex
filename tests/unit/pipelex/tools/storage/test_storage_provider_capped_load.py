"""A capped read holds as little of an object past its cap as the provider allows: unread, read to the cap, or read once."""

import pytest
from typing_extensions import override

from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, CappedStoredData, StorageProviderAbstract, StoredData

_URI = f"{PIPELEX_STORAGE_SCHEME}scope/photo.png"
_BYTES = b"0123456789"
_NB_BYTES = len(_BYTES)


class _WholeReadProvider(StorageProviderAbstract):
    """A plugin written to the required methods alone: it can only read an object whole."""

    def __init__(self) -> None:
        self.nb_whole_reads = 0
        self.head_reads: list[int] = []
        self.nb_size_reads = 0

    @override
    async def _load_with_metadata(self, key: str) -> StoredData:
        self.nb_whole_reads += 1
        return StoredData(data=_BYTES, mime_type="image/png")

    @override
    async def _store(self, data: bytes, *, key: str, content_type: str | None, checksum_sha256_hex: str | None) -> None:
        raise NotImplementedError

    @override
    async def public_url(self, uri: str) -> str | None:
        return None


class _RangeReadProvider(_WholeReadProvider):
    """A plugin that reads a byte range but cannot size an object without reading it."""

    @override
    async def _load_head(self, key: str, *, nb_bytes: int) -> bytes:
        self.head_reads.append(nb_bytes)
        return _BYTES[:nb_bytes]


class _SizingProvider(_RangeReadProvider):
    """A provider that sizes an object from its metadata, reporting ``reported_size``."""

    def __init__(self, *, reported_size: int = _NB_BYTES) -> None:
        super().__init__()
        self.reported_size = reported_size

    @override
    async def _load_size(self, key: str) -> int:
        self.nb_size_reads += 1
        return self.reported_size


@pytest.mark.asyncio(loop_scope="class")
class TestLoadWithMetadataCapped:
    async def test_a_sizing_provider_refuses_an_object_past_the_cap_unread(self) -> None:
        provider = _SizingProvider()

        capped = await provider.load_with_metadata_capped(_URI, max_bytes=len(_BYTES) - 1)

        assert capped == CappedStoredData(stored=None, size=len(_BYTES))
        assert provider.nb_whole_reads == 0
        assert provider.head_reads == []

    async def test_a_sizing_provider_serves_an_object_at_the_cap_with_its_type(self) -> None:
        provider = _SizingProvider()

        capped = await provider.load_with_metadata_capped(_URI, max_bytes=len(_BYTES))

        assert capped == CappedStoredData(stored=StoredData(data=_BYTES, mime_type="image/png"), size=len(_BYTES))

    async def test_an_object_longer_than_its_reported_size_is_refused_once_read(self) -> None:
        """A provider that reports less than it serves, or an object that grew, is held to the cap by what was read."""
        provider = _SizingProvider(reported_size=1)

        capped = await provider.load_with_metadata_capped(_URI, max_bytes=len(_BYTES) - 1)

        assert capped == CappedStoredData(stored=None, size=len(_BYTES))

    async def test_a_range_reading_provider_reads_one_byte_past_the_cap_at_most(self) -> None:
        provider = _RangeReadProvider()

        capped = await provider.load_with_metadata_capped(_URI, max_bytes=4)

        assert capped == CappedStoredData(stored=None, size=5, is_size_exact=False)
        assert provider.head_reads == [5]
        assert provider.nb_whole_reads == 0

    async def test_a_range_reading_provider_serves_an_object_within_the_cap_from_its_range(self) -> None:
        provider = _RangeReadProvider()

        capped = await provider.load_with_metadata_capped(_URI, max_bytes=len(_BYTES))

        assert capped == CappedStoredData(stored=StoredData(data=_BYTES), size=len(_BYTES))
        assert provider.nb_whole_reads == 0

    async def test_a_whole_reading_provider_reads_an_object_once(self) -> None:
        """Without a cheaper read, the object is read whole once, never once to be sized and again to be served."""
        provider = _WholeReadProvider()

        refused = await provider.load_with_metadata_capped(_URI, max_bytes=len(_BYTES) - 1)
        served = await provider.load_with_metadata_capped(_URI, max_bytes=len(_BYTES))

        assert refused == CappedStoredData(stored=None, size=len(_BYTES))
        assert served == CappedStoredData(stored=StoredData(data=_BYTES, mime_type="image/png"), size=len(_BYTES))
        assert provider.nb_whole_reads == 2
