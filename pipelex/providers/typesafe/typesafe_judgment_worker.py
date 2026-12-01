import asyncio
from functools import partial
from typing import TYPE_CHECKING

from typesafe_sdk import AsyncTypeSafeClient, SystemOneResponse, TypeSafeError
from typing_extensions import override

from pipelex import log
from pipelex.cogt.exceptions import JudgmentCapabilityError
from pipelex.cogt.image.prompt_image import PromptImage, PromptImageBase64
from pipelex.cogt.image.prompt_image_utils import load_prompt_image_bytes
from pipelex.cogt.inference.error_classification import extract_typesafe_metadata
from pipelex.cogt.inference.error_classify import InferenceErrorFamily
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.judgment.judgment_job import JudgmentJob
from pipelex.cogt.judgment.judgment_models import JudgmentOutcome
from pipelex.cogt.judgment.judgment_worker_abstract import JudgmentWorkerAbstract
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.providers.typesafe.typesafe_error_classification import classify_typesafe_error
from pipelex.providers.typesafe.typesafe_translation import (
    TYPESAFE_IMAGE_MAX_BYTES,
    TYPESAFE_PAYLOAD_MAX_BYTES,
    TypesafeImageFile,
    from_typesafe_response,
    to_typesafe_evidence,
    to_typesafe_questions,
    typesafe_image_too_heavy,
    typesafe_image_undecodable,
)
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.system.telemetry.otel_constants import GenAISpanAttr
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.exceptions import RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class TypesafeJudgmentWorker(JudgmentWorkerAbstract):
    """Serves the judgment family from TypeSafe's System One endpoint.

    One request carries the whole job, which is the reason the family's contract is batch-shaped:
    three questions over one state cost 506 input tokens together against 1138 apart, and answered
    in 0.27 s against 0.66 s. The state is paid for once, so a caller that asks everything it wants
    to know in one job is rewarded for it. The state is the job's rendered prompt, sent as a string:
    the campaign's spike found a JSON object state and the same object as a string answered alike.
    The prompt's images go out as assets the state references, with the danger-zone header TypeSafe
    requires for them, and an image Jev does not read is refused before the request, naming the limit.
    This backend never refuses a question, so it returns an answer for every one.
    """

    def __init__(
        self,
        *,
        sdk_instance: AsyncTypeSafeClient,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
    ) -> None:
        JudgmentWorkerAbstract.__init__(self, inference_model=inference_model, reporting_delegate=reporting_delegate)
        self._typesafe_client = sdk_instance

    @override
    async def _judge(
        self,
        judgment_job: JudgmentJob,
    ) -> dict[str, JudgmentOutcome]:
        judgment_prompt = judgment_job.prompt
        if judgment_prompt.documents:
            # System One takes images and no document, so a request built from this job would drop the
            # documents and the verdict would be given over less than was asked. The kit's spec says the
            # model reads text and images, which refuses documents before this; a spec that claims more is
            # refused here rather than believed.
            msg = (
                f"TypeSafe judges text and images and takes no document, and this judgment's prompt presents "
                f"{len(judgment_prompt.documents)} for model '{self.inference_model.name}': its spec must not declare that it reads documents."
            )
            raise JudgmentCapabilityError(msg).with_error_code(PipelexErrorCode.CONFIG_INVALID)
        typesafe_questions = to_typesafe_questions(questions=judgment_job.questions)
        image_files = await _load_image_files(prompt_images=judgment_prompt.images)
        # Decoding the images to check them is CPU work, kept off the event loop.
        evidence = await asyncio.to_thread(
            to_typesafe_evidence,
            text=judgment_prompt.text,
            questions=typesafe_questions,
            images=image_files,
            model_name=self.inference_model.name,
        )
        try:
            if evidence.assets:
                # The SDK sends a request with assets as multipart/form-data, the JSON body first and each image
                # as a part of its own, which is the form TypeSafe recommends for images.
                response = await self._typesafe_client.system_one(  # pyright: ignore[reportUnknownMemberType]
                    evidence.state,
                    typesafe_questions,
                    model=self.inference_model.model_id,
                    assets=evidence.to_typesafe_assets(),
                    extra_headers=evidence.headers,
                )
            else:
                # The SDK types its state as a recursive JSON alias that pyright cannot resolve to the end.
                response = await self._typesafe_client.system_one(  # pyright: ignore[reportUnknownMemberType]
                    evidence.state,
                    typesafe_questions,
                    model=self.inference_model.model_id,
                )
        except TypeSafeError as sdk_exc:
            # The whole vendor family in one arm, on purpose. ``TypeSafeError`` is the SDK's base
            # class: its API subclasses carry a status and a body, and the bare class is the SDK
            # refusing a request it would not send. Both are failures of this call and both are
            # classified from the metadata, which is where the difference is read.
            metadata = extract_typesafe_metadata(sdk_exc)
            classification = classify_typesafe_error(metadata)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.JUDGMENT,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from sdk_exc

        self._log_request_id(response=response)
        self._warn_if_another_model_answered(response=response)
        self._record_usage(judgment_job=judgment_job, response=response)
        answers = from_typesafe_response(questions=judgment_job.questions, response=response)
        return dict(answers)

    def _log_request_id(self, *, response: SystemOneResponse) -> None:
        """Trace the provider's own request id, which it returns on success as well as on failure.

        The read has to be guarded, and this is the trap the spike walked into first: on a response
        ``request_id`` is a property that **raises** when the header was absent rather than
        returning ``None``. On an error object the same attribute is a plain ``str | None``, which
        is why the error path reads it without any of this.
        """
        try:
            request_id = response.request_id
        except TypeSafeError:
            return
        log.debug(f"TypeSafe judgment answered by '{response.model}' (request_id={request_id})")

    def _warn_if_another_model_answered(self, *, response: SystemOneResponse) -> None:
        """Say so when the API answered under a model other than the one the deck pinned.

        The deck names a versioned model precisely so that a threshold keeps meaning what it meant
        when the method was written, and this API reports which model actually answered. The spike
        saw it echo the pinned id back unchanged, so a mismatch means the pin was not honoured —
        worth a warning on the run, not worth failing a call that did answer.
        """
        if response.model != self.inference_model.model_id:
            log.warning(
                "A judgment was answered by another model than the pinned one",
                fields={
                    "model_handle": self.inference_model.name,
                    "backend_name": self.inference_model.backend_name,
                    "sdk": self.inference_model.sdk,
                    # The model keys mean what they mean on the generation span: the provider's id the deck pins, asked and serving
                    GenAISpanAttr.REQUEST_MODEL: self.inference_model.model_id,
                    GenAISpanAttr.RESPONSE_MODEL: self.inference_model.model_id,
                    "answered_model_id": response.model,
                },
            )

    def _record_usage(self, *, judgment_job: JudgmentJob, response: SystemOneResponse) -> None:
        """Record the real token counts this call was billed for.

        Usage is reported per *request*, never per question, and both fields are optional in the
        SDK's model even though the live API has always filled them. An absent field records no
        tokens for that category rather than a guess — the family's rule for a backend that does
        not report what it read.
        """
        judgment_tokens_usage = judgment_job.job_report.judgment_tokens_usage
        if judgment_tokens_usage is None:
            return
        nb_tokens_by_category: NbTokensByCategoryDict = {}
        if response.usage.input_tokens is not None:
            nb_tokens_by_category[TokenCategory.INPUT] = response.usage.input_tokens
        if response.usage.output_tokens is not None:
            nb_tokens_by_category[TokenCategory.OUTPUT] = response.usage.output_tokens
        judgment_tokens_usage.nb_tokens_by_category = nb_tokens_by_category


