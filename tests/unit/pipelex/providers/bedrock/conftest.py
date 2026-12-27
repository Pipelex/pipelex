"""Shared builders for the Bedrock worker's error tests."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pipelex.providers.bedrock.bedrock_llm_worker import BedrockLLMWorker

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def make_bedrock_llm_worker(mocker: MockerFixture) -> BedrockLLMWorker:
    """Create a minimal BedrockLLMWorker with mocked internals."""
    worker = object.__new__(BedrockLLMWorker)
    mock_model = mocker.MagicMock()
    mock_model.desc = "test-model-desc"
    mock_model.model_id = "anthropic.claude-3"
    mock_model.name = "anthropic.claude-3"
    mock_model.thinking_mode = None
    mock_model.max_tokens = 4096
    worker.inference_model = mock_model
    worker.default_max_tokens = 4096

    mock_client = mocker.MagicMock()
    mock_client.chat = mocker.AsyncMock()
    worker.bedrock_client_for_text = mock_client
    return worker


def make_llm_job(mocker: MockerFixture) -> Any:
    """Create a mock LLM job."""
    job = mocker.MagicMock()
    job.applied_job_params = None
    job.job_params.temperature = 0.5
    job.job_params.max_tokens = None
    job.job_params.reasoning_effort = None
    job.job_params.reasoning_budget = None
    job.job_report.llm_tokens_usage = None
    job.llm_prompt.system_text = "system"
    return job


def patch_simple_message(mocker: MockerFixture) -> None:
    """Patch `BedrockFactory.make_simple_message` to return a mock message."""
    mock_message = mocker.MagicMock()
    mock_message.to_dict_list = mocker.MagicMock(return_value=[{"role": "user", "content": "test"}])
    mocker.patch(
        "pipelex.providers.bedrock.bedrock_llm_worker.BedrockFactory.make_simple_message",
        return_value=mock_message,
    )
