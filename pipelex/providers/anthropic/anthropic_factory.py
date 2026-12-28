import math
from enum import StrEnum
from typing import TYPE_CHECKING

from anthropic import AsyncAnthropic
from anthropic.lib.bedrock import AsyncAnthropicBedrock
from anthropic.types import Usage
from anthropic.types.document_block_param import DocumentBlockParam
from anthropic.types.image_block_param import ImageBlockParam
from anthropic.types.message_param import MessageParam

from pipelex import log
from pipelex.cogt.document.prompt_document_utils import prep_prompt_documents
from pipelex.cogt.image.prompt_image_utils import prep_prompt_images
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.config import get_config
from pipelex.plugins.model_handle import ModelHandle
from pipelex.providers.anthropic.anthropic_bedrock_sigv4 import AsyncAnthropicBedrockSigV4
from pipelex.providers.anthropic.anthropic_exceptions import AnthropicFactoryError
from pipelex.system.environment import get_optional_env
from pipelex.tools.aws.aws_config import BEDROCK_TOKEN_VAR_NAME, AwsKeyMethod, BedrockAccessVariant
from pipelex.tools.aws.exceptions import AwsCredentialsError
from pipelex.tools.uri.prepared_file import PreparedFile, PreparedFileBase64, PreparedFileHttpUrl, PreparedFileLocalPath, PreparedFileStorageUri

if TYPE_CHECKING:
    # Deferred import: avoid pulling heavy SDK at module-load time
    from openai.types.chat import ChatCompletionMessageParam

if TYPE_CHECKING:
    from anthropic.types.text_block_param import TextBlockParam


class AnthropicSdkVariant(StrEnum):
    ANTHROPIC = "anthropic"
    BEDROCK_ANTHROPIC = "bedrock_anthropic"


class AnthropicExtraField(StrEnum):
    AUTH_HEADER = "auth_header"


# The anthropic SDK refuses to build a client without a non-empty api_key, so a backend that
# authenticates on a header of its own still needs something in that slot. Same workaround, and
# same wording, as the OpenAI-substrate factories.
_PLACEHOLDER_API_KEY = "unused-auth-via-backend-header"


