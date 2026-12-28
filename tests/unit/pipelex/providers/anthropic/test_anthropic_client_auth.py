"""How the Anthropic SDK client authenticates, per backend.

The anthropic SDK carries its key in `x-api-key`. That is right for Anthropic itself and for the
Anthropic-compatible vendors, and wrong for a backend that fronts the protocol behind a gateway
which authenticates on a header of its own and never looks at `x-api-key`, so a key left in the
SDK's own slot reaches it as an anonymous request. A backend says which header carries its key with the
`auth_header` extra-config field; these tests pin both paths and the refusal.

The driver is shared with the plain BYOK Anthropic backend, and the gate is the backend's own
declaration, so a BYOK backend takes the unchanged path.

**The `base_url` here is the origin with no `/v1`, and that is the whole endpoint rule in one
assertion.** `AsyncAnthropic` defaults to `https://api.anthropic.com` and appends `/v1/messages`
itself, unlike the OpenAI client, which expects the version segment in `base_url`. A
`/v1`-suffixed endpoint here produces `POST /v1/v1/messages`, which a gateway forwards and a
provider answers with a 200-shaped failure — the class of bug that cost spike 5 a day.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.plugins.model_handle import ModelHandle
from pipelex.providers.anthropic.anthropic_exceptions import AnthropicFactoryError
from pipelex.providers.anthropic.anthropic_factory import AnthropicFactory

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_GATEWAY_AUTH_HEADER = "x-gateway-api-key"
_GATEWAY_ORIGIN = "https://gateway.example.com"


def _model_handle() -> ModelHandle:
    return ModelHandle(sdk="anthropic", backend="test_backend")


def _patch_config(mocker: MockerFixture) -> None:
    config = mocker.MagicMock()
    config.inference.transport_max_retries = 2
    mocker.patch("pipelex.providers.anthropic.anthropic_factory.get_config", return_value=config)


class TestAnthropicClientAuth:
    def test_plain_backend_keeps_the_key_in_the_sdk_slot(self, mocker: MockerFixture) -> None:
        _patch_config(mocker)
        mock_client = mocker.patch("pipelex.providers.anthropic.anthropic_factory.AsyncAnthropic")
        backend = InferenceBackend(name="anthropic", endpoint=None, api_key="sk-ant-test")

        AnthropicFactory.make_anthropic_client(model_handle=_model_handle(), backend=backend)

        kwargs = mock_client.call_args.kwargs
        assert kwargs["api_key"] == "sk-ant-test"
        assert "default_headers" not in kwargs

    def test_auth_header_backend_moves_the_key_into_that_header(self, mocker: MockerFixture) -> None:
        _patch_config(mocker)
        mock_client = mocker.patch("pipelex.providers.anthropic.anthropic_factory.AsyncAnthropic")
        backend = InferenceBackend(
            name="my_gateway",
            endpoint=_GATEWAY_ORIGIN,
            api_key="gateway-token",
            extra_config={"auth_header": _GATEWAY_AUTH_HEADER},
        )

        AnthropicFactory.make_anthropic_client(model_handle=_model_handle(), backend=backend)

        kwargs = mock_client.call_args.kwargs
        assert kwargs["default_headers"] == {_GATEWAY_AUTH_HEADER: "gateway-token"}
        # The SDK refuses an empty api_key, so the slot holds a placeholder rather than the token.
        assert kwargs["api_key"] != "gateway-token"
        assert kwargs["api_key"]
        # The origin, not the origin plus `/v1`: this SDK appends its own `/v1/messages`.
        assert kwargs["base_url"] == _GATEWAY_ORIGIN

    def test_auth_header_without_a_key_is_refused(self, mocker: MockerFixture) -> None:
        _patch_config(mocker)
        mocker.patch("pipelex.providers.anthropic.anthropic_factory.AsyncAnthropic")
        backend = InferenceBackend(
            name="my_gateway",
            endpoint=_GATEWAY_ORIGIN,
            api_key=None,
            extra_config={"auth_header": _GATEWAY_AUTH_HEADER},
        )

        with pytest.raises(AnthropicFactoryError, match="auth_header"):
            AnthropicFactory.make_anthropic_client(model_handle=_model_handle(), backend=backend)

    def test_an_endpoint_without_a_key_is_refused_naming_the_setting(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        """The SDK would send the environment's key for Anthropic to that endpoint; the message names no key's value."""
        _patch_config(mocker)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "key-for-anthropic")
        backend = InferenceBackend(name="my_server", endpoint=_GATEWAY_ORIGIN, api_key=None)

        with pytest.raises(AnthropicFactoryError, match="'my_server' declares an endpoint but carries no api_key") as raised:
            AnthropicFactory.make_anthropic_client(model_handle=_model_handle(), backend=backend)

        assert "key-for-anthropic" not in raised.value.message

    def test_a_backend_without_endpoint_nor_key_uses_the_environment_s(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_config(mocker)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "key-for-anthropic")
        backend = InferenceBackend(name="anthropic", endpoint=None, api_key=None)

        client = AnthropicFactory.make_anthropic_client(model_handle=_model_handle(), backend=backend)

        assert client.api_key == "key-for-anthropic"
