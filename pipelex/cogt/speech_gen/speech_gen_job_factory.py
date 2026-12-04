from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJob, SpeechGenJobParams
from pipelex.system.job_metadata import JobCategory, JobMetadata


class SpeechGenJobFactory:
    @classmethod
    def make_speech_gen_job(
        cls,
        *,
        text: str,
        job_params: SpeechGenJobParams,
        job_metadata: JobMetadata,
    ) -> SpeechGenJob:
        job_metadata.job_category = JobCategory.SPEECH_GEN_JOB
        return SpeechGenJob(
            job_metadata=job_metadata,
            text=text,
            job_params=job_params,
        )
