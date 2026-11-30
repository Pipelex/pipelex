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


def _make_openai_completions_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    from pipelex.providers.openai.openai_client_factory import OpenAIClientFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.openai.openai_completions_factory import OpenAICompletionsFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker  # ruff: ignore[import-outside-top-level]

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: OpenAIClientFactory.make_openai_client(model_handle=model_handle, backend=backend),
    )
    return OpenAICompletionsLLMWorker(
        openai_completions_factory=OpenAICompletionsFactory(is_http_url_enabled=True),
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


def _make_openai_responses_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    from pipelex.providers.openai.openai_client_factory import OpenAIClientFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.openai.openai_responses_factory import OpenAIResponsesFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker  # ruff: ignore[import-outside-top-level]

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: OpenAIClientFactory.make_openai_client(model_handle=model_handle, backend=backend),
    )
    return OpenAIResponsesLLMWorker(
        openai_responses_factory=OpenAIResponsesFactory(is_http_url_enabled=True),
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


def _make_openai_img_gen_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    from pipelex.providers.openai.openai_client_factory import OpenAIClientFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.openai.openai_img_gen_worker import OpenAIImgGenWorker  # ruff: ignore[import-outside-top-level]

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: OpenAIClientFactory.make_openai_client(model_handle=model_handle, backend=backend),
    )
    return OpenAIImgGenWorker(
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


async def _list_openai_models(
    *,
    sdk: str,
    backend_name: str,
    backend: InferenceBackend,
    flat: bool,
    any_listed: bool,
) -> None:
    from pipelex.providers.openai.openai_list import list_openai_models  # ruff: ignore[import-outside-top-level]

    await list_openai_models(sdk=sdk, backend_name=backend_name, backend=backend, flat=flat, any_listed=any_listed)


def _check_openai_completions_request(*, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
    from pipelex.providers.openai.openai_completions_llm_worker import OpenAICompletionsLLMWorker  # ruff: ignore[import-outside-top-level]

    OpenAICompletionsLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)


def _check_openai_responses_request(*, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
    from pipelex.providers.openai.openai_responses_llm_worker import OpenAIResponsesLLMWorker  # ruff: ignore[import-outside-top-level]

    OpenAIResponsesLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)


class OpenAIPlugin:
    """Always-on built-in driver for OpenAI and Azure OpenAI (no optional SDK)."""

    name = "openai"
    targets_api = PLUGIN_API_VERSION

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="openai",
            make_worker=_make_openai_completions_worker,
            check_llm_request=_check_openai_completions_request,
            reasoning_levels=_OPENAI_REASONING_VOCABULARY,
        )
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="azure_openai",
            make_worker=_make_openai_completions_worker,
            check_llm_request=_check_openai_completions_request,
            reasoning_levels=_OPENAI_REASONING_VOCABULARY,
        )
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="openai_responses",
            make_worker=_make_openai_responses_worker,
            check_llm_request=_check_openai_responses_request,
            reasoning_levels=_OPENAI_REASONING_VOCABULARY,
        )
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="azure_openai_responses",
            make_worker=_make_openai_responses_worker,
            check_llm_request=_check_openai_responses_request,
            reasoning_levels=_OPENAI_REASONING_VOCABULARY,
        )
        registrar.add_inference_backend(family=InferenceFamily.IMG_GEN, sdk="openai_img_gen", make_worker=_make_openai_img_gen_worker)
        registrar.add_model_lister(sdk="openai", lister=_list_openai_models)
        registrar.add_model_lister(sdk="azure_openai", lister=_list_openai_models)
        registrar.add_model_lister(sdk="openai_responses", lister=_list_openai_models)
        registrar.add_model_lister(sdk="azure_openai_responses", lister=_list_openai_models)