async def _load_image_files(*, prompt_images: list[PromptImage]) -> list[TypesafeImageFile]:
    """Load a prompt's images for the request, holding at most one image past a request's worth of them.

    Each file is read under the per-image limit, so one past it is refused by its size rather than read whole.
    The images are read a few at a time, as many as the request's remaining budget could still hold at the
    per-image limit, and reading stops once their bytes pass what the translation lets the images weigh: the
    ones read by then already make a request it refuses, so the rest are never read.
    """
    image_files: list[TypesafeImageFile] = []
    nb_bytes_read = 0
    next_index = 0
    while next_index < len(prompt_images) and nb_bytes_read <= TYPESAFE_PAYLOAD_MAX_BYTES:
        remaining_bytes = TYPESAFE_PAYLOAD_MAX_BYTES - nb_bytes_read
        chunk_size = min(MAX_CONCURRENT_URI_READS, max(1, -(-remaining_bytes // TYPESAFE_IMAGE_MAX_BYTES)))
        load_factories: list[Callable[[], Awaitable[TypesafeImageFile]]] = [
            partial(_load_image_file, image_number=image_number, prompt_image=prompt_images[image_number - 1])
            for image_number in range(next_index + 1, min(next_index + chunk_size, len(prompt_images)) + 1)
        ]
        next_index += len(load_factories)
        for image_file in await gather_bounded(load_factories, max_concurrency=MAX_CONCURRENT_URI_READS):
            image_files.append(image_file)
            nb_bytes_read += len(image_file.data)
    return image_files


async def _load_image_file(*, image_number: int, prompt_image: PromptImage) -> TypesafeImageFile:
    """Load the n-th image of a prompt under the per-image limit, refusing it in this backend's terms when it cannot be.

    A file past the limit is refused as the translation refuses an image read whole past it, naming the image by
    its token. A fetch the runtime's own cap stopped, below this one, keeps its refusal, whose advice is the cap's.
    """
    input_name = prompt_image.input_name
    if isinstance(prompt_image, PromptImageBase64):
        # Base64 that does not decode is a file that cannot be read. The decoder refuses bad padding with a
        # `binascii.Error` and a character outside ASCII with a plain `ValueError`, of which the first is a kind.
        try:
            return TypesafeImageFile(data=prompt_image.get_decoded_bytes(), input_name=input_name)
        except ValueError as exc:
            raise typesafe_image_undecodable(image_number=image_number, input_name=input_name) from exc
    try:
        image_bytes = await load_prompt_image_bytes(prompt_image=prompt_image, max_bytes=TYPESAFE_IMAGE_MAX_BYTES)
    except UriContentTooLargeError as exc:
        raise typesafe_image_too_heavy(image_number=image_number, input_name=input_name, size=exc.size) from exc
    except RemoteFileTooLargeError as exc:
        if exc.bound != RemoteFileSizeBound.DECODED or exc.limit != TYPESAFE_IMAGE_MAX_BYTES:
            raise
        raise typesafe_image_too_heavy(image_number=image_number, input_name=input_name, size=exc.size) from exc
    return TypesafeImageFile(data=image_bytes, input_name=input_name)
