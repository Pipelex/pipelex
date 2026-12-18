# How `pipelex show models` lists a `mistral` backend's models.
#
# The lister the Mistral plugin registers receives the backend being listed, and asks that backend's own endpoint with
# its own key: a gateway backend, whatever its name, lists what the gateway serves rather than what `api.mistral.ai`
# serves to the backend named `mistral`. The call goes through a real Mistral SDK client whose HTTP client answers
# through an `httpx2.MockTransport`.

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import httpx2
import pytest

from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.providers.mistral.mistral_plugin import MistralPlugin

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.system.configuration.configs import PipelexConfig

_GATEWAY_ENDPOINT = "https://gateway.example.com/mistral"
_GATEWAY_AUTH_HEADER = "x-gateway-api-key"
_GATEWAY_KEY = "gateway-token"
_GATEWAY_MODEL_ID = "mistral-served-by-the-gateway"


@pytest.mark.asyncio(loop_scope="class")
class TestMistralModelListing:
    async def test_the_registered_lister_lists_the_backend_it_is_given(self, mocker: MockerFixture) -> None:
        requests: list[httpx2.Request] = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            card: dict[str, Any] = {"id": _GATEWAY_MODEL_ID, "type": "base", "capabilities": {}, "max_context_length": 32000}
            return httpx2.Response(200, json={"object": "list", "data": [card]})

        mock_transport = httpx2.MockTransport(handle)

        def make_sync_client(**kwargs: Any) -> httpx2.Client:
            return httpx2.Client(transport=mock_transport, **kwargs)

        def make_async_client(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=mock_transport, **kwargs)

        mocker.patch("mistralai.client.sdk.httpx", new=SimpleNamespace(Client=make_sync_client, AsyncClient=make_async_client))
        console = mocker.Mock()
        mocker.patch("pipelex.providers.mistral.mistral_list.get_console", return_value=console)
        registrar = PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace()))
        MistralPlugin().register(registrar)
        lister = registrar.model_listers["mistral"]
        backend = InferenceBackend(
            name="mistral_gateway",
            endpoint=_GATEWAY_ENDPOINT,
            api_key=_GATEWAY_KEY,
            extra_config={"auth_header": _GATEWAY_AUTH_HEADER},
        )

        await lister(sdk="mistral", backend_name=backend.name, backend=backend, flat=True, any_listed=True)

        (request,) = requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/models"
        assert request.headers[_GATEWAY_AUTH_HEADER] == _GATEWAY_KEY
        console.print.assert_called_once_with(f"{_GATEWAY_MODEL_ID},32000,mistral,mistral_gateway")
