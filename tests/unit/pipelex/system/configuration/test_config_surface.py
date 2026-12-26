"""Unit tests for the reserved `[meta]` strip shared by every configuration surface.

The key is reserved so a later project can stamp a schema version into a file without that
being a breaking change today. Nothing writes it, but every configuration-surface reader must
already tolerate it — otherwise the first file that carries one fails an `extra="forbid"`
model and takes the boot with it.
"""

from typing import Any

import pytest

from pipelex.system.configuration.config_surface import strip_reserved_meta


class TestStripReservedMeta:
    @pytest.mark.parametrize(
        ("config_dict", "expected"),
        [
            # The whole `[meta]` goes when `schema_version` was all it held
            pytest.param({"meta": {"schema_version": 3}, "pipelex": {"kept": True}}, {"pipelex": {"kept": True}}, id="now_empty_table_removed"),
            # Only the reserved key is ours to strip: anything else under `[meta]` must go on failing validation
            # loudly rather than being swallowed along with the key that is
            pytest.param({"meta": {"schema_version": 3, "something_else": "x"}}, {"meta": {"something_else": "x"}}, id="other_keys_kept"),
            # The overwhelmingly common case, since nothing writes the key
            pytest.param({"pipelex": {"kept": True}}, {"pipelex": {"kept": True}}, id="no_reserved_key"),
            # `meta = "oops"` is not the reserved shape, so it is not this helper's to remove
            pytest.param({"meta": "oops"}, {"meta": "oops"}, id="non_table_meta_left_for_validation"),
        ],
    )
    def test_only_the_reserved_key_is_stripped(self, config_dict: dict[str, Any], expected: dict[str, Any]) -> None:
        strip_reserved_meta(config_dict=config_dict)
        assert config_dict == expected
