"""The inference provider a Hugging Face model's variant names is one the installed client can call."""

import pytest
from huggingface_hub.inference._providers import PROVIDERS
from pytest_mock import MockerFixture

from pipelex.providers.huggingface.huggingface_exceptions import HuggingFaceProviderUnknownError
from pipelex.providers.huggingface.huggingface_factory import HuggingFaceFactory


class TestHuggingFaceFactory:
    @pytest.mark.parametrize("provider_str", ["auto", "fal-ai", "replicate", "hf-inference"])
    def test_a_provider_the_client_can_call_is_kept(self, provider_str: str) -> None:
        assert HuggingFaceFactory.make_huggingface_inference_provider(provider_str=provider_str) == provider_str

    def test_every_provider_of_the_installed_client_is_accepted(self) -> None:
        for provider in PROVIDERS:
            assert HuggingFaceFactory.make_huggingface_inference_provider(provider_str=provider) == provider

    def test_a_provider_no_client_knows_is_refused(self) -> None:
        with pytest.raises(HuggingFaceProviderUnknownError):
            HuggingFaceFactory.make_huggingface_inference_provider(provider_str="no-such-provider")

    def test_a_provider_the_installed_client_dropped_is_refused(self, mocker: MockerFixture) -> None:
        mocker.patch.dict("pipelex.providers.huggingface.huggingface_factory.PROVIDERS", {"replicate": {}}, clear=True)

        assert HuggingFaceFactory.make_huggingface_inference_provider(provider_str="replicate") == "replicate"
        with pytest.raises(HuggingFaceProviderUnknownError):
            HuggingFaceFactory.make_huggingface_inference_provider(provider_str="fal-ai")
