from __future__ import annotations

from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.providers.mistral.mistral_factory import MistralFactory

_GATEWAY_ENDPOINT = "https://gateway.example.com/mistral"


class TestMistralClientEndpoint:
    def test_a_backend_endpoint_becomes_the_server_url(self) -> None:
        backend = InferenceBackend(name="mistral_gateway", endpoint=_GATEWAY_ENDPOINT, api_key="key")

        client = MistralFactory.make_mistral_client(backend=backend)

        assert client.sdk_configuration.get_server_details()[0] == _GATEWAY_ENDPOINT

    def test_without_an_endpoint_the_sdk_default_server_is_kept(self) -> None:
        backend = InferenceBackend(name="mistral", endpoint=None, api_key="key")

        client = MistralFactory.make_mistral_client(backend=backend)

        assert client.sdk_configuration.get_server_details()[0] == "https://api.mistral.ai"
