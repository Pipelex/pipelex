"""The inference provider a Hugging Face model's variant names is one the installed client can call."""

import pytest
from huggingface_hub.inference._providers import PROVIDERS

from pipelex.providers.huggingface.huggingface_exceptions import HuggingFaceProviderUnknownError
from pipelex.providers.huggingface.huggingface_factory import HuggingFaceFactory


class TestHuggingFaceFactory:
    @pytest.mark.parametrize("provider_str", ["auto", "fal-ai", "replicate", "hf-inference"])
    def test_a_provider_the_client_can_call_is_kept(self, provider_str: str) -> None:
        assert HuggingFaceFactory.make_huggingface_inference_provider(provider_str=provider_str) == provider_str

    def test_every_provider_of_the_installed_client_is_accepted(self) -> None:
        for provider in PROVIDERS:
            assert HuggingFaceFactory.make_huggingface_inference_provider(provider_str=provider) == provider

    @pytest.mark.parametrize("provider_str", ["no-such-provider", "nebius"])
    def test_a_provider_the_client_cannot_call_is_refused(self, provider_str: str) -> None:
        """`nebius` was a provider of earlier clients, which the installed one no longer calls."""
        with pytest.raises(HuggingFaceProviderUnknownError):
            HuggingFaceFactory.make_huggingface_inference_provider(provider_str=provider_str)
