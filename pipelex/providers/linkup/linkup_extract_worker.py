from typing import Any

from linkup import (
    LinkupAuthenticationError,
    LinkupClient,
    LinkupFailedFetchError,
    LinkupFetchResponse,
    LinkupFetchResponseTooLargeError,
    LinkupFetchUrlIsFileError,
    LinkupInsufficientCreditError,
    LinkupInvalidRequestError,
    LinkupNoResultError,
    LinkupTimeoutError,
    LinkupTooManyRequestsError,
    LinkupUnknownError,
)
from pydantic import ValidationError
from typing_extensions import override

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.extract.extract_job import ExtractJob
from pipelex.cogt.extract.extract_output import ExtractedImageFromPage, ExtractOutput, Page
from pipelex.cogt.extract.extract_worker_abstract import ExtractWorkerAbstract
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind, extract_linkup_metadata
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.usage_cost import record_unit_priced_usage
from pipelex.providers.linkup.linkup_exceptions import LinkupExtractResponseError
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input


class LinkupExtractWorker(ExtractWorkerAbstract):
    def __init__(
        self,
        extra_config: dict[str, Any],
        inference_model: InferenceModelSpec,
        api_key: str,
        reporting_delegate: ReportingProtocol | None = None,
    ) -> None:
        ExtractWorkerAbstract.__init__(
            self,
            extra_config=extra_config,
            inference_model=inference_model,
            reporting_delegate=reporting_delegate,
        )
        self._linkup_client = LinkupClient(api_key=api_key)

    def _record_request(self, *, extract_job: ExtractJob) -> None:
        """Linkup bills by the request, which the usage records as one request priced at the model's rate."""
        if extract_tokens_usage := extract_job.job_report.extract_tokens_usage:
            record_unit_priced_usage(tokens_usage=extract_tokens_usage, pricing_unit=PricingUnit.REQUEST, nb_units=1)

    @override
    async def _extract_pages(
        self,
        extract_job: ExtractJob,
    ) -> ExtractOutput:
        document_uri = extract_job.extract_input.document_uri
        if not document_uri:
            msg = "LinkupExtractWorker requires a document_uri (web URL) in ExtractInput"
            raise ValueError(msg)

        job_params = extract_job.job_params
        extract_images = job_params.max_nb_images is None or job_params.max_nb_images > 0

        try:
            response: LinkupFetchResponse = await self._linkup_client.async_fetch(
                url=document_uri,
                render_js=job_params.render_js,
                include_raw_html=job_params.include_raw_html,
                extract_images=extract_images,
            )
        except (
            LinkupAuthenticationError,
            LinkupInsufficientCreditError,
            LinkupTooManyRequestsError,
            LinkupTimeoutError,
            LinkupInvalidRequestError,
            LinkupFetchResponseTooLargeError,
            LinkupFetchUrlIsFileError,
            LinkupFailedFetchError,
            LinkupNoResultError,
            LinkupUnknownError,
        ) as sdk_exc:
            metadata = extract_linkup_metadata(sdk_exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.EXTRACT)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.EXTRACT,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from sdk_exc
        except ValidationError as validation_error:
            # The SDK read an answer without the fields its response type requires, on a request Linkup served and billed
            self._record_request(extract_job=extract_job)
            reason = format_validation_error_without_input(validation_error=validation_error, validated_type=LinkupFetchResponse)
            msg = f"Linkup fetch returned a malformed response: {reason}"
            raise LinkupExtractResponseError(
                msg,
                error_category=InferenceErrorCategory.UNKNOWN,
                user_action=UserAction(kind=UserActionKind.CHANGE_MODEL, detail="Linkup returned a malformed fetch response — try a different model"),
                provider_metadata=None,
            ) from validation_error

        self._record_request(extract_job=extract_job)

        max_images = job_params.max_nb_images
        extracted_images: list[ExtractedImageFromPage] = []
        if response.images:
            for image in response.images:
                if max_images is not None and len(extracted_images) >= max_images:
                    break
                extracted_images.append(
                    ExtractedImageFromPage(
                        size=None,
                        actual_url=image.url,
                        mime_type=None,
                        caption=image.alt or None,
                    )
                )

        page = Page(
            text=response.markdown,
            raw_html=response.raw_html,
            extracted_images=extracted_images,
        )

        return ExtractOutput(pages={0: page})
