from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.llm.llm_job_components import LLMJobParams
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily, ReasoningLevelVocabulary
from pipelex.plugins.model_handle import ModelHandle
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.providers.openai.openai_config import OPENAI_REASONING_LEVELS
from pipelex.reporting.reporting_protocol import ReportingProtocol

# The OpenAI workers send a manual model an effort, which its `reasoning_levels` may hold to part of OpenAI's
_OPENAI_REASONING_VOCABULARY = ReasoningLevelVocabulary(levels=OPENAI_REASONING_LEVELS, thinking_mode=ThinkingMode.MANUAL)


def _make_portkey_completions_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.portkey.portkey_completions_factory import PortkeyCompletionsFactory  # ruff: ignore[import-outside-top-level]

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: PortkeyCompletionsFactory.make_portkey_openai_client_for_completions(model_handle=model_handle, backend=backend),
    )
    return OpenAICompletionsLLMWorker(
        openai_completions_factory=PortkeyCompletionsFactory(is_http_url_enabled=False),
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


def _make_portkey_responses_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.portkey.portkey_responses_factory import PortkeyResponsesFactory  # ruff: ignore[import-outside-top-level]

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: PortkeyResponsesFactory.make_portkey_openai_client_for_responses(model_handle=model_handle, backend=backend),
    )
    return OpenAIResponsesLLMWorker(
        openai_responses_factory=PortkeyResponsesFactory(is_http_url_enabled=False),
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


def _check_portkey_completions_request(*, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
    from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker  # ruff: ignore[import-outside-top-level]

    OpenAICompletionsLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)


def _check_portkey_responses_request(*, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
    from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker  # ruff: ignore[import-outside-top-level]

    OpenAIResponsesLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)


class PortkeyPlugin:
    """Built-in driver for Portkey (OpenAI-compatible substrate)."""

    name = "portkey"
    targets_api = PLUGIN_API_VERSION

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="portkey_completions",
            make_worker=_make_portkey_completions_worker,
            check_llm_request=_check_portkey_completions_request,
            reasoning_levels=_OPENAI_REASONING_VOCABULARY,
        )
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="portkey_responses",
            make_worker=_make_portkey_responses_worker,
            check_llm_request=_check_portkey_responses_request,
            reasoning_levels=_OPENAI_REASONING_VOCABULARY,
        )
