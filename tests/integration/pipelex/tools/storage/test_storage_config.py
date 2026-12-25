from pipelex.config import get_config


class TestStorageConfigIntegration:
    """Integration tests for storage config values."""

    def test_config_has_local_uri_format(self) -> None:
        """The shipped format renders a FILENAME — it must not try to build the prefix.

        `{storage_scope}` is no longer a supported placeholder: the scope and the
        `generated/` leaf are composed in code, so a config that named them would
        either be rejected at boot or double the prefix.
        """
        storage_config = get_config().runtime.storage
        assert storage_config.local is not None
        assert storage_config.local.uri_format is not None
        assert "{hash}" in storage_config.local.uri_format
        assert "{extension}" in storage_config.local.uri_format
        assert "{storage_scope}" not in storage_config.local.uri_format

    def test_config_has_in_memory_uri_format(self) -> None:
        """Test that in-memory storage config has uri_format defined."""
        storage_config = get_config().runtime.storage
        assert storage_config.in_memory is not None
        assert storage_config.in_memory.uri_format is not None
        assert "{hash}" in storage_config.in_memory.uri_format
        assert "{extension}" in storage_config.in_memory.uri_format
        assert "{storage_scope}" not in storage_config.in_memory.uri_format
