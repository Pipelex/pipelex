"""The shipped provider configs, patched in where the workers read them."""

import pytest
from pytest_mock import MockerFixture

from pipelex.providers.google.google_config import GoogleConfig
from pipelex.providers.mistral.mistral_config import MistralConfig
from pipelex.providers.openai.openai_config import OpenAIConfig
from tests.helpers.reasoning_levels import patch_llm_config, shipped_llm_config


@pytest.fixture
def shipped_google_config(mocker: MockerFixture) -> GoogleConfig:
    google_config = GoogleConfig.model_validate(shipped_llm_config()["google"])
    patch_llm_config(mocker, module="pipelex.providers.google.google_llm_worker", provider="google", provider_config=google_config)
    return google_config


@pytest.fixture
def shipped_mistral_config(mocker: MockerFixture) -> MistralConfig:
    mistral_config = MistralConfig.model_validate(shipped_llm_config()["mistral"])
    patch_llm_config(mocker, module="pipelex.providers.mistral.mistral_llm_worker", provider="mistral", provider_config=mistral_config)
    return mistral_config


@pytest.fixture
def shipped_openai_config(mocker: MockerFixture) -> OpenAIConfig:
    openai_config = OpenAIConfig.model_validate(shipped_llm_config()["openai"])
    patch_llm_config(mocker, module="pipelex.providers.openai.openai_responses_llm_worker", provider="openai", provider_config=openai_config)
    patch_llm_config(mocker, module="pipelex.providers.openai.openai_completions_llm_worker", provider="openai", provider_config=openai_config)
    return openai_config
