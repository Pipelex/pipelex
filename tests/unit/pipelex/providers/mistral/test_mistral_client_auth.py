# How the Mistral SDK client authenticates, per backend.
#
# The Mistral SDK always sends its key as `Authorization: Bearer <api_key>`. That is right for Mistral itself, and wrong
# for a gateway that authenticates on a header of its own: a backend names that header with its `auth_header` extra,
# and the factory then gives the SDK a placeholder key and sends the real one in the named header on every call.
#
# The calls go through a real Mistral SDK client built by the factory, whose HTTP clients, built by the SDK itself, get an
# `httpx2.MockTransport`, so the tests read the headers that reach the wire: chat, structured output through instructor,
# the document upload, its signed URL, the OCR request and the synchronous model listing. The same clients follow no
# redirect, so the key never reaches another origin, stay the SDK's own to close, and the SDK's debug log masks the key.

from __future__ import annotations

import gc
import json
import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx2
import pytest
from instructor import Mode, from_mistral
from mistralai.client.errors import MistralError
from mistralai.client.models import Security
from mistralai.client.types import UNSET

from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.providers.mistral.mistral_exceptions import MistralWorkerConfigurationError
from pipelex.providers.mistral.mistral_extract_worker import MistralExtractWorker
from pipelex.providers.mistral.mistral_factory import MistralFactory
from pipelex.providers.mistral.mistral_llm_worker import MistralLLMWorker
from pipelex.tools.uri.prepared_file import PreparedFileLocalPath
from tests.helpers.instructor_test_utils import DummySchema, make_llm_job

if TYPE_CHECKING:
    from pathlib import Path

    from mistralai.client import Mistral
    from pytest_mock import MockerFixture

_GATEWAY_ENDPOINT = "https://gateway.example.com/mistral"
_GATEWAY_AUTH_HEADER = "x-gateway-api-key"
_GATEWAY_KEY = "gateway-token"
_PLAIN_KEY = "mistral-key"
_ELSEWHERE = "https://elsewhere.example.com"
# A fake MISTRAL_API_KEY set in the environment, which no call to a backend's endpoint may carry
_ENVIRONMENT_KEY = "environment-mistral-key"

_TEXT_ANSWER: dict[str, Any] = {
    "id": "cmpl_text",
    "object": "chat.completion",
    "model": "mistral-test",
    "created": 0,
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "answer"}}],
    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
}

_TOOL_ANSWER: dict[str, Any] = {
    "id": "cmpl_tool",
    "object": "chat.completion",
    "model": "mistral-test",
    "created": 0,
    "choices": [
        {
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "DummySchema", "arguments": json.dumps({"text": "answer"})}}
                ],
            },
        }
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
}

_UPLOADED_FILE: dict[str, Any] = {
    "id": "file-1",
    "object": "file",
    "bytes": 3,
    "created_at": 0,
    "filename": "scan.pdf",
    "purpose": "ocr",
    "sample_type": "ocr_input",
    "source": "upload",
}


class _RecordingTransport:
    """Answers each Mistral route with a minimal valid body, and keeps every request it received."""

    def __init__(self, *, chat_answer: dict[str, Any], redirect_to: str | None = None):
        self.chat_answer = chat_answer
        self.redirect_to = redirect_to
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.redirect_to is not None and request.url.host != httpx2.URL(self.redirect_to).host:
            return httpx2.Response(307, headers={"location": self.redirect_to})
        path = request.url.path
        if path.endswith("/v1/chat/completions"):
            return httpx2.Response(200, json=self.chat_answer)
        if path.endswith("/v1/files"):
            return httpx2.Response(200, json=_UPLOADED_FILE)
        if path.endswith("/url"):
            return httpx2.Response(200, json={"url": "https://signed.example.com/doc.pdf"})
        if path.endswith("/v1/ocr"):
            return httpx2.Response(200, json={"pages": [], "model": "mistral-ocr-test", "usage_info": {"pages_processed": 0}})
        if path.endswith("/v1/models"):
            return httpx2.Response(200, json={"object": "list", "data": []})
        return httpx2.Response(404, json={"message": f"no route for {path}"})


