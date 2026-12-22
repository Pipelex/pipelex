import re

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import LLMCapabilityError
from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.providers.mistral.mistral_config import MistralConfig
from pipelex.providers.mistral.mistral_llm_worker import MistralLLMWorker
from tests.helpers.reasoning_levels import patch_llm_config, shipped_llm_config


def _make_worker(mocker: MockerFixture, thinking_mode: ThinkingMode) -> MistralLLMWorker:
    """Create a minimal MistralLLMWorker with a mocked inference_model."""
    worker = object.__new__(MistralLLMWorker)
    worker.extras_factory = None
    mock_model = mocker.MagicMock()
    mock_model.thinking_mode = thinking_mode
    mock_model.listed_constraints = []
    mock_model.reasoning_levels = None
    mock_model.desc = "test-model"
    worker.inference_model = mock_model
    return worker


def _mock_config(mocker: MockerFixture) -> None:
    """Patch in the shipped Mistral config, its effort map and default levels."""
    patch_llm_config(
        mocker,
        module="pipelex.providers.mistral.mistral_llm_worker",
        provider="mistral",
        provider_config=MistralConfig.model_validate(shipped_llm_config()["mistral"]),
    )


class TestMistralReasoning:
    """Tests for _resolve_reasoning_effort on MistralLLMWorker."""

    @pytest.mark.parametrize(
        ("thinking_mode", "job_params", "expected_message"),
        [
            pytest.param(
                ThinkingMode.NONE,
                LLMJobParams(temperature=0.5, reasoning_budget=4096),
                "does not support reasoning (thinking_mode=none)",
                id="budget_none",
            ),
            pytest.param(
                ThinkingMode.MANUAL,
                LLMJobParams(temperature=0.5, reasoning_budget=4096),
                "does not support reasoning_budget; Mistral uses reasoning_effort instead",
                id="budget_manual",
            ),
            pytest.param(
                ThinkingMode.ADAPTIVE,
                LLMJobParams(temperature=0.5, reasoning_budget=4096),
                "thinking_mode=adaptive which is not supported for Mistral models",
                id="budget_adaptive",
            ),
            pytest.param(
                ThinkingMode.NONE,
                LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.HIGH),
                "does not support reasoning (thinking_mode=none)",
                id="effort_none",
            ),
            pytest.param(
                ThinkingMode.ADAPTIVE,
                LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.HIGH),
                "thinking_mode=adaptive which is not supported for Mistral models",
                id="effort_adaptive",
            ),
        ],
    )
    def test_a_reasoning_setting_the_thinking_mode_cannot_carry_is_refused(
        self, mocker: MockerFixture, thinking_mode: ThinkingMode, job_params: LLMJobParams, expected_message: str
    ):
        """A budget is never sent to Mistral, and an effort only to a model in manual mode; the refusal says which it is."""
        worker = _make_worker(mocker, thinking_mode=thinking_mode)
        with pytest.raises(LLMCapabilityError, match=re.escape(expected_message)):
            worker._resolve_reasoning_effort(inference_model=worker.inference_model, job_params=job_params)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

    @pytest.mark.parametrize("reasoning_levels", [None, ("low", "high")], ids=["no_declared_levels", "declared_levels"])
    def test_none_effort_omits_the_parameter(self, mocker: MockerFixture, reasoning_levels: tuple[str, ...] | None):
        """NONE maps to disabled, so the parameter is left out and never clamped to a level the model declares."""
        from mistralai.client.types import UNSET  # ruff: ignore[import-outside-top-level]

        worker = _make_worker(mocker, thinking_mode=ThinkingMode.MANUAL)
        worker.inference_model.reasoning_levels = reasoning_levels  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
        _mock_config(mocker)
        job_params = LLMJobParams(temperature=0.5, reasoning_effort=ReasoningEffort.NONE)
        result = worker._resolve_reasoning_effort(inference_model=worker.inference_model, job_params=job_params)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        assert result is UNSET

    def test_no_reasoning_params_returns_unset(self, mocker: MockerFixture):
        """When neither reasoning_effort nor reasoning_budget is set, returns UNSET."""
        from mistralai.client.types import UNSET  # ruff: ignore[import-outside-top-level]

        worker = _make_worker(mocker, thinking_mode=ThinkingMode.MANUAL)
        job_params = LLMJobParams(temperature=0.5)
        result = worker._resolve_reasoning_effort(inference_model=worker.inference_model, job_params=job_params)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        assert result is UNSET
