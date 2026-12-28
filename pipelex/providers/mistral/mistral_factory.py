import base64
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2
from mistralai.client import Mistral
from mistralai.client.models import (
    ChatCompletionRequestMessage,
    ChatCompletionRequestMessageTypedDict,
    ContentChunk,
    ContentChunkTypedDict,
    DocumentURLChunk,
    DocumentURLChunkTypedDict,
    ImageURLChunk,
    ImageURLChunkTypedDict,
    ImageURLTypedDict,
    OCRImageObject,
    OCRResponse,
    SystemMessage,
    SystemMessageTypedDict,
    TextChunk,
    TextChunkTypedDict,
    UsageInfo,
    UserMessage,
    UserMessageTypedDict,
)
from mistralai.client.utils import BackoffStrategy, Logger, RetryConfig, get_default_logger
from typing_extensions import override

if TYPE_CHECKING:
    from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
    from pipelex.plugins.backend_extras_factory import BackendExtrasFactory

from pipelex import log
from pipelex.cogt.document.prompt_document import PromptDocument
from pipelex.cogt.document.prompt_document_utils import prep_prompt_documents
from pipelex.cogt.exceptions import SdkTypeError
from pipelex.cogt.extract.bounding_box import BoundingBox
from pipelex.cogt.extract.extract_output import ExtractedImageFromPage, ExtractOutput, Page
from pipelex.cogt.file.file_preparation_utils import prepare_file_from_uri
from pipelex.cogt.image.image_size import ImageSize
from pipelex.cogt.image.prompt_image import PromptImage, PromptImageDetail
from pipelex.cogt.image.prompt_image_utils import prep_prompt_images, prepare_prompt_image
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.config import fetch_max_bytes, get_config
from pipelex.providers.mistral.mistral_exceptions import MistralExtractResponseError, MistralWorkerConfigurationError
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES, format_key_from_mime_type, identify_mime_type
from pipelex.tools.uri.data_url import is_data_url, parse_data_url
from pipelex.tools.uri.prepared_file import PreparedFileBase64, PreparedFileHttpUrl, PreparedFileLocalPath, PreparedFileStorageUri
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS, load_bytes_from_any_uri


class MistralExtraField(StrEnum):
    AUTH_HEADER = "auth_header"


# How httpx2 itself prints the value of a header it knows to be secret
_MASKED_HEADER_VALUE = "[secure]"


class _HeaderMaskingLogger(Logger):
    """The SDK's debug logger, with the value of one header masked wherever a request's or a response's headers are logged.

    With MISTRAL_DEBUG set, the SDK logs every request's headers, and httpx2 masks only `Authorization` and
    `Proxy-Authorization` when it prints them: a backend's own auth header would be logged with the key in it.
    """

    def __init__(self, *, inner: Logger, masked_header: str):
        self.inner = inner
        self.masked_header = masked_header

    @override
    def debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self.inner.debug(msg, *(self._masked(arg=arg) for arg in args), **kwargs)

    def _masked(self, *, arg: Any) -> Any:
        if isinstance(arg, httpx2.Headers) and self.masked_header in arg:
            masked_headers = arg.copy()
            masked_headers[self.masked_header] = _MASKED_HEADER_VALUE
            return masked_headers
        return arg


# The Mistral SDK always sends its api_key as `Authorization: Bearer <api_key>`. A backend that authenticates on a
# header of its own still gives the SDK something for that slot, a fixed placeholder that is never a credential, so
# the real key travels only in the named header. Same wording as the Anthropic and OpenAI-substrate factories.
_PLACEHOLDER_API_KEY = "unused-auth-via-backend-header"

# The header the SDK writes its api_key into: a backend naming it as its auth header would see the placeholder win.
_SDK_AUTH_HEADER = "authorization"


