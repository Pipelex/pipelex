import pytest

from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract


@pytest.mark.asyncio(loop_scope="class")
class TestStorageProviders:
    """Integration tests for both Local and InMemory storage providers."""

    async def test_uri_format_from_config(
        self,
        storage_provider: StorageProviderAbstract,
        uri_format: str,
    ) -> None:
        """Test that the URI format from config works correctly for building storage keys."""
        test_data = b"config format test"
        hash_value = "abc123def456"
        extension = "png"

        # `uri_format` renders the FILENAME only. The prefix — the scope and the
        # `generated/` leaf — is composed in code by `GeneratedContentFactory`,
        # precisely so a config cannot omit it; asserting a scope segment here
        # would be asserting against a string this format no longer produces.
        filename = uri_format.format(hash=hash_value, extension=extension)

        returned_uri = await storage_provider.store(data=test_data, key=filename)
        loaded_data = await storage_provider.load(uri=returned_uri)

        assert loaded_data == test_data
        assert hash_value in filename
        assert extension in filename
        assert not filename.startswith("/")

    async def test_store_multiple_files_isolated(self, storage_provider: StorageProviderAbstract) -> None:
        """Test that multiple files are stored and retrieved independently."""
        data1 = b"first file content"
        data2 = b"second file content"
        data3 = b"third file content"

        uri1 = await storage_provider.store(data=data1, key="multi/file1.bin")
        uri2 = await storage_provider.store(data=data2, key="multi/file2.bin")
        uri3 = await storage_provider.store(data=data3, key="multi/file3.bin")

        assert await storage_provider.load(uri=uri1) == data1
        assert await storage_provider.load(uri=uri2) == data2
        assert await storage_provider.load(uri=uri3) == data3
