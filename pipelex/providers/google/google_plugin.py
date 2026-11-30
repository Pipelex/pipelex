from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.llm.llm_job_components import LLMJobParams
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily, ReasoningLevelVocabulary, require_sdk
from pipelex.plugins.model_handle import ModelHandle
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.providers.google.google_config import GOOGLE_THINKING_LEVELS
from pipelex.reporting.reporting_protocol import ReportingProtocol

# The Google worker sends an adaptive model a thinking level, which its `reasoning_levels` may hold to part of Gemini's
_GOOGLE_THINKING_VOCABULARY = ReasoningLevelVocabulary(levels=GOOGLE_THINKING_LEVELS, thinking_mode=ThinkingMode.ADAPTIVE)

_GOOGLE_MISSING_MSG = "The google-genai SDK is required in order to use Google Gemini API directly."
_GOOGLE_IMG_GEN_MISSING_MSG = "The google-genai SDK is required in order to use Google Gemini Image models."
# The sdk the image client is cached under, apart from the text client its backend's text models share
_IMG_GEN_CLIENT_SDK = "google_img_gen"


def _make_google_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    require_sdk(spec="google.genai", dependency_name="google-genai", extra="google-genai", msg=_GOOGLE_MISSING_MSG)

    from pipelex.providers.google.google_factory import GoogleFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.google.google_llm_worker import GoogleLLMWorker  # ruff: ignore[import-outside-top-level]

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: GoogleFactory.make_google_client(backend=backend, is_idempotent=True),
    )
    return GoogleLLMWorker(
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


def _check_google_request(*, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
    require_sdk(spec="google.genai", dependency_name="google-genai", extra="google-genai", msg=_GOOGLE_MISSING_MSG)

    from pipelex.providers.google.google_llm_worker import GoogleLLMWorker  # ruff: ignore[import-outside-top-level]

    GoogleLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)


def _make_google_img_gen_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    require_sdk(spec="google.genai", dependency_name="google-genai", extra="google-genai", msg=_GOOGLE_IMG_GEN_MISSING_MSG)

    from pipelex.providers.google.google_factory import GoogleFactory  # ruff: ignore[import-outside-top-level]
    from pipelex.providers.google.google_img_gen_worker import GoogleImgGenWorker  # ruff: ignore[import-outside-top-level]

    # Its own client, never the text models' of the same backend: an image generation must not be resent
    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model).model_copy(update={"sdk": _IMG_GEN_CLIENT_SDK})
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: GoogleFactory.make_google_client(backend=backend, is_idempotent=False),
    )
    return GoogleImgGenWorker(
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


async def _list_google_models(
    *,
    sdk: str,
    backend_name: str,
    backend: InferenceBackend,
    flat: bool,
    any_listed: bool,
) -> None:
    from pipelex.providers.google.google_list import list_google_models  # ruff: ignore[import-outside-top-level]

    await list_google_models(sdk=sdk, backend_name=backend_name, backend=backend, flat=flat, any_listed=any_listed)


class GooglePlugin:
    """Built-in driver for Google Gemini models (LLM + image generation) via the google-genai SDK."""

    name = "google"
    targets_api = PLUGIN_API_VERSION

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.add_inference_backend(
            family=InferenceFamily.LLM,
            sdk="google",
            make_worker=_make_google_worker,
            check_llm_request=_check_google_request,
            reasoning_levels=_GOOGLE_THINKING_VOCABULARY,
        )
        registrar.add_inference_backend(family=InferenceFamily.IMG_GEN, sdk="google", make_worker=_make_google_img_gen_worker)
        registrar.add_model_lister(sdk="google", lister=_list_google_models)