class AnthropicFactory:
    @staticmethod
    def make_anthropic_client(
        model_handle: ModelHandle,
        *,
        backend: InferenceBackend,
        sdk_variant: AnthropicSdkVariant | None = None,
    ) -> AsyncAnthropic | AsyncAnthropicBedrock:
        """Build the client for the handle's sdk, or for `sdk_variant` when one is given.

        `sdk_variant` is for a plugin that registers an sdk token of its own over the Anthropic protocol:
        its token names its worker, and the variant names the client that worker speaks through.
        """
        if sdk_variant is None:
            try:
                sdk_variant = AnthropicSdkVariant(model_handle.sdk)
            except ValueError as exc:
                msg = f"ModelHandle '{model_handle}' is not supported by AnthropicFactory"
                raise AnthropicFactoryError(msg) from exc

        # Tier 1 transport retry: set the SDK client's retry budget explicitly from config
        # instead of inheriting the silent SDK default (anthropic's own DEFAULT_MAX_RETRIES).
        transport_max_retries = get_config().inference.transport_max_retries

        match sdk_variant:
            case AnthropicSdkVariant.ANTHROPIC:
                auth_header_config = backend.get_extra_config(AnthropicExtraField.AUTH_HEADER)
                if auth_header_config is not None:
                    # The backend speaks the Anthropic protocol but authenticates on a header of
                    # its own rather than on `x-api-key`: a gateway that never looks at `x-api-key`
                    # would receive a key left in the SDK's own slot as an anonymous request. Carry it
                    # in the named header instead.
                    if not backend.api_key:
                        msg = f"Backend '{backend.name}' sets '{AnthropicExtraField.AUTH_HEADER}' but carries no api_key"
                        raise AnthropicFactoryError(msg)
                    return AsyncAnthropic(
                        api_key=_PLACEHOLDER_API_KEY,
                        base_url=backend.endpoint,
                        max_retries=transport_max_retries,
                        default_headers={str(auth_header_config): backend.api_key},
                    )
                # Given no key, the SDK sends the environment's ANTHROPIC_API_KEY, or its ANTHROPIC_AUTH_TOKEN: right for
                # Anthropic itself, but a backend that names an endpoint of its own would hand the Anthropic key to that server.
                if backend.endpoint and backend.endpoint.strip() and not backend.api_key:
                    msg = (
                        f"Backend '{backend.name}' declares an endpoint but carries no api_key: the Anthropic SDK would send the "
                        "environment's ANTHROPIC_API_KEY to that endpoint. Set the backend's api_key to the key that endpoint takes"
                    )
                    raise AnthropicFactoryError(msg)
                return AsyncAnthropic(
                    api_key=backend.api_key,
                    base_url=backend.endpoint,
                    max_retries=transport_max_retries,
                )
            case AnthropicSdkVariant.BEDROCK_ANTHROPIC:
                aws_config = get_config().runtime.aws
                match aws_config.bedrock_access_variant:
                    case BedrockAccessVariant.AWS_ACCESS:
                        # The configured variant wins over a Bedrock bearer token in the environment, which the SDK
                        # would otherwise pick up and refuse beside the access keys: see AsyncAnthropicBedrockSigV4.
                        is_bedrock_token_in_env = bool(get_optional_env(BEDROCK_TOKEN_VAR_NAME))
                        try:
                            aws_access_key_id, aws_secret_access_key, aws_region = aws_config.get_aws_access_keys()
                        except AwsCredentialsError as exc:
                            if not is_bedrock_token_in_env:
                                raise
                            # The cause's message may or may not end its sentence, depending on where the keys were looked for.
                            cause_message = str(exc).rstrip(".")
                            msg = (
                                f"{cause_message}. The environment sets {BEDROCK_TOKEN_VAR_NAME}, a Bedrock bearer token, which "
                                f'bedrock_access_variant = "{BedrockAccessVariant.AWS_ACCESS}" ignores: to authenticate with a '
                                f'bearer token instead, set bedrock_access_variant = "{BedrockAccessVariant.BEDROCK_TOKEN}" in [runtime.aws].'
                            )
                            match aws_config.api_key_method:
                                case AwsKeyMethod.ENV:
                                    pass
                                case AwsKeyMethod.SECRET_PROVIDER:
                                    msg += (
                                        f' Under api_key_method = "{AwsKeyMethod.SECRET_PROVIDER}", that variant reads '
                                        f"{BEDROCK_TOKEN_VAR_NAME} from the secrets provider, not from the environment."
                                    )
                            raise AwsCredentialsError(msg) from exc
                        if is_bedrock_token_in_env:
                            log.debug(
                                f"The {BEDROCK_TOKEN_VAR_NAME} environment variable was ignored, since "
                                f'bedrock_access_variant = "{BedrockAccessVariant.AWS_ACCESS}" signs with the configured AWS access keys'
                            )
                        return AsyncAnthropicBedrockSigV4(
                            aws_access_key=aws_access_key_id,
                            aws_secret_key=aws_secret_access_key,
                            aws_region=aws_region,
                            max_retries=transport_max_retries,
                        )
                    case BedrockAccessVariant.BEDROCK_TOKEN:
                        return AsyncAnthropicBedrock(
                            api_key=aws_config.get_bedrock_token(),
                            max_retries=transport_max_retries,
                        )

    @staticmethod
    def _make_image_block_param(prepped_image: PreparedFile) -> ImageBlockParam:
        """Convert a PreparedFile to an Anthropic ImageBlockParam."""
        image_block_param: ImageBlockParam
        match prepped_image:
            case PreparedFileBase64():
                image_block_param = {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": prepped_image.mime_type,  # type: ignore[typeddict-item]
                        "data": prepped_image.base64_data,
                    },  # pyright: ignore[reportAssignmentType]
                }
            case PreparedFileHttpUrl():
                image_block_param = {
                    "type": "image",
                    "source": {
                        "type": "url",
                        "url": prepped_image.url,
                    },
                }
            case PreparedFileStorageUri():
                # The backend reads the storage itself, so the URI travels as the source's URL.
                image_block_param = {
                    "type": "image",
                    "source": {
                        "type": "url",
                        "url": prepped_image.storage_uri,
                    },
                }
            case PreparedFileLocalPath():
                msg = "PreparedFileLocalPath is not supported for images - should be converted to base64"
                raise TypeError(msg)
        return image_block_param

    @staticmethod
    def _make_document_block_param(prepped_document: PreparedFile, *, title: str | None = None) -> DocumentBlockParam:
        """Convert a PreparedFile to an Anthropic DocumentBlockParam."""
        document_block_param: DocumentBlockParam
        match prepped_document:
            case PreparedFileBase64():
                source_dict: dict[str, str] = {
                    "type": "base64",
                    "media_type": prepped_document.mime_type,
                    "data": prepped_document.base64_data,
                }
                document_block_param = {
                    "type": "document",
                    "source": source_dict,  # type: ignore[typeddict-item]
                }  # pyright: ignore[reportAssignmentType]
                if title:
                    document_block_param["title"] = title
            case PreparedFileHttpUrl():
                document_block_param = {
                    "type": "document",
                    "source": {
                        "type": "url",
                        "url": prepped_document.url,
                    },
                }  # pyright: ignore[reportAssignmentType]
                if title:
                    document_block_param["title"] = title
            case PreparedFileStorageUri():
                # The backend reads the storage itself, so the URI travels as the source's URL.
                document_block_param = {
                    "type": "document",
                    "source": {
                        "type": "url",
                        "url": prepped_document.storage_uri,
                    },
                }  # pyright: ignore[reportAssignmentType]
                if title:
                    document_block_param["title"] = title
            case PreparedFileLocalPath():
                msg = "PreparedFileLocalPath is not supported for documents - should be converted to base64"
                raise TypeError(msg)
        return document_block_param

    @classmethod
    async def make_user_message(
        cls,
        llm_job: LLMJob,
        *,
        is_storage_uri_enabled: bool,
    ) -> MessageParam:
        """The user message of a text generation.

        `is_storage_uri_enabled` keeps a `pipelex-storage://` image or document as a `url` source, for a
        backend that reads the storage itself; off, the object is loaded and sent as base64.
        """
        message: MessageParam
        content: list[TextBlockParam | ImageBlockParam | DocumentBlockParam] = []
        llm_prompt = llm_job.llm_prompt

        if user_text := llm_prompt.user_text:
            text_block_param: TextBlockParam = {
                "type": "text",
                "text": user_text,
            }
            content.append(text_block_param)
        if llm_prompt.user_images:
            prepped_user_images = await prep_prompt_images(
                prompt_images=llm_prompt.user_images,
                is_http_url_enabled=False,
                is_storage_uri_enabled=is_storage_uri_enabled,
            )
            for prepped_image in prepped_user_images:
                content.append(cls._make_image_block_param(prepped_image))
        if llm_prompt.user_documents:
            prepped_user_documents = await prep_prompt_documents(
                prompt_documents=llm_prompt.user_documents,
                is_http_url_enabled=False,
                is_storage_uri_enabled=is_storage_uri_enabled,
            )
            for prepped_document in prepped_user_documents:
                content.append(cls._make_document_block_param(prepped_document))

        message = {
            "role": "user",
            "content": content,
        }

        return message

    # This creates a MessageParam disguised as a ChatCompletionMessageParam to please instructor type checking
    @classmethod
    def openai_typed_user_message(
        cls,
        user_content_txt: str,
        *,
        prepped_user_images: list[PreparedFile] | None = None,
        prepped_user_documents: list[tuple[PreparedFile, str | None]] | None = None,
    ) -> "ChatCompletionMessageParam":
        text_block_param: TextBlockParam = {"type": "text", "text": user_content_txt}
        message: MessageParam

        content: list[TextBlockParam | ImageBlockParam | DocumentBlockParam] = []

        if prepped_user_images is not None:
            for prepped_image in prepped_user_images:
                content.append(cls._make_image_block_param(prepped_image))

        if prepped_user_documents is not None:
            for prepped_document, title in prepped_user_documents:
                content.append(cls._make_document_block_param(prepped_document, title=title))

        content.append(text_block_param)

        message = {
            "role": "user",
            "content": content,
        }

        return message  # type: ignore[return-value, valid-type] # pyright: ignore[reportReturnType]

    @classmethod
    async def make_simple_messages(
        cls,
        llm_job: LLMJob,
        *,
        is_storage_uri_enabled: bool,
    ) -> 'list["ChatCompletionMessageParam"]':
        """Makes a list of messages with a system message (if provided) and followed by a user message.

        `is_storage_uri_enabled` keeps a `pipelex-storage://` image or document as a `url` source, for a
        backend that reads the storage itself; off, the object is loaded and sent as base64.
        """
        # Deferred import: avoid pulling heavy SDK at module-load time
        from openai.types.chat import ChatCompletionSystemMessageParam  # ruff: ignore[import-outside-top-level]

        llm_prompt = llm_job.llm_prompt
        messages: list[ChatCompletionMessageParam] = []
        if system_content := llm_prompt.system_text:
            messages.append(ChatCompletionSystemMessageParam(role="system", content=system_content))

        prepped_user_images: list[PreparedFile] | None
        if llm_prompt.user_images:
            prepped_user_images = await prep_prompt_images(
                prompt_images=llm_prompt.user_images,
                is_http_url_enabled=False,
                is_storage_uri_enabled=is_storage_uri_enabled,
            )
        else:
            prepped_user_images = None

        prepped_user_documents: list[tuple[PreparedFile, str | None]] | None
        if llm_prompt.user_documents:
            prepped_docs = await prep_prompt_documents(
                prompt_documents=llm_prompt.user_documents,
                is_http_url_enabled=False,
                is_storage_uri_enabled=is_storage_uri_enabled,
            )
            prepped_user_documents = [(prepped_doc, None) for prepped_doc in prepped_docs]
        else:
            prepped_user_documents = None

        # Concatenation ####
        messages.append(
            cls.openai_typed_user_message(
                user_content_txt=llm_prompt.user_text or "",
                prepped_user_images=prepped_user_images,
                prepped_user_documents=prepped_user_documents,
            ),
        )
        return messages

    @staticmethod
    def make_nb_tokens_by_category(usage: Usage) -> NbTokensByCategoryDict:
        nb_tokens_by_category: NbTokensByCategoryDict = {
            TokenCategory.INPUT: usage.input_tokens,
            TokenCategory.OUTPUT: usage.output_tokens,
        }
        return nb_tokens_by_category

    @staticmethod
    def make_nb_tokens_by_category_from_nb(*, nb_input: int, nb_output: int) -> NbTokensByCategoryDict:
        nb_tokens_by_category: NbTokensByCategoryDict = {
            TokenCategory.INPUT: nb_input,
            TokenCategory.OUTPUT: nb_output,
        }
        return nb_tokens_by_category

    @staticmethod
    def calculate_safe_max_tokens_for_timeout(*, timeout_seconds: int) -> int:
        """Calculate max_tokens that won't trigger SDK timeout protection.

        Formula: max_tokens = timeout_seconds * 128000 / 3600
        Based on SDK heuristic: expected_time_seconds = 3600 * max_tokens / 128000
        """
        return math.floor(timeout_seconds * 128000 / 3600)