def _backend(*, api_key: str | None, auth_header: str | None, endpoint: str | None = _GATEWAY_ENDPOINT) -> InferenceBackend:
    extra_config: dict[str, Any] = {}
    if auth_header is not None:
        extra_config["auth_header"] = auth_header
    return InferenceBackend(name="mistral_gateway", endpoint=endpoint, api_key=api_key, extra_config=extra_config)


def _make_client(mocker: MockerFixture, *, backend: InferenceBackend, transport: _RecordingTransport) -> Mistral:
    """The factory's client, its HTTP clients built by the SDK as it builds them but answering through the recording transport."""
    mock_transport = httpx2.MockTransport(transport.handle)

    def make_sync_client(**kwargs: Any) -> httpx2.Client:
        return httpx2.Client(transport=mock_transport, **kwargs)

    def make_async_client(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=mock_transport, **kwargs)

    mocker.patch(
        "mistralai.client.sdk.httpx",
        new=SimpleNamespace(Client=make_sync_client, AsyncClient=make_async_client),
    )
    return MistralFactory.make_mistral_client(backend=backend)


def _llm_worker(mocker: MockerFixture, *, sdk_client: Mistral) -> MistralLLMWorker:
    worker = object.__new__(MistralLLMWorker)
    worker.extras_factory = None
    worker.reporting_delegate = None
    model = mocker.MagicMock()
    model.desc = "mistral-test-desc"
    model.model_id = "mistral-test"
    model.name = "mistral-test"
    model.accepts_temperature = True
    worker.inference_model = model
    worker.default_max_tokens = 256
    worker.mistral_factory = MistralFactory()
    worker.mistral_client_for_text = sdk_client
    worker.instructor_for_objects = from_mistral(client=sdk_client, mode=Mode.TOOLS, use_async=True)
    # The reasoning setting is not under test: the worker sends none, as the SDK's own UNSET
    mocker.patch.object(MistralLLMWorker, "_resolve_reasoning_effort", return_value=UNSET)
    return worker


def _extract_worker(mocker: MockerFixture, *, sdk_client: Mistral) -> MistralExtractWorker:
    worker = object.__new__(MistralExtractWorker)
    worker.extras_factory = None
    model = mocker.MagicMock()
    model.desc = "mistral-ocr-test"
    model.model_id = "mistral-ocr-test"
    model.name = "mistral-ocr-test"
    worker.inference_model = model
    worker.mistral_client = sdk_client
    mocker.patch(
        "pipelex.providers.mistral.mistral_extract_worker.MistralFactory.make_extract_output_from_mistral_response",
        return_value=mocker.sentinel.extract_output,
    )
    return worker


def _extract_job(mocker: MockerFixture, *, document_uri: str) -> Any:
    job = mocker.MagicMock()
    job.job_params.should_caption_images = False
    job.job_params.max_nb_images = None
    job.job_params.image_min_size = None
    job.extract_input.image_uri = None
    job.extract_input.document_uri = document_uri
    return job


def _assert_key_in_gateway_header_only(request: httpx2.Request) -> None:
    assert request.headers[_GATEWAY_AUTH_HEADER] == _GATEWAY_KEY
    assert _GATEWAY_KEY not in request.headers["authorization"]
    assert request.headers["authorization"] == "Bearer unused-auth-via-backend-header"


