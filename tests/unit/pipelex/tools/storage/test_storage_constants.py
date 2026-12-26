from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME


class TestStorageConstants:
    """Unit tests for storage module constants."""

    def test_pipelex_storage_scheme_constant_value(self) -> None:
        """Test that PIPELEX_STORAGE_SCHEME has the expected value."""
        assert PIPELEX_STORAGE_SCHEME == "pipelex-storage://"