class MistralFactory:
    #########################################################
    # Client
    #########################################################

    @classmethod
    def make_mistral_client(
        cls,
        backend: InferenceBackend,
    ) -> Mistral:
        # Tier 1 transport retry: the Mistral SDK does NOT retry transient transport failures by
        # default. Wire it explicitly from config so it matches the other SDK-backed workers.
        # Note: the Mistral SDK's retry is backoff/time-budget based — it has no attempt-count
        # knob — so transport_max_retries acts here as an on/off switch (a positive value enables
        # a bounded-backoff retry of transient transport failures, including connection errors).
        transport_max_retries = get_config().inference.transport_max_retries
        retry_config: RetryConfig | None = None
        if transport_max_retries > 0:
            retry_config = RetryConfig(
                strategy="backoff",
                backoff=BackoffStrategy(initial_interval=500, max_interval=60000, exponent=1.5, max_elapsed_time=30000),
                retry_connection_errors=True,
            )
        # The backend's endpoint, when it declares one, replaces the SDK's own server (`https://api.mistral.ai`):
        # it is the root the SDK appends each route to (`/v1/chat/completions`, `/v1/ocr`, `/v1/files`), so a
        # gateway speaking the Mistral protocol under a prefix of its own is reached by naming that prefix.
        has_endpoint = bool(backend.endpoint and backend.endpoint.strip())
        # Given no key, the SDK sends the environment's MISTRAL_API_KEY as its Bearer token: right for Mistral itself,
        # but a backend that names an endpoint of its own would hand the Mistral key to that server.
        if has_endpoint and not backend.api_key:
            msg = (
                f"Backend '{backend.name}' declares an endpoint but carries no api_key: the Mistral SDK would send "
                "the environment's MISTRAL_API_KEY to that endpoint, so a backend with an endpoint carries its own key"
            )
            raise MistralWorkerConfigurationError(msg)
        auth_header_config = backend.get_extra_config(MistralExtraField.AUTH_HEADER)
        if auth_header_config is None:
            return Mistral(api_key=backend.api_key, server_url=backend.endpoint, retry_config=retry_config)

        # The backend speaks the Mistral protocol but authenticates on a header of its own rather than on
        # `Authorization: Bearer`: a gateway that never reads `Authorization` would receive a key left in the SDK's
        # own slot as an anonymous request, and would pass it on to whatever it forwards to. The SDK's slot gets a
        # placeholder, and the key rides in the named header as a default header of the SDK's sync and async HTTP
        # clients, so every call carries it: chat, structured output through instructor, OCR, file upload, signed
        # URL and the synchronous model listing alike.
        if not backend.api_key:
            msg = f"Backend '{backend.name}' sets '{MistralExtraField.AUTH_HEADER}' but carries no api_key"
            raise MistralWorkerConfigurationError(msg)
        # Without an endpoint the SDK calls `https://api.mistral.ai`, which would receive the gateway's key in that header
        if not has_endpoint:
            msg = (
                f"Backend '{backend.name}' sets '{MistralExtraField.AUTH_HEADER}' but declares no endpoint: "
                "the gateway key would go to Mistral's own API"
            )
            raise MistralWorkerConfigurationError(msg)
        auth_header = str(auth_header_config)
        if auth_header.lower() == _SDK_AUTH_HEADER:
            msg = (
                f"Backend '{backend.name}' sets '{MistralExtraField.AUTH_HEADER}' to '{auth_header}', the header the Mistral SDK "
                "fills with its own key: leave the extra out to send the key there as a Bearer token"
            )
            raise MistralWorkerConfigurationError(msg)
        # The SDK builds its own HTTP clients, so it still owns them and closes them when the client is collected:
        # clients handed to it would be marked as supplied and left open, a connection pool per HTTP client left open.
        # The SDK's debug logger, which prints each request's headers when MISTRAL_DEBUG is set, masks the auth header.
        sdk_client = Mistral(
            api_key=_PLACEHOLDER_API_KEY,
            server_url=backend.endpoint,
            retry_config=retry_config,
            debug_logger=_HeaderMaskingLogger(inner=get_default_logger(), masked_header=auth_header),
        )
        sdk_configuration = sdk_client.sdk_configuration
        for http_client in (sdk_configuration.client, sdk_configuration.async_client):
            if not isinstance(http_client, (httpx2.Client, httpx2.AsyncClient)):
                msg = f"The Mistral SDK built a '{type(http_client)}' HTTP client for backend '{backend.name}', not an httpx2 client"
                raise SdkTypeError(msg)
            http_client.headers[auth_header] = backend.api_key
            # The SDK's clients follow redirects, and httpx2 drops only `Authorization` when one leaves the origin:
            # a redirect from the gateway would replay the key in its own header to wherever it points.
            http_client.follow_redirects = False
        return sdk_client

    @classmethod
    def make_request_headers(
        cls,
        *,
        extras_factory: "BackendExtrasFactory | None",
        inference_model: "InferenceModelSpec",
        inference_job: "InferenceJobAbstract",
        output_desc: str,
    ) -> dict[str, str] | None:
        """The headers one call to the Mistral API adds, asked of the backend's extras factory, or None without one.

        Every direct Mistral backend builds its workers without a factory and sends nothing of the kind. A plugin that
        reaches a gateway speaking the Mistral protocol builds them with a `BackendExtrasFactory`, the seam the
        Anthropic and OpenAI-substrate workers take, and its factory decides per request what joins the call: a header
        naming the job, for instance. The headers ride on each SDK call as its `http_headers`, every call a job makes
        included, a file upload for OCR as much as the OCR request itself.

        The Mistral SDK sends no arbitrary body additions, so a factory asking for some is refused rather than
        silently dropped. Its `is_storage_uri_enabled` flag is not read: the Mistral workers always send a stored
        prompt file's bytes.
        """
        if extras_factory is None:
            return None
        extra_headers, extra_body = extras_factory.make_extras(inference_model, inference_job=inference_job, output_desc=output_desc)
        if extra_body:
            msg = (
                f"The extras factory of model '{inference_model.desc}' asks for body additions "
                f"({', '.join(sorted(extra_body))}), which the Mistral SDK cannot send: a Mistral backend takes headers only"
            )
            raise MistralWorkerConfigurationError(msg)
        return extra_headers or None

    #########################################################
    # Message
    #########################################################

    async def make_simple_messages(self, llm_job: LLMJob) -> list[ChatCompletionRequestMessage]:
        """Makes a list of messages with a system message (if provided) and followed by a user message."""
        messages: list[ChatCompletionRequestMessage] = []
        if system_text := llm_job.llm_prompt.system_text:
            messages.append(SystemMessage(content=system_text))

        user_content: list[ContentChunk] = []
        if user_text := llm_job.llm_prompt.user_text:
            user_content.append(TextChunk(text=user_text))
        if user_images := llm_job.llm_prompt.user_images:
            image_factories = [partial(self.make_mistral_image_url, prompt_image=img) for img in user_images]
            image_chunks = await gather_bounded(image_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
            user_content.extend(image_chunks)
        if user_documents := llm_job.llm_prompt.user_documents:
            document_factories = [partial(self.make_mistral_document_url, prompt_document=doc) for doc in user_documents]
            document_chunks = await gather_bounded(document_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
            user_content.extend(document_chunks)
        if user_content:
            messages.append(UserMessage(content=user_content))

        return messages

    async def make_mistral_image_url(self, prompt_image: PromptImage) -> ImageURLChunk:
        """Convert a PromptImage to a Mistral ImageURLChunk.

        Uses the unified prepare_prompt_image() which supports all URI types
        including pipelex-storage://.
        """
        # Mistral accepts HTTP URLs directly, so we enable them
        prepared = await prepare_prompt_image(prompt_image=prompt_image, is_http_url_enabled=True)

        image_url: str
        match prepared:
            case PreparedFileBase64():
                image_url = prepared.as_data_url()
            case PreparedFileHttpUrl():
                image_url = prepared.url
            case PreparedFileStorageUri() | PreparedFileLocalPath():
                msg = f"{type(prepared).__name__} is not supported for images - should be converted to base64"
                raise TypeError(msg)

        return ImageURLChunk(image_url=image_url)

    async def make_mistral_document_url(self, prompt_document: PromptDocument) -> DocumentURLChunk:
        """Convert a PromptDocument to a Mistral DocumentURLChunk."""
        return DocumentURLChunk(document_url=await self._resolve_document_url(prompt_document=prompt_document))

    async def _resolve_document_url(self, *, prompt_document: PromptDocument) -> str:
        """The URL Mistral reads a prompt document from: its HTTP URL as is, anything else as a base64 data URL.

        Uses the unified prep_prompt_documents() which supports all URI types
        including pipelex-storage://. Both message builders resolve documents here, so the text and the
        structured requests carry the same document part.
        """
        # Mistral accepts HTTP URLs directly, so we enable them
        prepped_documents = await prep_prompt_documents(prompt_documents=[prompt_document], is_http_url_enabled=True)
        prepped = prepped_documents[0]

        document_url: str
        match prepped:
            case PreparedFileBase64():
                document_url = prepped.as_data_url()
            case PreparedFileHttpUrl():
                document_url = prepped.url
            case PreparedFileStorageUri() | PreparedFileLocalPath():
                msg = f"{type(prepped).__name__} is not supported for documents - should be converted to base64"
                raise TypeError(msg)

        return document_url

    async def make_simple_messages_for_instructor(
        self,
        llm_job: LLMJob,
    ) -> list[ChatCompletionRequestMessageTypedDict]:
        """Makes the messages of a structured request: a system message (if provided), then a user message.

        instructor's Mistral modes read and extend the messages as plain dicts, so they cannot take the SDK models
        `make_simple_messages` builds; it hands these dicts to `chat.complete_async` unchanged, where the SDK
        validates them into the same chunks. The user message carries the text, every image as an `image_url` part
        and every document as a `document_url` part, as the text path does.

        Uses the unified prep_prompt_images() and prep_prompt_documents() which support all URI types
        including pipelex-storage://.
        """
        llm_prompt = llm_job.llm_prompt
        messages: list[ChatCompletionRequestMessageTypedDict] = []
        user_contents: list[ContentChunkTypedDict] = []
        if system_content := llm_prompt.system_text:
            messages.append(SystemMessageTypedDict(role="system", content=system_content))
        # TODO: confirm that we can prompt without user_contents, for instance if we have only images,
        # otherwise consider using a default user_content
        if user_prompt_text := llm_prompt.user_text:
            user_contents.append(TextChunkTypedDict(type="text", text=user_prompt_text))

        if user_images := llm_prompt.user_images:
            detail = llm_job.job_params.image_detail or PromptImageDetail.AUTO
            # Mistral accepts HTTP URLs directly
            prepared_images = await prep_prompt_images(prompt_images=user_images, is_http_url_enabled=True)
            for prepared in prepared_images:
                url: str
                match prepared:
                    case PreparedFileBase64():
                        url = prepared.as_data_url()
                    case PreparedFileHttpUrl():
                        url = prepared.url
                    case PreparedFileStorageUri() | PreparedFileLocalPath():
                        msg = f"{type(prepared).__name__} is not supported for images - should be converted to base64"
                        raise TypeError(msg)

                user_contents.append(ImageURLChunkTypedDict(type="image_url", image_url=ImageURLTypedDict(url=url, detail=detail.as_openai_detail)))

        if user_documents := llm_prompt.user_documents:
            document_factories = [partial(self._resolve_document_url, prompt_document=doc) for doc in user_documents]
            document_urls = await gather_bounded(document_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
            for document_url in document_urls:
                user_contents.append(DocumentURLChunkTypedDict(type="document_url", document_url=document_url))

        messages.append(UserMessageTypedDict(role="user", content=user_contents))
        return messages

    def make_nb_tokens_by_category(self, usage: UsageInfo) -> NbTokensByCategoryDict:
        nb_tokens_by_category: NbTokensByCategoryDict = {
            TokenCategory.INPUT: usage.prompt_tokens or 0,
            TokenCategory.OUTPUT: usage.completion_tokens or 0,
        }
        return nb_tokens_by_category

    @classmethod
    async def make_extract_output_from_mistral_response(
        cls,
        mistral_extract_response: OCRResponse,
    ) -> ExtractOutput:
        """Convert Mistral OCR response to ExtractOutput.

        Images are included if present in the response (controlled by image_limit in the API call).
        """
        pages: dict[int, Page] = {}
        for response_page in mistral_extract_response.pages:
            extracted_images: list[ExtractedImageFromPage] = []
            for mistral_ocr_image_obj in response_page.images:
                extracted_image = cls.make_extracted_image_from_page_from_mistral_ocr_image_obj(mistral_ocr_image_obj)
                extracted_images.append(extracted_image)
            page = Page(
                text=response_page.markdown,
                extracted_images=extracted_images,
            )
            pages[response_page.index] = page

        return ExtractOutput(
            pages=pages,
        )

    @classmethod
    def _clean_mistral_image_base64(cls, base64_str: str) -> str:
        """Clean Mistral's base64 image data by removing prepended metadata bytes.

        Mistral OCR sometimes prepends metadata bytes before the actual image data.
        This method scans for the image magic number and removes everything before it.

        Args:
            base64_str: The base64-encoded image string from Mistral

        Returns:
            Cleaned base64 string with metadata removed if it was present
        """
        try:
            decoded_bytes = base64.b64decode(base64_str)

            # Image file magic numbers
            jpeg_magic = b"\xff\xd8"  # JPEG SOI (Start of Image) - FF D8
            png_magic = b"\x89PNG"  # PNG signature

            # Check if the data already starts with a valid image magic number
            if decoded_bytes[:2] == jpeg_magic:
                return base64_str
            if decoded_bytes[:4] == png_magic:
                return base64_str

            # Scan for JPEG magic in the first 32 bytes
            jpeg_pos = decoded_bytes[:32].find(jpeg_magic)
            if jpeg_pos > 0:
                cleaned_bytes = decoded_bytes[jpeg_pos:]
                return base64.b64encode(cleaned_bytes).decode("ascii")

            # Scan for PNG magic in the first 32 bytes
            png_pos = decoded_bytes[:32].find(png_magic)
            if png_pos > 0:
                cleaned_bytes = decoded_bytes[png_pos:]
                return base64.b64encode(cleaned_bytes).decode("ascii")

            # No image magic number in the first 32 bytes: return the original
            return base64_str
        except ValueError as exc:
            # base64 decode/encode failed (binascii.Error / UnicodeDecodeError, both ValueError subclasses) — return the original string unmodified
            log.debug("A base64 image could not be cleaned and was kept as it came", fields=error_fields(exc=exc))
            return base64_str

    @classmethod
    def make_extracted_image_from_page_from_mistral_ocr_image_obj(
        cls,
        mistral_ocr_image_obj: OCRImageObject,
    ) -> ExtractedImageFromPage:
        if not mistral_ocr_image_obj.image_base64:
            msg = "Mistral OCR image object does not have an image base64"
            raise MistralExtractResponseError(msg)

        # Clean the base64 data to remove any prepended metadata bytes
        cleaned_base64 = cls._clean_mistral_image_base64(mistral_ocr_image_obj.image_base64)

        width: int | None = None
        height: int | None = None
        if mistral_ocr_image_obj.top_left_x is not None and mistral_ocr_image_obj.bottom_right_x is not None:
            width = mistral_ocr_image_obj.bottom_right_x - mistral_ocr_image_obj.top_left_x
        if mistral_ocr_image_obj.top_left_y is not None and mistral_ocr_image_obj.bottom_right_y is not None:
            height = mistral_ocr_image_obj.bottom_right_y - mistral_ocr_image_obj.top_left_y
        size: ImageSize | None = None
        if width is not None and height is not None:
            size = ImageSize(width=width, height=height)
        bounding_box: BoundingBox | None
        if (
            mistral_ocr_image_obj.top_left_x is not None
            and mistral_ocr_image_obj.top_left_y is not None
            and mistral_ocr_image_obj.bottom_right_x is not None
            and mistral_ocr_image_obj.bottom_right_y is not None
        ):
            bounding_box = BoundingBox.make_from_two_corners(
                top_left_x=mistral_ocr_image_obj.top_left_x,
                top_left_y=mistral_ocr_image_obj.top_left_y,
                bottom_right_x=mistral_ocr_image_obj.bottom_right_x,
                bottom_right_y=mistral_ocr_image_obj.bottom_right_y,
            )
        else:
            bounding_box = None

        return ExtractedImageFromPage(
            size=size,
            base64_str=cleaned_base64,
            mime_type="image/jpeg",  # Mistral OCR returns JPEG images
            bounding_box=bounding_box,
        )

    #########################################################
    # Document preparation for OCR
    #########################################################

    @classmethod
    async def make_mistral_image_url_chunk_from_uri(
        cls,
        uri: str,
    ) -> ImageURLChunkTypedDict:
        """Create a Mistral image_url document from a URI.

        Resolves the URI and converts it to a format suitable for Mistral's OCR API.
        Supports HTTP URLs (kept as-is) and local paths (converted to base64 data URLs).

        Args:
            uri: The URI string to resolve (HTTP URL, local path, etc.)

        Returns:
            An ImageURLChunkTypedDict suitable for Mistral OCR API

        Example:
            >>> doc = await make_mistral_image_url_chunk_from_uri("https://pipelex-pytest-assets.s3.eu-west-3.amazonaws.com/png_example.png")
            >>> doc
            {"type": "image_url", "image_url": "https://pipelex-pytest-assets.s3.eu-west-3.amazonaws.com/png_example.png"}
        """
        prepared = await prepare_file_from_uri(uri=uri, keep_http_url=True, keep_local_path=False)

        image_url: str
        match prepared:
            case PreparedFileHttpUrl():
                image_url = prepared.url
            case PreparedFileBase64():
                image_url = prepared.as_data_url()
            case PreparedFileStorageUri() | PreparedFileLocalPath():
                # This shouldn't happen: keep_local_path=False, and a storage URI is always loaded here
                msg = f"Unexpected {type(prepared).__name__} for URI: {uri}"
                raise TypeError(msg)

        return ImageURLChunkTypedDict(
            type="image_url",
            image_url=image_url,
        )

    @classmethod
    async def make_mistral_document_url_chunk_from_uri(
        cls,
        *,
        mistral_client: Mistral,
        uri: str,
        mime_type: str | None = None,
        http_headers: dict[str, str] | None = None,
    ) -> DocumentURLChunkTypedDict:
        """Create a Mistral document_url document from a URI.

        Resolves the URI and converts it to a format suitable for Mistral's OCR API.
        For HTTP URLs: kept as-is
        For local paths: uploads to Mistral and gets a signed URL
        For anything else (a data URL, a stored file): a data URL, labelled with `mime_type` when it names a format

        Mistral reads a data URL by its label and refuses one labelled `application/zip` or
        `application/octet-stream`, which is what sniffing the bytes says of an Office file whose
        identifying entry comes late in its archive. Run setup has already settled the file's type
        from its bytes, its declared type and its name, so that type labels the data URL when known.

        Args:
            mistral_client: Mistral client (required for local file uploads)
            uri: The URI string to resolve (HTTP URL, local path, etc.)
            mime_type: The file's type as run setup identified it, None when unknown
            http_headers: The headers the backend's extras factory adds to each request, sent with the upload and the signed-URL calls

        Returns:
            A DocumentURLChunkTypedDict suitable for Mistral OCR API

        Raises:
            ValueError: If mistral_client is None and a local file needs to be uploaded

        Example:
            >>> doc = await make_mistral_document_url_chunk_from_uri(uri="https://pipelex-pytest-assets.s3.eu-west-3.amazonaws.com/Job-Offer-Scan.pdf")
            >>> doc
            {"type": "document_url", "document_url": "https://pipelex-pytest-assets.s3.eu-west-3.amazonaws.com/Job-Offer-Scan.pdf"}
        """
        prepared = await prepare_file_from_uri(uri=uri, keep_http_url=True, keep_local_path=True)

        document_url: str
        match prepared:
            case PreparedFileHttpUrl():
                document_url = prepared.url
            case PreparedFileLocalPath():
                uploaded_file_id = await cls.upload_file_to_mistral_for_ocr(
                    mistral_client=mistral_client,
                    file_path=Path(prepared.path),
                    http_headers=http_headers,
                )
                signed_url_response = await mistral_client.files.get_signed_url_async(file_id=uploaded_file_id, http_headers=http_headers)
                document_url = signed_url_response.url
            case PreparedFileStorageUri():
                # This shouldn't happen: a storage URI is always loaded here
                msg = f"Unexpected PreparedFileStorageUri for URI: {uri}"
                raise TypeError(msg)
            case PreparedFileBase64():
                # A data URL or a stored file, its bytes already read: it is sent inline
                inline_mime_type = cls._inline_document_mime_type(uri=uri, mime_type=mime_type, prepared=prepared)
                document_url = f"data:{inline_mime_type};base64,{prepared.base64_data}"

        return DocumentURLChunkTypedDict(
            type="document_url",
            document_url=document_url,
        )

    #########################################################
    # Utils
    #########################################################
    @classmethod
    def _inline_document_mime_type(cls, *, uri: str, mime_type: str | None, prepared: PreparedFileBase64) -> str:
        """The label of a document sent inline: the identified type when known, else run setup's rule applied here.

        Without an identified type, which a caller of the kernel that skips run setup may leave out, the type comes from
        the bytes and, for a data URL, its declared type, by `identify_mime_type`, so a correctly labelled Office data
        URL whose bytes sniff as a bare zip keeps its Office label. The sniffed type stands when that names nothing.
        """
        if format_key_from_mime_type(mime_type=mime_type) is not None and mime_type is not None:
            return mime_type
        declared_mime_type = parse_data_url(uri=uri).media_type if is_data_url(uri=uri) else None
        head = base64.b64decode(prepared.base64_data[: FILE_HEAD_NB_BYTES // 3 * 4])
        identified_mime_type = identify_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=None)
        if format_key_from_mime_type(mime_type=identified_mime_type) is not None and identified_mime_type is not None:
            return identified_mime_type
        return prepared.mime_type

    @classmethod
    async def upload_file_to_mistral_for_ocr(
        cls,
        *,
        mistral_client: Mistral,
        file_path: Path,
        http_headers: dict[str, str] | None = None,
    ) -> str:
        """Upload a local file to Mistral.

        Args:
            file_path: Path to the local file to upload
            mistral_client: Mistral client
            http_headers: The headers the backend's extras factory adds to each request

        Returns:
            ID of the uploaded file

        Raises:
            UriContentTooLargeError: The file is past `[runtime.network] max_fetch_bytes`.
        """
        file_content = await load_bytes_from_any_uri(str(file_path), max_bytes=fetch_max_bytes())

        uploaded_file = await mistral_client.files.upload_async(
            file={"file_name": file_path.name, "content": file_content},
            purpose="ocr",
            http_headers=http_headers,
        )
        return uploaded_file.id
