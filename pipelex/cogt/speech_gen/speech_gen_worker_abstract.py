from abc import abstractmethod

from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from typing_extensions import override

from pipelex.cogt.exceptions import CogtError, SpeechGenJobFailureError
from pipelex.cogt.inference.inference_call_summary import InferenceCallSummary, InferenceOperation
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.inference.inference_span import InferenceSpanScope, start_inference_span
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJob
from pipelex.cogt.speech_gen.speech_gen_models import GeneratedSpeech, SpeechGenResult
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.usage_cost import record_unit_priced_usage
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.system.job_metadata import UnitJobId


class SpeechGenWorkerAbstract(InferenceWorkerAbstract):
    """The speech generation worker contract: one template method, `gen_speech`, around one hook, `_gen_speech`.

    The hook calls the provider and returns the audio with the characters the provider billed, and the base records
    those characters as the call's usage. Generating speech is treated as generating an image is: a call that failed
    after its request was sent may have produced, and billed, its audio, so the worker raises
    `SpeechGenJobFailureError`, whose code with no cause is `provider.outcome_unknown`, and the call is never repeated
    blindly. Audio the hook cannot build from the provider's answer, such as an empty body, fails the call as
    ``provider.response_invalid``.
    """

    def __init__(
        self,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
    ):
        InferenceWorkerAbstract.__init__(self, reporting_delegate=reporting_delegate)
        self.inference_model = inference_model

    @property
    @override
    def desc(self) -> str:
        return f"Speech generation using {self.inference_model.desc}"

    def _call_summary(self, *, speech_gen_job: SpeechGenJob) -> InferenceCallSummary:
        """The event the call ends with, its model and its usage read off the worker and the job it reports when it ends."""
        return InferenceCallSummary(
            operation=InferenceOperation.SPEECH_GEN,
            model_handle=self.inference_model.name,
            read_inference_model=lambda: self.inference_model,
            read_tokens_usage=lambda: speech_gen_job.job_report.speech_gen_tokens_usage,
        )

    def _inference_span_scope(self, *, speech_gen_job: SpeechGenJob, call_summary: InferenceCallSummary) -> InferenceSpanScope:
        """The block the call runs in under its generation span, which ends the span with the call's usage and outcome."""
        return InferenceSpanScope(
            span=start_inference_span(
                job_metadata=speech_gen_job.job_metadata,
                operation=InferenceOperation.SPEECH_GEN,
                inference_model=self.inference_model,
                request_model=self.inference_model.model_id,
                output_type=InferenceOutputType.AUDIO,
            ),
            call_summary=call_summary.ends_here(),
            read_tokens_usage=lambda: speech_gen_job.job_report.speech_gen_tokens_usage,
            read_response_model=lambda: self.inference_model.model_id,
        )

    async def gen_speech(
        self,
        speech_gen_job: SpeechGenJob,
    ) -> GeneratedSpeech:
        """Speak the job's text, and return the audio the provider wrote."""
        # The call ends with its summary event whichever way it ends
        with self._call_summary(speech_gen_job=speech_gen_job) as call_summary:
            speech_gen_job.validate_before_execution()
            speech_gen_job.job_metadata.unit_job_id = UnitJobId.SPEECH_GEN_SPEAK
            speech_gen_job.speech_gen_job_before_start(inference_model=self.inference_model)

            # Under the call's generation span, which the summary event names as it ends
            with self._inference_span_scope(speech_gen_job=speech_gen_job, call_summary=call_summary):
                try:
                    try:
                        result = await self._gen_speech(speech_gen_job=speech_gen_job)
                    except ValidationError as exc:
                        msg = f"The speech generation model '{self.inference_model.name}' answered with audio that cannot be used."
                        raise SpeechGenJobFailureError(msg).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID) from exc
                    if tokens_usage := speech_gen_job.job_report.speech_gen_tokens_usage:
                        record_unit_priced_usage(tokens_usage=tokens_usage, pricing_unit=PricingUnit.CHARACTER, nb_units=result.billed_characters)
                except CogtError as exc:
                    exc.fill_model_and_provider(model_handle=self.inference_model.name, backend_name=self.inference_model.backend_name)
                    raise
                finally:
                    # Completion and reporting belong on every way out; a failure records whatever usage the worker
                    # recorded before it, and one that never reached the provider reports as the zero-cost attempt it was.
                    speech_gen_job.speech_gen_job_after_complete()
                    if self.reporting_delegate:
                        self.reporting_delegate.report_inference_job(inference_job=speech_gen_job)

        return result.speech

    @abstractmethod
    async def _gen_speech(
        self,
        speech_gen_job: SpeechGenJob,
    ) -> SpeechGenResult:
        """Call the provider and return the audio with the characters it billed.

        A hook that refuses an answer the provider billed, or that cannot build the audio from it, records the billed
        characters first, with `record_unit_priced_usage` on the job's usage, so the failed call is still priced.
        """
