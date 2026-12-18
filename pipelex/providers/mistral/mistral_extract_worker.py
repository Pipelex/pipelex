from typing import Any

import httpx2
from mistralai.client import Mistral
from mistralai.client.errors import MistralError
from mistralai.client.models import DocumentURLChunkTypedDict, ImageURLChunkTypedDict
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.cogt.exceptions import CogtError, ExtractCapabilityError, InferenceErrorCategory, SdkTypeError
from pipelex.cogt.extract.exceptions import ExtractInputError
from pipelex.cogt.extract.extract_job import ExtractJob
from pipelex.cogt.extract.extract_job_components import ExtractJobParams
from pipelex.cogt.extract.extract_output import ExtractOutput
from pipelex.cogt.extract.extract_worker_abstract import ExtractWorkerAbstract
from pipelex.cogt.inference.error_classification import ProviderErrorMetadata, UserAction, UserActionKind, extract_mistral_metadata
from pipelex.cogt.inference.error_classify import ClassificationResult, InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.plugins.backend_extras_factory import BackendExtrasFactory
from pipelex.providers.mistral.mistral_factory import MistralFactory
from pipelex.reporting.reporting_protocol import ReportingProtocol


class MistralExtractWorker(ExtractWorkerAbstract):
    def __init__(
        self,
        sdk_instance: Any,
        extra_config: dict[str, Any],
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
        extras_factory: BackendExtrasFactory | None = None,
    ):
        super().__init__(
            extra_config=extra_config,
            inference_model=inference_model,
            reporting_delegate=reporting_delegate,
        )
        self.extras_factory = extras_factory

        if not isinstance(sdk_instance, Mistral):
            msg = f"Provided OCR sdk_instance for {self.__class__.__name__} is not of type Mistral: it's a '{type(sdk_instance)}'"
            raise SdkTypeError(msg)

        self.mistral_client: Mistral = sdk_instance

    @override
    async def _extract_pages(
        self,
        extract_job: ExtractJob,
    ) -> ExtractOutput:
        # TODO: report usage
        # Refused before either path starts, so a document is never uploaded for a request that cannot be served.
        if extract_job.job_params.should_caption_images:
            msg = "Captioning is not implemented for Mistral OCR."
            raise ExtractCapabilityError(msg)

        # Asked once per job, and sent with every call the job makes: the document's upload and signed URL as well as the OCR request
        http_headers = MistralFactory.make_request_headers(
            extras_factory=self.extras_factory,
            inference_model=self.inference_model,
            inference_job=extract_job,
            output_desc=InferenceOutputType.PAGES,
        )
        if image_uri := extract_job.extract_input.image_uri:
            extract_output = await self._extract_page_from_image(
                image_uri=image_uri,
                extract_job_params=extract_job.job_params,
                http_headers=http_headers,
            )

        elif document_uri := extract_job.extract_input.document_uri:
            extract_output = await self._extract_pages_from_document(
                document_uri=document_uri,
                mime_type=extract_job.extract_input.mime_type,
                extract_job_params=extract_job.job_params,
                http_headers=http_headers,
            )
        else:
            msg = "No image nor document URI provided in ExtractJob"
            raise ExtractInputError(msg)
        return extract_output

    async def _extract_page_from_image(
        self,
        *,
        image_uri: str,
        extract_job_params: ExtractJobParams,
        http_headers: dict[str, str] | None,
    ) -> ExtractOutput:
        document = await MistralFactory.make_mistral_image_url_chunk_from_uri(uri=image_uri)
        return await self._ocr(document=document, extract_job_params=extract_job_params, http_headers=http_headers)

    async def _extract_pages_from_document(
        self,
        document_uri: str,
        *,
        mime_type: str | None = None,
        extract_job_params: ExtractJobParams,
        http_headers: dict[str, str] | None,
    ) -> ExtractOutput:
        # A local document is uploaded and signed before OCR: the upload and the signed-URL calls fail as the OCR request does,
        # save for a missing route, which names no model
        try:
            document = await MistralFactory.make_mistral_document_url_chunk_from_uri(
                mistral_client=self.mistral_client,
                uri=document_uri,
                mime_type=mime_type,
                http_headers=http_headers,
            )
        except (MistralError, httpx2.TransportError) as sdk_exc:
            raise self._classified_file_route_error(sdk_exc=sdk_exc) from sdk_exc
        return await self._ocr(document=document, extract_job_params=extract_job_params, http_headers=http_headers)

    async def _ocr(
        self,
        *,
        document: ImageURLChunkTypedDict | DocumentURLChunkTypedDict,
        extract_job_params: ExtractJobParams,
        http_headers: dict[str, str] | None,
    ) -> ExtractOutput:
        """Run Mistral OCR on an image or a document, with the same image options for both.

        OCR finds figures inside an image as well as inside a document, and returns each without its
        pixels unless `include_image_base64` is set, so both requests ask for them.
        """
        # max_nb_images: None=unlimited, 0=no images, N=limit to N images
        image_limit: int | None = extract_job_params.max_nb_images
        image_min_size: int | None = extract_job_params.image_min_size if image_limit != 0 else None

        # include_image_base64 specifies return format; image_limit=0 means no images extracted
        include_image_base64 = True
        try:
            extract_response = await self.mistral_client.ocr.process_async(
                model=self.inference_model.model_id,
                document=document,
                include_image_base64=include_image_base64,
                image_limit=image_limit,
                image_min_size=image_min_size,
                http_headers=http_headers,
            )
        except (MistralError, httpx2.TransportError) as sdk_exc:
            raise self._classified_error(sdk_exc=sdk_exc) from sdk_exc

        return await MistralFactory.make_extract_output_from_mistral_response(
            mistral_extract_response=extract_response,
        )

    def _classified_file_route_error(self, *, sdk_exc: MistralError | httpx2.TransportError) -> CogtError:
        """The pipelex error a failed upload or signed URL raises, classified as an extract failure.

        Neither call names the OCR model, so a 404 on them is not the model-not-found it reads as on the OCR request:
        the server the backend points at has no Mistral file route where the SDK looked (`/v1/files`), which is a
        misconfigured endpoint, or a gateway that does not forward file uploads, rather than a model to change.
        """
        metadata = extract_mistral_metadata(sdk_exc)
        classification = classify_inference_error(metadata, family=InferenceErrorFamily.EXTRACT)
        if not classification.is_model_not_found:
            return self._rendered_error(metadata=metadata, classification=classification)
        route_classification = ClassificationResult(
            category=InferenceErrorCategory.CONFIGURATION,
            user_action_kind=UserActionKind.CONTACT_SUPPORT,
            error_code=CoreCode.RUNTIME_MISCONFIGURED,
        )
        failure = self._rendered_error(metadata=metadata, classification=route_classification)
        failure.user_action = UserAction(
            kind=UserActionKind.CONTACT_SUPPORT,
            detail=(
                "The server the Mistral backend points at has no file route (`/v1/files`), which OCR of a local document "
                "uploads to — check the backend's endpoint, or that the gateway it names forwards file uploads."
            ),
        )
        return failure

    def _classified_error(self, *, sdk_exc: MistralError | httpx2.TransportError) -> CogtError:
        """The pipelex error a failed call to the Mistral API raises, classified as an extract failure."""
        metadata = extract_mistral_metadata(sdk_exc)
        classification = classify_inference_error(metadata, family=InferenceErrorFamily.EXTRACT)
        return self._rendered_error(metadata=metadata, classification=classification)

    def _rendered_error(self, *, metadata: ProviderErrorMetadata, classification: ClassificationResult) -> CogtError:
        return render_inference_error(
            metadata=metadata,
            classification=classification,
            family=InferenceErrorFamily.EXTRACT,
            model_desc=self.inference_model.desc,
            model_handle=self.inference_model.name,
        )
