from typing import Any

import pytest

from pipelex.tools.misc.json_utils import deep_update


class TestDeepUpdate:
    def test_simple_key_update(self):
        """Test updating simple key-value pairs."""
        target = {"key_a": 1, "key_b": 2}
        updates = {"key_b": 3}
        deep_update(target, updates=updates)
        assert target == {"key_a": 1, "key_b": 3}

    def test_add_new_key(self):
        """Test adding new keys to target dictionary."""
        target = {"key_a": 1}
        updates = {"key_b": 2, "key_c": 3}
        deep_update(target, updates=updates)
        assert target == {"key_a": 1, "key_b": 2, "key_c": 3}

    @pytest.mark.parametrize(
        ("target", "updates", "expected"),
        [
            pytest.param(
                {"key_a": 1, "key_b": {"key_x": 2, "key_y": 3}},
                {"key_b": {"key_y": 4, "key_z": 5}},
                {"key_a": 1, "key_b": {"key_x": 2, "key_y": 4, "key_z": 5}},
                id="second_level",
            ),
            pytest.param(
                {"level_1": {"level_2": {"level_3": {"key_a": 1, "key_b": 2}}}},
                {"level_1": {"level_2": {"level_3": {"key_b": 3, "key_c": 4}}}},
                {"level_1": {"level_2": {"level_3": {"key_a": 1, "key_b": 3, "key_c": 4}}}},
                id="fourth_level",
            ),
            pytest.param(
                {"level_1": {"level_2": {"existing": "value"}}},
                {"level_1": {"level_2": {"new_key": "new_value"}, "new_level": {"key": "value"}}, "new_top": "value"},
                {"level_1": {"level_2": {"existing": "value", "new_key": "new_value"}, "new_level": {"key": "value"}}, "new_top": "value"},
                id="additions_at_several_levels",
            ),
        ],
    )
    def test_nested_dict_update(self, target: dict[str, Any], updates: dict[str, Any], expected: dict[str, Any]):
        """A key is overridden or added at whatever level of the nested dictionaries it sits."""
        deep_update(target, updates=updates)
        assert target == expected

    def test_list_override(self):
        """Test that lists are overridden, not concatenated."""
        target = {"key_a": [1, 2, 3]}
        updates = {"key_a": [4, 5]}
        deep_update(target, updates=updates)
        assert target == {"key_a": [4, 5]}

    def test_mixed_types_update(self):
        """Test updating with mixed types (primitives, dicts, lists)."""
        target = {
            "string": "old",
            "number": 1,
            "nested": {"key_a": 1},
            "array": [1, 2],
        }
        updates = {
            "string": "new",
            "number": 2,
            "nested": {"key_b": 2},
            "array": [3, 4, 5],
        }
        deep_update(target, updates=updates)
        expected = {
            "string": "new",
            "number": 2,
            "nested": {"key_a": 1, "key_b": 2},
            "array": [3, 4, 5],
        }
        assert target == expected

    def test_empty_updates(self):
        """Test that empty updates dictionary doesn't change target."""
        target = {"key_a": 1, "key_b": 2}
        updates: dict[str, Any] = {}
        deep_update(target, updates=updates)
        assert target == {"key_a": 1, "key_b": 2}

    def test_empty_target(self):
        """Test updating an empty target dictionary."""
        target: dict[str, Any] = {}
        updates = {"key_a": 1, "key_b": {"key_c": 2}}
        deep_update(target, updates=updates)
        assert target == {"key_a": 1, "key_b": {"key_c": 2}}

    def test_replace_dict_with_primitive(self):
        """Test replacing a dictionary value with a primitive."""
        target = {"key_a": {"key_b": 1}}
        updates = {"key_a": "string"}
        deep_update(target, updates=updates)
        assert target == {"key_a": "string"}

    def test_replace_primitive_with_dict(self):
        """Test replacing a primitive value with a dictionary."""
        target = {"key_a": "string"}
        updates = {"key_a": {"key_b": 1}}
        deep_update(target, updates=updates)
        assert target == {"key_a": {"key_b": 1}}

    def test_replace_list_with_primitive(self):
        """Test replacing a list with a primitive value."""
        target = {"key_a": [1, 2, 3]}
        updates = {"key_a": "string"}
        deep_update(target, updates=updates)
        assert target == {"key_a": "string"}

    def test_replace_primitive_with_list(self):
        """Test replacing a primitive value with a list."""
        target = {"key_a": "string"}
        updates = {"key_a": [1, 2, 3]}
        deep_update(target, updates=updates)
        assert target == {"key_a": [1, 2, 3]}

    @pytest.mark.parametrize(
        ("target", "updates", "expected"),
        [
            pytest.param({"key_a": 1, "key_b": None}, {"key_a": None, "key_b": 2}, {"key_a": None, "key_b": 2}, id="none"),
            pytest.param({"flag_a": True, "flag_b": False}, {"flag_a": False, "flag_b": True}, {"flag_a": False, "flag_b": True}, id="boolean"),
            pytest.param({"int_val": 1, "float_val": 1.5}, {"int_val": 2.5, "float_val": 3}, {"int_val": 2.5, "float_val": 3}, id="numeric"),
        ],
    )
    def test_scalar_values_overwrite(self, target: dict[str, Any], updates: dict[str, Any], expected: dict[str, Any]):
        """A scalar overrides whatever it replaces, None, False and a number of another type included."""
        deep_update(target, updates=updates)
        assert target == expected

    def test_empty_list_override(self):
        """Test that empty lists override non-empty lists."""
        target = {"key_a": [1, 2, 3]}
        updates: dict[str, Any] = {"key_a": []}
        deep_update(target, updates=updates)
        assert target == {"key_a": []}

    def test_empty_dict_merge(self):
        """Test merging with empty nested dictionaries."""
        target = {"key_a": {"key_b": 1}}
        updates: dict[str, Any] = {"key_a": {}}
        deep_update(target, updates=updates)
        # Empty dict should merge but not change existing keys
        assert target == {"key_a": {"key_b": 1}}

    def test_complex_nested_structure(self):
        """Test a complex nested structure with multiple levels and types."""
        target = {
            "config": {
                "database": {
                    "host": "localhost",
                    "port": 5432,
                    "credentials": {
                        "username": "admin",
                    },
                },
                "features": ["feature_a", "feature_b"],
            },
            "version": "1.0.0",
        }
        updates = {
            "config": {
                "database": {
                    "port": 3306,
                    "credentials": {
                        "password": "secret",
                    },
                },
                "features": ["feature_c"],
                "cache": {"enabled": True},
            },
            "version": "1.1.0",
        }
        deep_update(target, updates=updates)
        expected = {
            "config": {
                "database": {
                    "host": "localhost",
                    "port": 3306,
                    "credentials": {
                        "username": "admin",
                        "password": "secret",
                    },
                },
                "features": ["feature_c"],
                "cache": {"enabled": True},
            },
            "version": "1.1.0",
        }
        assert target == expected

    def test_list_of_dicts(self):
        """Test that lists of dictionaries are overridden, not merged."""
        target = {"items": [{"id": 1, "name": "item1"}, {"id": 2, "name": "item2"}]}
        updates = {"items": [{"id": 3, "name": "item3"}]}
        deep_update(target, updates=updates)
        assert target == {"items": [{"id": 3, "name": "item3"}]}
