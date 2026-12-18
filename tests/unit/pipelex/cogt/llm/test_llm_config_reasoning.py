import pytest
from pydantic import ValidationError

from pipelex.cogt.config_cogt import LLMConfig
from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.system.exceptions import ConfigValidationError

_DEFAULT_EFFORT_TO_BUDGET_MAPS: dict[str, dict[str, int]] = {
    "anthropic": {"none": 0, "minimal": 512, "low": 1024, "medium": 5000, "high": 16384, "xhigh": 32768, "max": 65536},
    "gemini": {"none": 0, "minimal": 512, "low": 1024, "medium": 5000, "high": 16384, "xhigh": 32768, "max": 65536},
}

_DEFAULT_OPENAI_LEVEL_MAP: dict[str, str] = {
    "none": "none",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "xhigh",
}

_DEFAULT_ANTHROPIC_LEVEL_MAP: dict[str, str] = {
    "none": "disabled",
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

_DEFAULT_GOOGLE_LEVEL_MAP: dict[str, str] = {
    "none": "disabled",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
    "max": "high",
}

_DEFAULT_MISTRAL_LEVEL_MAP: dict[str, str] = {
    "none": "disabled",
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "max",
    "max": "max",
}


def _spec_declaring_no_levels() -> InferenceModelSpec:
    return InferenceModelSpec(
        backend_name="test",
        name="test-model",
        sdk="test_sdk",
        model_type=ModelType.LLM,
        model_id="test-model-id",
        outputs=["text"],
        costs={CostCategory.INPUT: 1.0, CostCategory.OUTPUT: 1.0},
        thinking_mode=ThinkingMode.MANUAL,
        max_tokens=None,
        max_prompt_images=None,
    )


def _make_llm_config(
    effort_to_budget_maps: dict[str, dict[str, int]] | None = None,
    openai_level_map: dict[str, str] | None = None,
    anthropic_level_map: dict[str, str] | None = None,
    google_level_map: dict[str, str] | None = None,
    mistral_level_map: dict[str, str] | None = None,
    schema_reask_max_attempts: int = 3,
) -> LLMConfig:
    """Helper to build a minimal LLMConfig for testing."""
    maps: dict[str, dict[str, int]] = _DEFAULT_EFFORT_TO_BUDGET_MAPS if effort_to_budget_maps is None else effort_to_budget_maps
    return LLMConfig(
        instructor={  # type: ignore[arg-type]
            "is_dump_kwargs_enabled": False,
            "is_dump_response_enabled": False,
            "is_dump_error_enabled": False,
        },
        openai={
            "effort_to_level_map": openai_level_map or _DEFAULT_OPENAI_LEVEL_MAP,
            "default_reasoning_levels": ["none", "minimal", "low", "medium", "high", "xhigh"],
        },  # type: ignore[arg-type]
        anthropic={  # type: ignore[arg-type]
            "structured_output_timeout_seconds": 1200,
            "effort_to_level_map": anthropic_level_map or _DEFAULT_ANTHROPIC_LEVEL_MAP,
        },
        google={
            "effort_to_level_map": google_level_map or _DEFAULT_GOOGLE_LEVEL_MAP,
            "default_reasoning_levels": ["minimal", "low", "medium", "high"],
        },  # type: ignore[arg-type]
        mistral={
            "effort_to_level_map": mistral_level_map or _DEFAULT_MISTRAL_LEVEL_MAP,
            "default_reasoning_levels": ["high"],
        },  # type: ignore[arg-type]
        schema_reask_max_attempts=schema_reask_max_attempts,
        is_structure_prompt_enabled=True,
        default_max_images=100,
        is_dump_text_prompts_enabled=False,
        is_dump_response_text_enabled=False,
        generic_templates={},
        effort_to_budget_maps=maps,
    )


class TestLLMConfigReasoning:
    """Tests for LLMConfig validation: effort budget maps, reasoning-level lookup, and schema_reask_max_attempts bounds."""

    @pytest.mark.parametrize(
        ("family", "effort", "expected_budget"),
        [
            pytest.param("anthropic", ReasoningEffort.NONE, 0, id="anthropic_none"),
            pytest.param("anthropic", ReasoningEffort.MINIMAL, 512, id="anthropic_minimal"),
            pytest.param("anthropic", ReasoningEffort.LOW, 1024, id="anthropic_low"),
            pytest.param("anthropic", ReasoningEffort.MEDIUM, 5000, id="anthropic_medium"),
            pytest.param("anthropic", ReasoningEffort.HIGH, 16384, id="anthropic_high"),
            pytest.param("anthropic", ReasoningEffort.XHIGH, 32768, id="anthropic_xhigh"),
            pytest.param("anthropic", ReasoningEffort.MAX, 65536, id="anthropic_max"),
            pytest.param("gemini", ReasoningEffort.NONE, 0, id="gemini_none"),
        ],
    )
    def test_get_reasoning_budget(self, family: str, effort: ReasoningEffort, expected_budget: int):
        """Every effort reads its budget from the family's effort-to-budget map."""
        config = _make_llm_config()
        assert config.get_reasoning_budget(family=family, effort=effort) == expected_budget

    def test_get_reasoning_budget_unknown_family_raises(self):
        config = _make_llm_config()
        with pytest.raises(ConfigValidationError, match="No effort-to-budget map found"):
            config.get_reasoning_budget(family="unknown_family", effort=ReasoningEffort.HIGH)

    def test_validator_missing_effort_level_raises(self):
        incomplete_maps = {
            "anthropic": {"none": 0, "low": 1024, "medium": 5000, "high": 16384},
            # missing "minimal" and "max"
        }
        with pytest.raises(ConfigValidationError, match="Missing reasoning effort levels"):
            _make_llm_config(effort_to_budget_maps=incomplete_maps)

    def test_validator_invalid_effort_level_raises(self):
        invalid_maps = {
            "anthropic": {"none": 0, "minimal": 512, "low": 1024, "medium": 5000, "high": 16384, "xhigh": 32768, "max": 65536, "ultra": 999999},
        }
        with pytest.raises(ConfigValidationError, match="Invalid reasoning effort levels"):
            _make_llm_config(effort_to_budget_maps=invalid_maps)

    def test_validator_missing_and_invalid_effort_levels_raises(self):
        bad_maps = {
            "anthropic": {"none": 0, "low": 1024, "medium": 5000, "high": 16384, "ultra": 999999},
            # missing "minimal" and "max", invalid "ultra"
        }
        with pytest.raises(ConfigValidationError, match=r"Missing.*and invalid"):
            _make_llm_config(effort_to_budget_maps=bad_maps)

    def test_validator_empty_maps_is_valid(self):
        """An empty dict of maps is valid — no targets means nothing to validate."""
        config = _make_llm_config(effort_to_budget_maps={})
        assert config.effort_to_budget_maps == {}

    @pytest.mark.parametrize("invalid_attempts", [0, 11, -1])
    def test_schema_reask_max_attempts_out_of_range_raises(self, invalid_attempts: int):
        """schema_reask_max_attempts outside ge=1/le=10 is rejected when the config is built, not deferred to runtime."""
        with pytest.raises(ValidationError, match="schema_reask_max_attempts"):
            _make_llm_config(schema_reask_max_attempts=invalid_attempts)

    # --- effort_to_level_map tests ---

    @pytest.mark.parametrize(
        ("provider", "effort", "expected_level"),
        [
            pytest.param("openai", ReasoningEffort.HIGH, "high", id="openai_high"),
            # OpenAI NONE returns 'none', a valid API value, rather than None.
            pytest.param("openai", ReasoningEffort.NONE, "none", id="openai_none_returns_string"),
            pytest.param("openai", ReasoningEffort.MAX, "xhigh", id="openai_max_returns_xhigh"),
            pytest.param("anthropic", ReasoningEffort.NONE, None, id="anthropic_disabled"),
            pytest.param("anthropic", ReasoningEffort.HIGH, "high", id="anthropic_high"),
            pytest.param("google", ReasoningEffort.NONE, None, id="google_disabled"),
            pytest.param("mistral", ReasoningEffort.HIGH, "high", id="mistral_high"),
            pytest.param("mistral", ReasoningEffort.NONE, None, id="mistral_disabled"),
        ],
    )
    def test_get_reasoning_level(self, provider: str, effort: ReasoningEffort, expected_level: str | None):
        """Each provider maps an effort through its effort_to_level_map, and a 'disabled' level reads as None."""
        config = _make_llm_config()
        match provider:
            case "openai" | "google" | "mistral":
                level = getattr(config, provider).get_reasoning_level(effort=effort, inference_model=_spec_declaring_no_levels())
            case _:
                level = getattr(config, provider).get_reasoning_level(effort)
        assert level == expected_level

    def test_level_validator_missing_effort_raises(self):
        """Level map missing some effort keys should raise ConfigValidationError."""
        incomplete_level_map = {"none": "none", "low": "low", "medium": "medium"}
        with pytest.raises(ConfigValidationError, match="Missing reasoning effort levels"):
            LLMConfig(
                instructor={  # type: ignore[arg-type]
                    "is_dump_kwargs_enabled": False,
                    "is_dump_response_enabled": False,
                    "is_dump_error_enabled": False,
                },
                openai={"effort_to_level_map": incomplete_level_map},  # type: ignore[arg-type]
                anthropic={  # type: ignore[arg-type]
                    "structured_output_timeout_seconds": 1200,
                    "effort_to_level_map": _DEFAULT_ANTHROPIC_LEVEL_MAP,
                },
                google={"effort_to_level_map": _DEFAULT_GOOGLE_LEVEL_MAP},  # type: ignore[arg-type]
                mistral={"effort_to_level_map": _DEFAULT_MISTRAL_LEVEL_MAP},  # type: ignore[arg-type]
                schema_reask_max_attempts=3,
                is_structure_prompt_enabled=True,
                default_max_images=100,
                is_dump_text_prompts_enabled=False,
                is_dump_response_text_enabled=False,
                generic_templates={},
                effort_to_budget_maps={},
            )

    def test_level_validator_invalid_effort_raises(self):
        """Level map with unknown effort keys should raise ConfigValidationError."""
        invalid_level_map = {
            "none": "none",
            "minimal": "minimal",
            "low": "low",
            "medium": "medium",
            "high": "high",
            "xhigh": "xhigh",
            "max": "xhigh",
            "ultra": "super",
        }
        with pytest.raises(ConfigValidationError, match="Invalid reasoning effort levels"):
            LLMConfig(
                instructor={  # type: ignore[arg-type]
                    "is_dump_kwargs_enabled": False,
                    "is_dump_response_enabled": False,
                    "is_dump_error_enabled": False,
                },
                openai={"effort_to_level_map": invalid_level_map},  # type: ignore[arg-type]
                anthropic={  # type: ignore[arg-type]
                    "structured_output_timeout_seconds": 1200,
                    "effort_to_level_map": _DEFAULT_ANTHROPIC_LEVEL_MAP,
                },
                google={"effort_to_level_map": _DEFAULT_GOOGLE_LEVEL_MAP},  # type: ignore[arg-type]
                mistral={"effort_to_level_map": _DEFAULT_MISTRAL_LEVEL_MAP},  # type: ignore[arg-type]
                schema_reask_max_attempts=3,
                is_structure_prompt_enabled=True,
                default_max_images=100,
                is_dump_text_prompts_enabled=False,
                is_dump_response_text_enabled=False,
                generic_templates={},
                effort_to_budget_maps={},
            )

    # --- level value validation tests ---

    @pytest.mark.parametrize(
        ("provider", "default_map", "effort_key", "bad_value"),
        [
            pytest.param("openai", _DEFAULT_OPENAI_LEVEL_MAP, "max", "turbo", id="openai"),
            pytest.param("anthropic", _DEFAULT_ANTHROPIC_LEVEL_MAP, "high", "extreme", id="anthropic"),
            pytest.param("google", _DEFAULT_GOOGLE_LEVEL_MAP, "max", "ultra", id="google"),
        ],
    )
    def test_invalid_level_value_rejected(self, provider: str, default_map: dict[str, str], effort_key: str, bad_value: str):
        """A level value outside the provider's own level enum is refused when the config is built."""
        bad_maps = {provider: {**default_map, effort_key: bad_value}}
        with pytest.raises(ConfigValidationError, match=f"Invalid level value '{bad_value}'"):
            _make_llm_config(
                openai_level_map=bad_maps.get("openai"),
                anthropic_level_map=bad_maps.get("anthropic"),
                google_level_map=bad_maps.get("google"),
            )

    def test_invalid_mistral_level_value_rejected(self):
        """Mistral's map is typed on its level enum, so the schema itself refuses the value, naming the levels there are."""
        with pytest.raises(ValidationError, match=r"effort_to_level_map\.high.*\n.*'low', 'medium', 'high' or 'max'"):
            _make_llm_config(mistral_level_map={**_DEFAULT_MISTRAL_LEVEL_MAP, "high": "thinking"})

    def test_disabled_level_value_always_accepted(self):
        """The 'disabled' value should be accepted by all providers without raising."""
        all_disabled_map: dict[str, str] = {
            "none": "disabled",
            "minimal": "disabled",
            "low": "disabled",
            "medium": "disabled",
            "high": "disabled",
            "xhigh": "disabled",
            "max": "disabled",
        }
        config = _make_llm_config(
            anthropic_level_map=all_disabled_map,
            google_level_map=all_disabled_map,
            mistral_level_map=all_disabled_map,
        )
        assert config.anthropic.get_reasoning_level(ReasoningEffort.HIGH) is None
        assert config.google.get_reasoning_level(effort=ReasoningEffort.HIGH, inference_model=_spec_declaring_no_levels()) is None
        assert config.mistral.get_reasoning_level(effort=ReasoningEffort.HIGH, inference_model=_spec_declaring_no_levels()) is None
