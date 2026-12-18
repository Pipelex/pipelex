"""Model specs and probes shared by the tests of the reasoning levels the Google, Mistral and OpenAI workers send."""

import tomllib
from enum import StrEnum
from pathlib import Path
from typing import Any

from google.genai import types as genai_types
from pytest_mock import MockerFixture

from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint, ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.providers.google.google_config import GoogleConfig
from pipelex.providers.google.google_llm_worker import GoogleLLMWorker
from pipelex.providers.mistral.mistral_config import MistralConfig
from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker
from pipelex.providers.openai.openai_config import OpenAIConfig
from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker

SHIPPED_CONFIG_PATH = Path(__file__).parents[2] / "pipelex" / "pipelex.toml"

GEMINI_4_CARBON_LEVELS = ["low", "medium", "high"]
GEMINI_4_HYDROGEN_LEVELS = ["low", "medium", "high", "xhigh"]
GEMINI_3_8_FLASH_LEVELS = ["low", "medium", "high"]
MISTRAL_5_LEVELS = ["low", "high", "max"]
MISTRAL_LARGE_4_LEVELS = ["low", "medium", "high"]
GPT_6_2_LEVELS = ["low", "medium", "high", "xhigh", "max"]


def shipped_llm_config() -> dict[str, Any]:
    with SHIPPED_CONFIG_PATH.open("rb") as config_file:
        llm_config: dict[str, Any] = tomllib.load(config_file)["inference"]["llm"]
    return llm_config


def make_llm_spec(
    *,
    sdk: str,
    thinking_mode: ThinkingMode,
    reasoning_levels: list[str] | None,
    listed_constraints: list[ListedConstraint] | None = None,
) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {}
    if reasoning_levels is not None:
        valued_constraints[ValuedConstraint.REASONING_LEVELS] = reasoning_levels
    return InferenceModelSpec(
        backend_name="test",
        name="test-model",
        sdk=sdk,
        model_type=ModelType.LLM,
        model_id="test-model-id",
        outputs=["text"],
        costs={CostCategory.INPUT: 1.0, CostCategory.OUTPUT: 1.0},
        thinking_mode=thinking_mode,
        max_tokens=None,
        max_prompt_images=None,
        listed_constraints=listed_constraints or [],
        valued_constraints=valued_constraints,
    )


def patch_llm_config(mocker: MockerFixture, *, module: str, provider: str, provider_config: GoogleConfig | MistralConfig | OpenAIConfig) -> None:
    llm_config = mocker.MagicMock()
    setattr(llm_config, provider, provider_config)
    mocker.patch(f"{module}.get_config", return_value=mocker.MagicMock(inference=mocker.MagicMock(llm=llm_config)))


def google_thinking_level(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> genai_types.ThinkingLevel | None:
    thinking_config = GoogleLLMWorker._build_thinking_config(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
        max_tokens=None,
    )
    assert thinking_config is not None
    return thinking_config.thinking_level


def responses_effort(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> str | None:
    reasoning = OpenAIResponsesLLMWorker._resolve_reasoning(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
    )
    assert reasoning is not None
    return reasoning.get("effort")


def completions_effort(*, inference_model: InferenceModelSpec, effort: ReasoningEffort) -> str | None:
    return OpenAICompletionsLLMWorker._resolve_reasoning_effort(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        inference_model=inference_model,
        job_params=LLMJobParams(temperature=0.5, reasoning_effort=effort),
    )


THINKING_LEVEL = genai_types.ThinkingLevel


class ProviderLevel(StrEnum):
    """A provider's levels, a part of the reasoning scale, for the tests of a declaration against them."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
