"""Tests for model deck validation helper methods with intentionally bad data.

These tests verify that the validation logic correctly detects invalid references.
"""

import pytest

from pipelex.cogt.model_backends.model_type import ModelType
from tests.unit.pipelex.cogt.models.model_deck_validation_utils import (
    find_circular_aliases,
    find_invalid_alias_targets,
    find_invalid_waterfall_entries,
)


class TestModelDeckValidationHelpers:
    """Test validation helper methods with synthetic bad data."""

    # ============================================================
    # Test data fixtures
    # ============================================================

    @pytest.fixture
    def known_model_handles(self) -> dict[str, set[ModelType]]:
        """A small set of valid model handles with their types for testing."""
        return {
            "gpt-4o": {ModelType.LLM},
            "claude-3-opus": {ModelType.LLM},
            "gemini-pro": {ModelType.LLM},
            "mistral-ocr": {ModelType.TEXT_EXTRACTOR},
            "dall-e-3": {ModelType.IMG_GEN},
        }

    @pytest.fixture
    def valid_aliases(self) -> dict[str, str]:
        """Valid aliases pointing to known handles."""
        return {
            "smart": "gpt-4o",
            "default": "@smart",
        }

    @pytest.fixture
    def valid_waterfalls(self) -> dict[str, list[str]]:
        """Valid waterfalls containing known handles and aliases."""
        return {
            "fallback": ["gpt-4o", "claude-3-opus"],
        }

    # ============================================================
    # Alias validation tests
    # ============================================================

    @pytest.mark.parametrize(
        ("bad_aliases", "expected_model_type", "expected_alias_name", "expected_reason"),
        [
            pytest.param({"broken": "nonexistent-model"}, ModelType.LLM, "broken", "not found in backends", id="unknown_handle"),
            pytest.param({"broken": "$some_preset"}, ModelType.LLM, "broken", "cannot reference presets", id="preset"),
            pytest.param(
                {"llm-alias": "dall-e-3"},
                ModelType.LLM,
                "llm-alias",
                "has type 'img_gen' but expected 'llm'",
                id="llm_alias_to_img_gen_model",
            ),
            pytest.param(
                {"extractor-alias": "gpt-4o"},
                ModelType.TEXT_EXTRACTOR,
                "extractor-alias",
                "has type 'llm' but expected 'text_extractor'",
                id="extract_alias_to_llm_model",
            ),
        ],
    )
    def test_detects_invalid_alias_target(
        self,
        valid_aliases: dict[str, str],
        valid_waterfalls: dict[str, list[str]],
        known_model_handles: dict[str, set[ModelType]],
        bad_aliases: dict[str, str],
        expected_model_type: ModelType,
        expected_alias_name: str,
        expected_reason: str,
    ):
        """An alias naming an unknown handle, a preset or a model of the wrong type is detected."""
        invalid_refs = find_invalid_alias_targets(
            aliases=bad_aliases,
            all_aliases=valid_aliases,
            all_waterfalls=valid_waterfalls,
            known_model_handles=known_model_handles,
            expected_model_type=expected_model_type,
        )

        assert len(invalid_refs) == 1
        assert invalid_refs[0][0] == expected_alias_name
        assert expected_reason in invalid_refs[0][2]

    # ============================================================
    # Waterfall validation tests
    # ============================================================

    @pytest.mark.parametrize(
        ("bad_waterfalls", "expected_waterfall_name", "expected_index", "expected_reason"),
        [
            pytest.param({"broken": ["gpt-4o", "~other_waterfall"]}, "broken", 1, "cannot contain other waterfalls", id="another_waterfall"),
            pytest.param({"broken": ["$some_preset"]}, "broken", 0, "cannot contain presets", id="preset"),
            pytest.param({"broken": ["gpt-4o", "dall-e-3"]}, "broken", 1, "has type 'img_gen' but expected 'llm'", id="wrong_model_type"),
            # An empty waterfall would cause an IndexError at runtime; it is reported under the special index -1.
            pytest.param({"empty-waterfall": []}, "empty-waterfall", -1, "cannot be empty", id="empty"),
        ],
    )
    def test_detects_invalid_waterfall_entry(
        self,
        valid_aliases: dict[str, str],
        known_model_handles: dict[str, set[ModelType]],
        bad_waterfalls: dict[str, list[str]],
        expected_waterfall_name: str,
        expected_index: int,
        expected_reason: str,
    ):
        """A waterfall containing another waterfall, a preset or a model of the wrong type, or containing nothing, is detected."""
        invalid_refs = find_invalid_waterfall_entries(
            waterfalls=bad_waterfalls,
            all_aliases=valid_aliases,
            known_model_handles=known_model_handles,
            expected_model_type=ModelType.LLM,
        )

        assert len(invalid_refs) == 1
        assert invalid_refs[0][0] == expected_waterfall_name
        assert invalid_refs[0][1] == expected_index
        assert expected_reason in invalid_refs[0][3]

    # ============================================================
    # Circular reference tests
    # ============================================================

    @pytest.mark.parametrize(
        ("circular_aliases", "expected_members"),
        [
            pytest.param({"loop": "@loop"}, {"loop"}, id="direct"),
            pytest.param({"alpha": "@beta", "beta": "@alpha"}, {"alpha", "beta"}, id="indirect"),
            # The runtime follows an unprefixed reference when the target is itself an alias key, so a cycle
            # written without @ prefixes is a cycle too, and validation once missed it.
            pytest.param({"alpha": "beta", "beta": "alpha"}, {"alpha", "beta"}, id="unprefixed"),
            pytest.param({"alpha": "@beta", "beta": "gamma", "gamma": "alpha"}, {"alpha", "beta", "gamma"}, id="mixed_prefix"),
        ],
    )
    def test_detects_circular_alias(self, circular_aliases: dict[str, str], expected_members: set[str]):
        """A direct, indirect, unprefixed or mixed-prefix circular alias is detected, once."""
        cycles = find_circular_aliases(aliases=circular_aliases)

        assert len(cycles) == 1
        assert expected_members <= set(cycles[0][1])

    def test_no_cycle_when_unprefixed_target_is_not_alias_key(self):
        """Unprefixed reference to a non-alias key does not create a cycle."""
        aliases = {
            "alpha": "gpt-4o",  # gpt-4o is not an alias key, so no cycle
        }

        cycles = find_circular_aliases(aliases=aliases)

        assert len(cycles) == 0
