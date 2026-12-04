from pipelex.cogt.transcription.transcription_job import TranscriptionJob, TranscriptionJobParams
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.system.job_metadata import JobCategory, JobMetadata


class TranscriptionJobFactory:
    @classmethod
    def make_transcription_job(
        cls,
        *,
        audio: AudioContent,
        job_params: TranscriptionJobParams,
        job_metadata: JobMetadata,
    ) -> TranscriptionJob:
        job_metadata.job_category = JobCategory.TRANSCRIPTION_JOB
        return TranscriptionJob(
            job_metadata=job_metadata,
            audio=audio,
            job_params=job_params,
        )
