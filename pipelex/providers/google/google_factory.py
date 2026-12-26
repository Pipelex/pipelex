import asyncio
import base64
import importlib
import importlib.util
from collections.abc import Coroutine
from functools import partial
from typing import Any, ClassVar, NamedTuple

import httpx
import httpx2
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from google.genai.client import Client as GoogleGenAiClient
from mthds.protocol.problem.registry import CoreCode

from pipelex import log
from pipelex.cogt.document.prompt_document import PromptDocument
from pipelex.cogt.document.prompt_document_utils import prepare_prompt_document_as_base64
from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCompletionError
from pipelex.cogt.image.prompt_image import PromptImage
from pipelex.cogt.image.prompt_image_utils import prepare_prompt_image_as_base64
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.config import get_config
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS

# The Gemini API version the client calls: the beta one, which serves every model the backend declares
GEMINI_API_VERSION = "v1beta"


def _aiohttp_transport_errors() -> tuple[type[Exception], ...]:
    """Aiohttp's connection and payload errors when aiohttp is installed, which google-genai then sends every async call through.

    Not its base `ClientError`, which also covers a URL it refuses, which is no network failure and never succeeds
    when sent again.
    """
    if importlib.util.find_spec("aiohttp") is None:
        return ()
    aiohttp_module = importlib.import_module("aiohttp")
    error_classes = (getattr(aiohttp_module, "ClientConnectionError", None), getattr(aiohttp_module, "ClientPayloadError", None))
    return tuple(error_class for error_class in error_classes if isinstance(error_class, type) and issubclass(error_class, Exception))


# The errors a Google GenAI SDK call raises when the API refused it or its transport failed, which the workers catch
# and classify. The SDK sends an async call through aiohttp whenever aiohttp is installed, which instructor's own
# dependencies install, else through httpx2, and through httpx when given an httpx client, so a transport failure is
# any of the three's.
GOOGLE_SDK_ERRORS: tuple[type[Exception], ...] = (
    genai_errors.ServerError,
    genai_errors.ClientError,
    httpx.TransportError,
    httpx2.TransportError,
    *_aiohttp_transport_errors(),
)


class GeminiStopSignal(NamedTuple):
    """How a Gemini answer says it stopped: at most one of the two reasons is set, and neither when it gives none."""

    # The first candidate's finish reason, as its value, when the answer holds a candidate
    finish_reason: str | None
    # The prompt feedback's block reason, as its value, when the answer holds no candidate: the prompt was blocked
    block_reason: str | None


