from datetime import datetime

from pydantic import BaseModel, Field
from typing_extensions import override

from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.transcription.transcription_report import TranscriptionTokensUsage
from pipelex.core.stuffs.audio_content import AudioContent


class TranscriptionJobParams(BaseModel):
    """What the step asks of the transcription, the MTHDS standard's `PipeTranscribe` fields.

    `language` is a BCP 47 tag, absent for the model to detect it. `vocabulary` lists the words the recording is
    expected to hold, which the model is told to expect, a help and never a guarantee. `speakers` asks for every
    segment to name its speaker: the worker base fails the call, `model.speaker_missing`, when one does not.
    """

    language: str | None = Field(default=None, min_length=1)
    vocabulary: list[str] | None = Field(default=None, min_length=1)
    speakers: bool = False


class TranscriptionJobReport(BaseModel):
    transcription_tokens_usage: TranscriptionTokensUsage | None = None


class TranscriptionJob(InferenceJobAbstract):
    """One recording to transcribe, and what the step asks of its transcript.

    The recording is the `Audio` the step reads, by its URL: a storage URI, an HTTP(S) URL or a data URL, which the
    worker reads or hands to its provider as is. Its `duration_seconds`, when known, lets a worker refuse a recording
    longer than its model takes before the call.
    """

    audio: AudioContent
    job_params: TranscriptionJobParams
    job_report: TranscriptionJobReport = TranscriptionJobReport()

    @override
    def validate_before_execution(self):
        pass

    def transcription_job_before_start(self, *, inference_model: InferenceModelSpec):
        self.job_metadata.started_at = datetime.now()

        self.job_report = TranscriptionJobReport()
        self.job_report.transcription_tokens_usage = TranscriptionTokensUsage(
            job_metadata=self.job_metadata,
            inference_model_name=inference_model.name,
            unit_costs=inference_model.costs,
            inference_model_id=inference_model.model_id,
            backend_name=inference_model.backend_name,
            nb_tokens_by_category={},
        )

    def transcription_job_after_complete(self):
        self.job_metadata.completed_at = datetime.now()
