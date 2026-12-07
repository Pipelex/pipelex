import asyncio
from collections.abc import Mapping
from functools import partial
from types import MappingProxyType
from typing import Any

from google.genai import types as genai_types
from google.genai.client import Client as GoogleGenAiClient
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex import log
from pipelex.cogt.exceptions import ImgGenGenerationError, ImgGenOutputTruncatedError, InferenceErrorCategory, SdkTypeError
from pipelex.cogt.image.generated_image import GeneratedImageRawDetails
from pipelex.cogt.image.image_size import ImageSize
from pipelex.cogt.img_gen.img_gen_gemini_mapping import ImgGenGeminiMapping
from pipelex.cogt.img_gen.img_gen_job import ImgGenJob
from pipelex.cogt.img_gen.img_gen_worker_abstract import ImgGenWorkerAbstract
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind, extract_google_metadata
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.llm.completion_stop import CompletionStopOutcome, account_blocked_error, classify_image_finish_reason
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.providers.google.google_factory import GOOGLE_SDK_ERRORS, GoogleFactory
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.image_utils import read_image_dimensions
from pipelex.tools.uri.prompt_media_budget import scoped_prompt_media_budget
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS

# What a reason Gemini gives for refusing an image says, in the words its error gives: the finish reasons that
# `classify_image_finish_reason` reads as a refusal, and the prompt feedback's block reasons, which share their words
# and their meanings. A recitation or an unsupported language is no safety filter's doing, so only the safety reasons
# name one. A reason not listed, such as `OTHER`, is named by its value alone.
_IMAGE_REFUSAL_CAUSES: Mapping[str, str] = MappingProxyType(
    {
        "SAFETY": "a safety filter flagged the content",
        "IMAGE_SAFETY": "a safety filter flagged the content",
        "PROHIBITED_CONTENT": "Gemini judged the content prohibited",
        "IMAGE_PROHIBITED_CONTENT": "Gemini judged the content prohibited",
        "BLOCKLIST": "the content holds a term from Gemini's blocklist",
        "SPII": "the content may hold sensitive personal information",
        "RECITATION": "the output may reproduce an existing source too closely",
        "IMAGE_RECITATION": "the output may reproduce an existing source too closely",
        "LANGUAGE": "the prompt's language is not one the model supports",
        "JAILBREAK": "Gemini took the prompt for a jailbreak attempt",
        "MODEL_ARMOR": "Model Armor blocked the prompt",
        "ESCALATION": "an escalation rule filtered the request",
    }
)


def _holds_image(*, response: genai_types.GenerateContentResponse) -> bool:
    """Whether the answer's first candidate holds image data, the part the worker returns as the image."""
    if not response.candidates:
        return False
    content = response.candidates[0].content
    if not content or not content.parts:
        return False
    return any(part.inline_data is not None and part.inline_data.data is not None for part in content.parts)