class GoogleFactory:
    # The background tasks closing a Google async client, each held until it is done (see schedule_client_close)
    _pending_client_closes: ClassVar[set["asyncio.Task[None]"]] = set()

    @classmethod
    def make_google_client(cls, backend: InferenceBackend, *, is_idempotent: bool) -> GoogleGenAiClient:
        """Create a Google Gemini API client.

        Args:
            backend: The backend whose API key the client sends.
            is_idempotent: Whether the client's calls may be sent twice: a text call may, an image generation may not,
                since the SDK resends after a dropped connection the request may already have crossed, and a second
                image is billed again.

        """
        # Tier 1 transport retry: the Google GenAI SDK does NOT retry transient transport failures
        # unless retry_options is set. Wire it explicitly from config so it matches the other
        # SDK-backed workers. HttpRetryOptions.attempts counts the original attempt, hence the +1.
        # A client whose calls must not be sent twice gets one attempt, set rather than omitted: with no retry options
        # the SDK makes a one-shot resend of its own after a dropped connection.
        transport_max_retries = get_config().inference.transport_max_retries if is_idempotent else 0
        # The SDK defaults to the `v1` API since google-genai 3, which serves neither the `-latest` aliases nor the
        # preview models the backend declares: they exist on `v1beta` only, so the client is pinned to it.
        http_options = genai_types.HttpOptions(
            api_version=GEMINI_API_VERSION,
            retry_options=genai_types.HttpRetryOptions(attempts=transport_max_retries + 1),
        )
        return GoogleGenAiClient(api_key=backend.api_key, http_options=http_options)

    @classmethod
    def schedule_client_close(cls, *, event_loop: asyncio.AbstractEventLoop, close_coroutine: Coroutine[Any, Any, None]) -> None:
        """Close a Google async client in a background task on a running event loop, for a worker's teardown.

        The event loop keeps only a weak reference to a task, so a close task nothing else holds could be garbage-collected
        before it finishes. The class holds each one until it is done, when its done callbacks drop it and log a failure.
        """
        close_task = event_loop.create_task(close_coroutine)
        cls._pending_client_closes.add(close_task)
        close_task.add_done_callback(cls._pending_client_closes.discard)
        close_task.add_done_callback(lambda done: cls.log_client_close_failure(close_task=done))

    @classmethod
    def log_client_close_failure(cls, *, close_task: "asyncio.Task[None]") -> None:
        """Say at DEBUG why the background task closing a Google async client failed, as that task's done callback.

        A worker's teardown never raises, so a close that fails is only logged. A cancelled task holds no exception to
        read: ``Task.exception()`` raises ``CancelledError`` for it, which would escape the callback.
        """
        if close_task.cancelled():
            return
        close_exc = close_task.exception()
        if close_exc is not None:
            log.debug("A Google async client could not be closed", fields=error_fields(exc=close_exc))

    @classmethod
    async def prepare_image_part(cls, prompt_image: PromptImage) -> genai_types.Part:
        """Convert a PromptImage to Google genai Part format.

        Uses the unified prepare_prompt_image_as_base64() which supports all URI types
        including pipelex-storage://.
        """
        prepared = await prepare_prompt_image_as_base64(prompt_image)
        image_bytes = base64.b64decode(prepared.base64_data)
        return genai_types.Part.from_bytes(data=image_bytes, mime_type=prepared.mime_type)

    @classmethod
    async def prepare_document_part(cls, prompt_document: PromptDocument) -> genai_types.Part:
        """Convert a PromptDocument to Google genai Part format.

        Uses the unified prepare_prompt_document_as_base64() which supports all URI types
        including pipelex-storage://.
        """
        prepared = await prepare_prompt_document_as_base64(prompt_document)
        document_bytes = base64.b64decode(prepared.base64_data)
        return genai_types.Part.from_bytes(data=document_bytes, mime_type=prepared.mime_type)

    @classmethod
    async def prepare_user_contents(cls, llm_prompt: LLMPrompt) -> genai_types.ContentListUnion:
        """Prepare contents for Google genai API."""
        # Build list of parts for multimodal content
        parts: list[genai_types.Part] = []

        # Add text content if present
        if llm_prompt.user_text:
            parts.append(genai_types.Part.from_text(text=llm_prompt.user_text))

        # Add image parts if present
        if llm_prompt.user_images:
            # Prepare the images a few at a time, so a call past max_prompt_media_bytes stops reading the rest
            image_factories = [partial(cls.prepare_image_part, image) for image in llm_prompt.user_images]
            image_parts = await gather_bounded(image_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
            parts.extend(image_parts)

        # Add document parts if present
        if llm_prompt.user_documents:
            # Prepare the documents a few at a time, so a call past max_prompt_media_bytes stops reading the rest
            document_factories = [partial(cls.prepare_document_part, document) for document in llm_prompt.user_documents]
            document_parts = await gather_bounded(document_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
            parts.extend(document_parts)

        return genai_types.Content(parts=parts, role="user")

    @classmethod
    def read_stop_signal(cls, *, response: genai_types.GenerateContentResponse) -> GeminiStopSignal:
        """Read how a Gemini answer stopped, for the text and image workers alike.

        An answer holding a candidate says it in the first candidate's finish reason. An answer holding none was
        blocked before the model wrote anything, and says why in its prompt feedback's block reason, which is read
        only then: the two vocabularies share some words with different meanings.

        Args:
            response: The Gemini answer.

        Returns:
            The finish reason or the block reason the answer gives, each as its value, neither when it gives none.
        """
        if response.candidates:
            finish_reason = response.candidates[0].finish_reason
            return GeminiStopSignal(finish_reason=finish_reason.value if finish_reason else None, block_reason=None)
        if response.prompt_feedback and (block_reason := response.prompt_feedback.block_reason):
            return GeminiStopSignal(finish_reason=None, block_reason=block_reason.value)
        return GeminiStopSignal(finish_reason=None, block_reason=None)

    @classmethod
    def extract_text_from_response(cls, response: genai_types.GenerateContentResponse, *, model_desc: str) -> str:
        """Extract text from a Google Gemini response, skipping thinking parts.

        Args:
            response: The Google Gemini API response.
            model_desc: Model description for error messages.

        Returns:
            The concatenated text content from non-thinking parts.

        """
        if not response.candidates:
            msg = f"No candidates returned from model: {model_desc}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="Google Gemini returned no candidates — try rephrasing the prompt or using a different model",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        candidate = response.candidates[0]
        if not candidate.content or not candidate.content.parts:
            msg = f"No content parts in response from model: {model_desc}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="Google Gemini returned a candidate with no content parts — try rephrasing the prompt or using a different model",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        text_parts: list[str] = []
        for part in candidate.content.parts:
            if part.thought:
                continue
            if part.text:
                stripped = part.text.strip()
                if stripped:
                    text_parts.append(stripped)

        if not text_parts:
            msg = f"No text content in response from model: {model_desc}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="Google Gemini returned only thinking parts and no text — shorten the prompt, raise max_tokens, or disable thinking",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        return "\n\n".join(text_parts)

    @classmethod
    def count_output_tokens(cls, *, usage_metadata: genai_types.GenerateContentResponseUsageMetadata | None) -> int | None:
        """The tokens an answer took from its output limit: those of its thinking, which Gemini counts apart, and those it wrote.

        Args:
            usage_metadata: The answer's usage, None when it carries none.

        Returns:
            The sum of the two counts, None when the answer reports neither.
        """
        if usage_metadata is None:
            return None
        counts = [count for count in (usage_metadata.candidates_token_count, usage_metadata.thoughts_token_count) if count is not None]
        return sum(counts) if counts else None

    @classmethod
    def extract_token_usage(cls, usage_metadata: genai_types.GenerateContentResponseUsageMetadata | None) -> NbTokensByCategoryDict:
        """Extract token usage from Google's usage metadata."""
        if not usage_metadata:
            return {}

        nb_tokens_by_category: NbTokensByCategoryDict = {}

        # Add input tokens
        if usage_metadata.prompt_token_count:
            nb_tokens_by_category[TokenCategory.INPUT] = usage_metadata.prompt_token_count

        # Add output tokens
        if usage_metadata.candidates_token_count:
            nb_tokens_by_category[TokenCategory.OUTPUT] = usage_metadata.candidates_token_count

        # Add cached tokens if available
        if usage_metadata.cached_content_token_count:
            nb_tokens_by_category[TokenCategory.INPUT_CACHED] = usage_metadata.cached_content_token_count

        # Add thinking/reasoning tokens if available
        if usage_metadata.thoughts_token_count:
            nb_tokens_by_category[TokenCategory.OUTPUT_REASONING] = usage_metadata.thoughts_token_count

        return nb_tokens_by_category
