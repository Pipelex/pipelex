from abc import ABC, abstractmethod

from pydantic import BaseModel, field_validator

from pipelex.system.job_metadata import JobMetadata


class InferenceJobAbstract(ABC, BaseModel):
    job_metadata: JobMetadata

    @field_validator("job_metadata", mode="after")
    @classmethod
    def _keep_what_a_usage_record_states(cls, job_metadata: JobMetadata) -> JobMetadata:
        """The job's metadata without its constraints on fetched files, which the call making the job already put in force,
        nor its place in a dry run, which the call's mock already drew from.

        A job's metadata goes on into every usage record and event the job leaves, and neither has a place there.
        """
        if not job_metadata.fetched_file_constraints and not job_metadata.dry_run_place:
            return job_metadata
        return job_metadata.model_copy(update={"fetched_file_constraints": (), "dry_run_place": ()})

    @abstractmethod
    def validate_before_execution(self):
        pass