class GoogleImgGenWorker(ImgGenWorkerAbstract):
    """Worker for generating images using Google Gemini Image models (Nano Banana)."""

    def __init__(
        self,
        sdk_instance: Any,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
    ):
        super().__init__(inference_model=inference_model, reporting_delegate=reporting_delegate)

        if not isinstance(sdk_instance, GoogleGenAiClient):
            msg = f"Provided ImgGen sdk_instance is not of type GoogleGenAiClient: it's a '{type(sdk_instance)}'"
            raise SdkTypeError(msg)

        self.genai_client: GoogleGenAiClient = sdk_instance
        self.genai_async_client = sdk_instance.aio

        # Capture the event loop at creation time if one is running
        self._event_loop: asyncio.AbstractEventLoop | None
        try:
            self._event_loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop at creation time
            self._event_loop = None

    @override
    def teardown(self):
        """Close the async client to free resources."""
        try:
            # First, try to use the loop captured at creation time if it's still running
            if self._event_loop is not None and self._event_loop.is_running():
                # Schedule cleanup on the captured loop
                GoogleFactory.schedule_client_close(event_loop=self._event_loop, close_coroutine=self.genai_async_client.aclose())
                return

            # Otherwise, try to get the current running loop
            try:
                current_loop = asyncio.get_running_loop()
                # Schedule cleanup on the current running loop
                GoogleFactory.schedule_client_close(event_loop=current_loop, close_coroutine=self.genai_async_client.aclose())
            except RuntimeError:
                # No running event loop, we can safely use asyncio.run()
                try:
                    asyncio.run(self.genai_async_client.aclose())
                except Exception as exc:  # ruff: ignore[blind-except]
                    # Best-effort: asyncio.run() runs aclose(), whose failure surface is not enumerable; teardown must never fail.
                    log.debug("A Google async client could not be closed", fields=error_fields(exc=exc))
        except Exception as exc:  # ruff: ignore[blind-except]
            # Best-effort cleanup boundary: teardown must never fail, whatever client/event-loop close throws.
            log.debug("A Google async client could not be closed", fields=error_fields(exc=exc))

    @override
    async def _gen_image(
        self,
        img_gen_job: ImgGenJob,
    ) -> GeneratedImageRawDetails:
        """Generate a single image using Google Gemini Image API."""
        prompt_text = img_gen_job.img_gen_prompt.positive_text
        resolved = ImgGenGeminiMapping.resolve_image_config(
            ImgGenGeminiMapping.img_gen_taxonomy(self.inference_model),
            aspect_ratio=img_gen_job.job_params.aspect_ratio,
            size=img_gen_job.job_params.size,
            model_name=self.inference_model.name,
        )

        # Build image config for aspect ratio and size (image_size None = provider default)
        image_config = genai_types.ImageConfig(
            aspect_ratio=resolved.aspect_ratio,
            image_size=resolved.image_size,
        )

        # Build generation config with image output
        generation_config = genai_types.GenerateContentConfig(
            response_modalities=["Image"],
            image_config=image_config,
            # seed=img_gen_job.job_params.seed,
        )

        # Build contents: the text prompt, plus input images for image-to-image editing
        contents: genai_types.ContentListUnion
        if input_images := img_gen_job.img_gen_prompt.input_images:
            image_factories = [partial(GoogleFactory.prepare_image_part, prompt_image) for prompt_image in input_images]
            # The input images of this one request share one budget, opened afresh for each request of a list
            with scoped_prompt_media_budget():
                image_parts = await gather_bounded(image_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
            parts = [genai_types.Part.from_text(text=prompt_text), *image_parts]
            contents = genai_types.Content(parts=parts, role="user")
        else:
            contents = prompt_text

        # Generate content using async client
        try:
            response = await self.genai_async_client.models.generate_content(
                model=self.inference_model.model_id,
                contents=contents,
                config=generation_config,
            )
        except GOOGLE_SDK_ERRORS as exc:
            metadata = extract_google_metadata(exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.IMG_GEN)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.IMG_GEN,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from exc

        usage_metadata: genai_types.GenerateContentResponseUsageMetadata | None = response.usage_metadata
        if not usage_metadata:
            log.warning("Google returned no usage metadata")

        if usage_metadata and (img_gen_tokens_usage := img_gen_job.job_report.img_gen_tokens_usage):
            request_tokens = GoogleFactory.extract_token_usage(usage_metadata)
            for token_category, nb_tokens in request_tokens.items():
                img_gen_tokens_usage.nb_tokens_by_category[token_category] = (
                    img_gen_tokens_usage.nb_tokens_by_category.get(token_category, 0) + nb_tokens
                )

        # Read before the image, so a prompt or an image a filter blocked, or an answer cut before its image, is
        # reported for what stopped it, not as an empty answer
        self._check_stop(response=response)

        # Extract image from response
        if not response.candidates:
            msg = f"No candidates returned from model: {self.inference_model.desc}"
            raise ImgGenGenerationError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="Google returned no image candidates — try rephrasing the prompt or using a different model",
                ),
                provider_metadata=None,
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        candidate = response.candidates[0]
        if not candidate.content or not candidate.content.parts:
            msg = f"No content parts in response from model: {self.inference_model.desc}"
            raise ImgGenGenerationError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="Google returned an empty response — try rephrasing the prompt or using a different model",
                ),
                provider_metadata=None,
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        # Look for image data in response parts
        for part in candidate.content.parts:
            if part.inline_data is not None:
                image_bytes = part.inline_data.data
                if image_bytes is None:
                    continue
                mime_type = part.inline_data.mime_type
                if not mime_type:
                    msg = "No mime type returned from Google"
                    raise ImgGenGenerationError(
                        msg,
                        error_category=InferenceErrorCategory.UNKNOWN,
                        user_action=UserAction(
                            kind=UserActionKind.CHANGE_MODEL,
                            detail="Google returned image data without a mime type — try a different model",
                        ),
                        provider_metadata=None,
                    ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)
                return GeneratedImageRawDetails(
                    actual_bytes=image_bytes,
                    size=self._returned_image_size(image_bytes=image_bytes),
                    mime_type=mime_type,
                )

        msg = f"No image data in response from model: {self.inference_model.desc}"
        raise ImgGenGenerationError(
            msg,
            error_category=InferenceErrorCategory.CONTENT,
            user_action=UserAction(
                kind=UserActionKind.CHANGE_INPUT,
                detail="Google returned no image data — try rephrasing the prompt or using a different model",
            ),
            provider_metadata=None,
        ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

    def _returned_image_size(self, *, image_bytes: bytes) -> ImageSize:
        """The size of the image Gemini returned, read from its bytes: it can differ from the grid cell the request named.

        Raises:
            ImgGenGenerationError: When the returned bytes are not an image that can be read.
        """
        try:
            width, height = read_image_dimensions(image_bytes=image_bytes)
        except OSError as exc:
            msg = f"The image returned by model '{self.inference_model.name}' could not be decoded"
            raise ImgGenGenerationError(
                msg,
                error_category=InferenceErrorCategory.UNKNOWN,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_MODEL,
                    detail="Google returned image data that is not a readable image — try again or use a different model",
                ),
                provider_metadata=None,
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID) from exc
        return ImageSize(width=width, height=height)

    def _check_stop(self, *, response: genai_types.GenerateContentResponse) -> None:
        """Raise when Gemini says it refused the image, or cut its answer before the image, before the worker looks for one.

        Gemini answers a blocked image request with a success all the same: a candidate whose finish reason names the
        filter that stopped it (`IMAGE_SAFETY`, `IMAGE_PROHIBITED_CONTENT`, `SAFETY` and their kin), and no image, or,
        for a prompt blocked before the model wrote anything, no candidate at all and a block reason in the prompt
        feedback, which is a refusal whatever its value, as the text workers read it. The finish reason reads from
        Gemini's vocabulary (see `pipelex.cogt.llm.completion_stop`), so an image refused on policy grounds is
        `model.content_refused`, the caller's input to revise, rather than an empty answer. The message names the
        reason Gemini gave and what it says, so a recitation or an unsupported language is never called a safety
        filter's block. A finish reason saying the model's output token limit cut the answer (`MAX_TOKENS`) is
        `model.output_truncated` when the candidate holds no image, the cause the answer states rather than an empty
        answer, while an image the model finished before the limit is whole, and returned. Any other finish reason
        leaves the answer to the checks that read what it holds.

        Raises:
            ImgGenGenerationError: With `model.content_refused`, when a finish reason or a block reason says the request
                was refused, or with `provider.credential_refused`, when the finish reason says the provider limited or
                disabled the account.
            ImgGenOutputTruncatedError: When the finish reason says the output token limit cut the answer, which holds
                no image.
        """
        model_handle = self.inference_model.name
        stop_signal = GoogleFactory.read_stop_signal(response=response)
        refusal_reason: str
        what_happened: str
        if stop_signal.finish_reason is not None:
            stop_outcome = classify_image_finish_reason(finish_reason=stop_signal.finish_reason, model_handle=model_handle)
            if stop_outcome.is_truncated and not _holds_image(response=response):
                raise ImgGenOutputTruncatedError(model_handle=model_handle, stop_reason=stop_signal.finish_reason)
            if stop_outcome == CompletionStopOutcome.ACCOUNT_BLOCKED:
                raise account_blocked_error(error_type=ImgGenGenerationError, model_handle=model_handle, stop_reason=stop_signal.finish_reason)
            if not stop_outcome.is_refused:
                return
            refusal_reason = stop_signal.finish_reason
            what_happened = f"The model '{model_handle}' stopped before it generated the image (finish reason '{refusal_reason}')"
        elif stop_signal.block_reason is not None:
            # A prompt blocked before the model answered is a refusal whatever its reason, which the error names
            refusal_reason = stop_signal.block_reason
            what_happened = f"Gemini blocked the prompt before the model '{model_handle}' generated the image (block reason '{refusal_reason}')"
        else:
            return
        cause = _IMAGE_REFUSAL_CAUSES.get(refusal_reason.upper())
        next_step = "Revise the image prompt or its input images."
        msg = f"{what_happened}: {cause}. {next_step}" if cause else f"{what_happened}. {next_step}"
        raise (
            ImgGenGenerationError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                user_action=UserAction(kind=UserActionKind.CHANGE_INPUT, detail=next_step),
                provider_metadata=None,
            )
            .with_error_code(CoreCode.MODEL_CONTENT_REFUSED)
            .with_params(model=model_handle)
        )

    @override
    async def _gen_image_list(
        self,
        img_gen_job: ImgGenJob,
        *,
        nb_images: int,
    ) -> list[GeneratedImageRawDetails]:
        """Generate multiple images by calling _gen_image multiple times.

        Google Gemini Image API does not support generating multiple images in a single call,
        so we generate them sequentially.
        """
        generated_images: list[GeneratedImageRawDetails] = []
        # TODO: async gen images in parallel
        for _ in range(nb_images):
            image = await self._gen_image(img_gen_job=img_gen_job)
            generated_images.append(image)
        return generated_images
