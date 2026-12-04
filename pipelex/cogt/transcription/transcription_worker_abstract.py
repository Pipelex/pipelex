import math
from abc import abstractmethod

from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from typing_extensions import override

from pipelex.cogt.exceptions import CogtError, TranscriptionJobFailureError, TranscriptionSpeakerMissingError
from pipelex.cogt.inference.inference_call_summary import InferenceCallSummary, InferenceOperation
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.inference.inference_span import InferenceSpanScope, start_inference_span
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.transcription.transcription_job import TranscriptionJob
from pipelex.cogt.transcription.transcription_models import TranscriptionResult
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.usage_cost import record_unit_priced_usage
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.system.job_metadata import UnitJobId


class TranscriptionWorkerAbstract(InferenceWorkerAbstract):
    """The transcription worker contract: one template method, `transcribe`, around one hook, `_transcribe`.

    The hook calls the provider and returns the transcript with the seconds the provider billed. The base around it
    records those seconds as the call's usage, rounded up to a whole second, before any of its own checks can refuse the
    answer, so a billed call the base refuses is still priced; fills the transcript's `language` and `duration_seconds` from the step and
    the recording when the model gives neither, as the MTHDS standard says; and, when the step asks for speakers, fails
    the call on the first segment the model left without one rather than inventing it. A transcript the hook cannot
    build from the provider's answer, which the standard's `Transcript` refuses, fails the call as
    ``provider.response_invalid``. A transcription is idempotent, so a failed call may be repeated.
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
        return f"Transcription using {self.inference_model.desc}"

    def _call_summary(self, *, transcription_job: TranscriptionJob) -> InferenceCallSummary:
        """The event the call ends with, its model and its usage read off the worker and the job it reports when it ends."""
        return InferenceCallSummary(
            operation=InferenceOperation.TRANSCRIPTION,
            model_handle=self.inference_model.name,
            read_inference_model=lambda: self.inference_model,
            read_tokens_usage=lambda: transcription_job.job_report.transcription_tokens_usage,
        )

    def _inference_span_scope(self, *, transcription_job: TranscriptionJob, call_summary: InferenceCallSummary) -> InferenceSpanScope:
        """The block the call runs in under its generation span, which ends the span with the call's usage and outcome."""
        return InferenceSpanScope(
            span=start_inference_span(
                job_metadata=transcription_job.job_metadata,
                operation=InferenceOperation.TRANSCRIPTION,
                inference_model=self.inference_model,
                request_model=self.inference_model.model_id,
                output_type=InferenceOutputType.OBJECT,
            ),
            call_summary=call_summary.ends_here(),
            read_tokens_usage=lambda: transcription_job.job_report.transcription_tokens_usage,
            read_response_model=lambda: self.inference_model.model_id,
        )

    async def transcribe(
        self,
        transcription_job: TranscriptionJob,
    ) -> TranscriptContent:
        """Transcribe the job's recording into the MTHDS standard's `Transcript`.

        Raises:
            TranscriptionSpeakerMissingError: The step asks for speakers and a segment names none.
        """
        # The call ends with its summary event whichever way it ends, a refusal by the checks included
        with self._call_summary(transcription_job=transcription_job) as call_summary:
            transcription_job.validate_before_execution()
            transcription_job.job_metadata.unit_job_id = UnitJobId.TRANSCRIPTION_TRANSCRIBE
            transcription_job.transcription_job_before_start(inference_model=self.inference_model)

            # Under the call's generation span, which the summary event names as it ends
            with self._inference_span_scope(transcription_job=transcription_job, call_summary=call_summary):
                try:
                    try:
                        result = await self._transcribe(transcription_job=transcription_job)
                    except ValidationError as exc:
                        msg = f"The transcription model '{self.inference_model.name}' answered with a transcript that does not hold together."
                        raise TranscriptionJobFailureError(msg).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID) from exc
                    self._record_billed_seconds(transcription_job=transcription_job, result=result)
                    transcript = _complete_transcript(transcription_job=transcription_job, transcript=result.transcript)
                    if transcription_job.job_params.speakers:
                        _check_every_segment_names_its_speaker(model_handle=self.inference_model.name, transcript=transcript)
                except CogtError as exc:
                    exc.fill_model_and_provider(model_handle=self.inference_model.name, backend_name=self.inference_model.backend_name)
                    raise
                finally:
                    # Completion and reporting belong on every way out: the speakers check refuses an answer the provider
                    # already billed, whose seconds were recorded above, and a failure that never reached the provider
                    # recorded nothing, so it reports as the zero-cost attempt it was.
                    transcription_job.transcription_job_after_complete()
                    if self.reporting_delegate:
                        self.reporting_delegate.report_inference_job(inference_job=transcription_job)

        return transcript

    @staticmethod
    def _record_billed_seconds(*, transcription_job: TranscriptionJob, result: TranscriptionResult) -> None:
        """Record the seconds the provider billed as the call's usage, rounded up to a whole second.

        The seconds are rounded to the microsecond before the ceiling, so the float noise of a worker's sum, such as
        3.0000000000000004, is not billed as one more second.
        """
        if tokens_usage := transcription_job.job_report.transcription_tokens_usage:
            nb_seconds = math.ceil(round(result.billed_seconds, 6))
            record_unit_priced_usage(tokens_usage=tokens_usage, pricing_unit=PricingUnit.SECOND, nb_units=nb_seconds)

    @abstractmethod
    async def _transcribe(
        self,
        transcription_job: TranscriptionJob,
    ) -> TranscriptionResult:
        """Call the provider and return the transcript with the seconds it billed.

        A hook that refuses an answer the provider billed, or that cannot build the transcript from it, records the
        billed seconds first, with `record_unit_priced_usage` on the job's usage, so the failed call is still priced.
        """


def _complete_transcript(*, transcription_job: TranscriptionJob, transcript: TranscriptContent) -> TranscriptContent:
    """The transcript with the language the step names and the recording's length, where the model gave neither.

    The MTHDS standard's `language` is the one the model reports, or the step's when it reports none, and its
    `duration_seconds` is the recording's length when the implementation knows it. The segments are the model's and
    are never touched here.
    """
    updates: dict[str, str | float] = {}
    if transcript.language is None and transcription_job.job_params.language is not None:
        updates["language"] = transcription_job.job_params.language
    if transcript.duration_seconds is None and transcription_job.audio.duration_seconds is not None:
        updates["duration_seconds"] = transcription_job.audio.duration_seconds
    if not updates:
        return transcript
    return transcript.model_copy(update=updates)


def _check_every_segment_names_its_speaker(*, model_handle: str, transcript: TranscriptContent) -> None:
    """Refuse a transcript that leaves a segment without a speaker, though the step asks for speakers.

    A speaker is never invented: the step fails, naming the first segment, counted from 0, that the model left without
    one, a blank label counting as none. A silent recording, whose transcript holds no segment, passes.
    """
    for segment_index, segment in enumerate(transcript.segments):
        if segment.speaker is None or not segment.speaker.strip():
            raise TranscriptionSpeakerMissingError(model_handle=model_handle, segment_index=segment_index)