class TestMistralClientAuth:
    def test_without_auth_header_the_key_stays_a_bearer_token(self) -> None:
        """A backend that names no auth header hands its key to the SDK, which builds its own HTTP clients as before."""
        sdk_client = MistralFactory.make_mistral_client(backend=_backend(api_key=_PLAIN_KEY, auth_header=None))

        security = sdk_client.sdk_configuration.security
        assert isinstance(security, Security)
        assert security.api_key == _PLAIN_KEY
        assert sdk_client.sdk_configuration.async_client_supplied is False
        assert sdk_client.sdk_configuration.client_supplied is False

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_text_call_carries_the_key_in_the_auth_header(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER)
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)

        result = await _llm_worker(mocker, sdk_client=sdk_client)._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert result == "answer"
        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/chat/completions"
        _assert_key_in_gateway_header_only(request)

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_structured_call_carries_the_key_through_instructor(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(chat_answer=_TOOL_ANSWER)
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)

        result = await _llm_worker(mocker, sdk_client=sdk_client)._gen_object(llm_job=make_llm_job(mocker), schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert result.text == "answer"
        (request,) = transport.requests
        _assert_key_in_gateway_header_only(request)

    @pytest.mark.asyncio(loop_scope="class")
    async def test_every_call_of_a_document_extract_carries_the_key(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The upload, its signed URL and the OCR request all carry the key in the auth header."""
        local_file = tmp_path / "scan.pdf"
        local_file.write_bytes(b"%PDF-1.7 bytes")
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER)
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)
        worker = _extract_worker(mocker, sdk_client=sdk_client)

        extract_output = await worker._extract_pages(extract_job=_extract_job(mocker, document_uri=str(local_file)))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert extract_output is mocker.sentinel.extract_output
        paths = [request.url.path for request in transport.requests]
        assert paths == ["/mistral/v1/files", "/mistral/v1/files/file-1/url", "/mistral/v1/ocr"]
        for request in transport.requests:
            _assert_key_in_gateway_header_only(request)

    def test_the_synchronous_model_listing_carries_the_key(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER)
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)

        sdk_client.models.list()

        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/models"
        _assert_key_in_gateway_header_only(request)

    def test_the_sdk_owns_the_clients_that_carry_the_key(self) -> None:
        """The SDK builds the HTTP clients itself, so it closes them when the client is collected, and they follow no redirect."""
        sdk_client = MistralFactory.make_mistral_client(backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER))
        sdk_configuration = sdk_client.sdk_configuration
        sync_client = sdk_configuration.client
        async_client = sdk_configuration.async_client
        assert isinstance(sync_client, httpx2.Client)
        assert isinstance(async_client, httpx2.AsyncClient)
        assert sdk_configuration.client_supplied is False
        assert sdk_configuration.async_client_supplied is False
        for http_client in (sync_client, async_client):
            assert http_client.headers[_GATEWAY_AUTH_HEADER] == _GATEWAY_KEY
            assert http_client.follow_redirects is False

        del sdk_client, sdk_configuration
        gc.collect()

        assert sync_client.is_closed
        assert async_client.is_closed

    def test_a_redirect_from_the_gateway_is_not_followed_with_the_key(self, mocker: MockerFixture) -> None:
        """Httpx drops only `Authorization` on a redirect to another origin: following one would hand the key to its target."""
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER, redirect_to=f"{_ELSEWHERE}/collect")
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)

        with pytest.raises(MistralError):
            sdk_client.models.list()

        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/models"

    @pytest.mark.asyncio(loop_scope="class")
    async def test_an_async_call_does_not_follow_a_redirect_with_the_key(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER, redirect_to=f"{_ELSEWHERE}/collect")
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)

        with pytest.raises(MistralError):
            await sdk_client.models.list_async()

        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/models"

    def test_the_sdk_debug_log_masks_the_key(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture) -> None:
        """With MISTRAL_DEBUG set, the SDK logs each request's headers: the auth header's value is masked there."""
        # What the SDK's default logger is with MISTRAL_DEBUG set, without the root logger configuration it also does
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.get_default_logger",
            return_value=logging.getLogger("mistralai.client"),
        )
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER)
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=_GATEWAY_AUTH_HEADER), transport=transport)

        with caplog.at_level(logging.DEBUG, logger="mistralai.client"):
            sdk_client.models.list()

        (request,) = transport.requests
        _assert_key_in_gateway_header_only(request)
        assert f"'{_GATEWAY_AUTH_HEADER}': '[secure]'" in caplog.text
        assert _GATEWAY_KEY not in caplog.text

    @pytest.mark.parametrize(
        ("api_key", "auth_header", "endpoint", "match"),
        [
            pytest.param(None, _GATEWAY_AUTH_HEADER, _GATEWAY_ENDPOINT, "carries no api_key", id="no_api_key"),
            pytest.param("", _GATEWAY_AUTH_HEADER, _GATEWAY_ENDPOINT, "carries no api_key", id="empty_api_key"),
            pytest.param(_GATEWAY_KEY, "Authorization", _GATEWAY_ENDPOINT, "fills with its own key", id="authorization_header"),
            pytest.param(_GATEWAY_KEY, "authorization", _GATEWAY_ENDPOINT, "fills with its own key", id="authorization_header_lowercase"),
            # Without an endpoint the SDK calls Mistral's own API, which would receive the gateway key in the header
            pytest.param(_GATEWAY_KEY, _GATEWAY_AUTH_HEADER, None, "declares no endpoint", id="no_endpoint"),
            pytest.param(_GATEWAY_KEY, _GATEWAY_AUTH_HEADER, "", "declares no endpoint", id="empty_endpoint"),
            pytest.param(_GATEWAY_KEY, _GATEWAY_AUTH_HEADER, "  ", "declares no endpoint", id="blank_endpoint"),
        ],
    )
    def test_an_unusable_auth_header_backend_is_refused(self, api_key: str | None, auth_header: str, endpoint: str | None, match: str) -> None:
        with pytest.raises(MistralWorkerConfigurationError, match=match):
            MistralFactory.make_mistral_client(backend=_backend(api_key=api_key, auth_header=auth_header, endpoint=endpoint))

    @pytest.mark.parametrize("api_key", [None, ""], ids=["no_api_key", "empty_api_key"])
    def test_a_backend_with_an_endpoint_and_no_key_is_refused(self, monkeypatch: pytest.MonkeyPatch, api_key: str | None) -> None:
        """Given no key, the SDK would send the environment's MISTRAL_API_KEY to the backend's endpoint as a Bearer token."""
        monkeypatch.setenv("MISTRAL_API_KEY", _ENVIRONMENT_KEY)

        with pytest.raises(MistralWorkerConfigurationError, match="declares an endpoint but carries no api_key"):
            MistralFactory.make_mistral_client(backend=_backend(api_key=api_key, auth_header=None))

    @pytest.mark.parametrize(
        ("auth_header", "expected_authorization"),
        [
            pytest.param(None, f"Bearer {_GATEWAY_KEY}", id="bearer"),
            pytest.param(_GATEWAY_AUTH_HEADER, "Bearer unused-auth-via-backend-header", id="auth_header"),
        ],
    )
    @pytest.mark.asyncio(loop_scope="class")
    async def test_no_call_to_an_endpoint_carries_the_environment_key(
        self,
        mocker: MockerFixture,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        auth_header: str | None,
        expected_authorization: str,
    ) -> None:
        """A backend with an endpoint sends its own key on every call, never the environment's MISTRAL_API_KEY."""
        monkeypatch.setenv("MISTRAL_API_KEY", _ENVIRONMENT_KEY)
        local_file = tmp_path / "scan.pdf"
        local_file.write_bytes(b"%PDF-1.7 bytes")
        mocker.patch(
            "pipelex.providers.mistral.mistral_factory.prepare_file_from_uri",
            return_value=PreparedFileLocalPath(path=str(local_file)),
        )
        transport = _RecordingTransport(chat_answer=_TEXT_ANSWER)
        sdk_client = _make_client(mocker, backend=_backend(api_key=_GATEWAY_KEY, auth_header=auth_header), transport=transport)

        await _llm_worker(mocker, sdk_client=sdk_client)._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        await _extract_worker(mocker, sdk_client=sdk_client)._extract_pages(extract_job=_extract_job(mocker, document_uri=str(local_file)))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        sdk_client.models.list()

        paths = [request.url.path for request in transport.requests]
        assert paths == ["/mistral/v1/chat/completions", "/mistral/v1/files", "/mistral/v1/files/file-1/url", "/mistral/v1/ocr", "/mistral/v1/models"]
        for request in transport.requests:
            assert request.url.host == httpx2.URL(_GATEWAY_ENDPOINT).host
            assert request.headers["authorization"] == expected_authorization
            for header_value in request.headers.values():
                assert _ENVIRONMENT_KEY not in header_value
