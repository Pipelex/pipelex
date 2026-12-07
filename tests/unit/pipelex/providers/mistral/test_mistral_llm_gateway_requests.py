# The Mistral LLM worker reaches a gateway: its client points at the backend's endpoint, and an extras factory's headers ride on each call.
#
# The text and structured calls are driven over a real Mistral SDK client whose transport is an `httpx.MockTransport`,
# so the test reads the URL and the headers that reach the wire, through instructor's real loop on the structured path.

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from instructor import Mode, from_mistral
from mistralai.client import Mistral
from mistralai.client.types import UNSET
from typing_extensions import override

from pipelex.cogt.document.prompt_document import PromptDocumentBase64, PromptDocumentUri
from pipelex.cogt.image.prompt_image import PromptImageDetail, PromptImageUri
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.plugins.backend_extras_factory import BackendExtrasFactory
from pipelex.providers.mistral.mistral_exceptions import MistralWorkerConfigurationError
from pipelex.providers.mistral.mistral_factory import MistralFactory
from pipelex.providers.mistral.mistral_llm_worker import MistralLLMWorker
from tests.helpers.instructor_test_utils import DummySchema, make_llm_job

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec

_GATEWAY_ENDPOINT = "https://gateway.example.com/mistral"
_METADATA_HEADER = "x-test-metadata"
_PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
_PDF_BASE64 = base64.b64encode(_PDF_BYTES).decode()
_DOCUMENT_HTTP_URL = "https://example.com/contract.pdf"
_IMAGE_HTTP_URL = "https://example.com/chart.png"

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


class _RecordingExtrasFactory(BackendExtrasFactory):
    """Answers each request with a header naming its output, and remembers what it was asked."""

    def __init__(self, *, extra_body: dict[str, Any] | None = None):
        super().__init__()
        self.extra_body = extra_body or {}
        self.asked: list[tuple[InferenceJobAbstract, str]] = []

    @override
    def make_extras(
        self, inference_model: InferenceModelSpec, *, inference_job: InferenceJobAbstract, output_desc: str
    ) -> tuple[dict[str, str], dict[str, Any]]:
        del inference_model
        self.asked.append((inference_job, output_desc))
        return {_METADATA_HEADER: f"job-{output_desc}"}, self.extra_body


class _RecordingTransport:
    """Answers every request with one JSON body and keeps each request it received."""

    def __init__(self, answer: dict[str, Any]):
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json=self.answer)

    def make_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


def _llm_worker(mocker: MockerFixture, *, transport: _RecordingTransport, extras_factory: BackendExtrasFactory | None) -> MistralLLMWorker:
    """A worker whose text and instructor clients share one SDK client pointed at the gateway endpoint."""
    sdk_client = Mistral(api_key="test-key", server_url=_GATEWAY_ENDPOINT, async_client=transport.make_client())
    worker = object.__new__(MistralLLMWorker)
    worker.extras_factory = extras_factory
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


@pytest.mark.asyncio(loop_scope="class")
class TestMistralLLMGatewayRequests:
    async def test_a_text_call_carries_the_factory_headers_to_the_endpoint(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(_TEXT_ANSWER)
        extras_factory = _RecordingExtrasFactory()
        worker = _llm_worker(mocker, transport=transport, extras_factory=extras_factory)
        llm_job = make_llm_job(mocker)

        result = await worker._gen_text(llm_job=llm_job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert result == "answer"
        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/chat/completions"
        assert request.headers[_METADATA_HEADER] == f"job-{InferenceOutputType.TEXT}"
        assert extras_factory.asked == [(llm_job, InferenceOutputType.TEXT)]

    async def test_a_structured_call_carries_the_factory_headers_through_instructor(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(_TOOL_ANSWER)
        extras_factory = _RecordingExtrasFactory()
        worker = _llm_worker(mocker, transport=transport, extras_factory=extras_factory)
        llm_job = make_llm_job(mocker)

        result = await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert result.text == "answer"
        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/chat/completions"
        assert request.headers[_METADATA_HEADER] == "job-DummySchema"
        assert extras_factory.asked == [(llm_job, "DummySchema")]

    async def test_without_a_factory_no_header_is_added(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(_TEXT_ANSWER)
        worker = _llm_worker(mocker, transport=transport, extras_factory=None)

        await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        (request,) = transport.requests
        assert _METADATA_HEADER not in request.headers
        assert request.headers["authorization"] == "Bearer test-key"

    async def test_body_additions_are_refused_before_any_request(self, mocker: MockerFixture) -> None:
        transport = _RecordingTransport(_TEXT_ANSWER)
        worker = _llm_worker(mocker, transport=transport, extras_factory=_RecordingExtrasFactory(extra_body={"metadata": {"run": "r1"}}))

        with pytest.raises(MistralWorkerConfigurationError, match="body additions"):
            await worker._gen_text(llm_job=make_llm_job(mocker))  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert transport.requests == []

    @pytest.mark.parametrize("is_structured", [True, False])
    async def test_prompt_documents_and_images_reach_the_wire(self, mocker: MockerFixture, is_structured: bool) -> None:
        """Every prompt document reaches Mistral as a `document_url` part beside the image, on the structured path as on the text path."""
        transport = _RecordingTransport(_TOOL_ANSWER if is_structured else _TEXT_ANSWER)
        worker = _llm_worker(mocker, transport=transport, extras_factory=_RecordingExtrasFactory())
        llm_job = make_llm_job(mocker)
        llm_job.job_params.image_detail = PromptImageDetail.HIGH
        llm_job.llm_prompt = LLMPrompt(
            system_text="You read contracts.",
            user_text="Summarise the documents.",
            user_images=[PromptImageUri(uri=_IMAGE_HTTP_URL)],
            user_documents=[PromptDocumentBase64(base64_data=_PDF_BASE64, mime_type="application/pdf"), PromptDocumentUri(uri=_DOCUMENT_HTTP_URL)],
        )

        if is_structured:
            await worker._gen_object(llm_job=llm_job, schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        else:
            await worker._gen_text(llm_job=llm_job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        (request,) = transport.requests
        assert str(request.url) == f"{_GATEWAY_ENDPOINT}/v1/chat/completions"
        messages = json.loads(request.content)["messages"]
        assert messages[0] == {"role": "system", "content": "You read contracts."}
        assert messages[1]["role"] == "user"
        parts = messages[1]["content"]
        assert parts[0] == {"type": "text", "text": "Summarise the documents."}
        assert parts[1]["type"] == "image_url"
        image_url = parts[1]["image_url"]
        # The text path sends the bare URL, the structured path the URL with its detail: Mistral reads both
        assert (image_url["url"] if isinstance(image_url, dict) else image_url) == _IMAGE_HTTP_URL
        assert parts[2:] == [
            {"type": "document_url", "document_url": f"data:application/pdf;base64,{_PDF_BASE64}"},
            {"type": "document_url", "document_url": _DOCUMENT_HTTP_URL},
        ]
