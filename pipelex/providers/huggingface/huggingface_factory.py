from typing import cast

from huggingface_hub.inference._providers import PROVIDER_OR_POLICY_T, PROVIDERS  # ruff: ignore[import-private-name]

from pipelex.providers.huggingface.huggingface_exceptions import HuggingFaceProviderUnknownError


class HuggingFaceFactory:
    @classmethod
    def make_huggingface_inference_provider(cls, provider_str: str) -> PROVIDER_OR_POLICY_T:
        """The provider a model's variant names, checked against the providers the installed client can call, which change between its releases."""
        if provider_str != "auto" and provider_str not in PROVIDERS:
            msg = f"Unknown Hugging Face inference provider: {provider_str}"
            raise HuggingFaceProviderUnknownError(msg)
        return cast("PROVIDER_OR_POLICY_T", provider_str)
