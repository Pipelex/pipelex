from __future__ import annotations

from typing import TYPE_CHECKING

from pipelex.providers.mistral.mistral_factory import MistralFactory

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_GATEWAY_ENDPOINT = "https://gateway.example.com/mistral"


class TestMistralClientEndpoint:
    def test_a_backend_endpoint_becomes_the_server_url(self, mocker: MockerFixture) -> None:
        backend = mocker.MagicMock()
        backend.api_key = "key"
        backend.endpoint = _GATEWAY_ENDPOINT

        client = MistralFactory.make_mistral_client(backend=backend)

        assert client.sdk_configuration.get_server_details()[0] == _GATEWAY_ENDPOINT

    def test_without_an_endpoint_the_sdk_default_server_is_kept(self, mocker: MockerFixture) -> None:
        backend = mocker.MagicMock()
        backend.api_key = "key"
        backend.endpoint = None

        client = MistralFactory.make_mistral_client(backend=backend)

        assert client.sdk_configuration.get_server_details()[0] == "https://api.mistral.ai"
