from abc import ABC, abstractmethod

from pydantic import BaseModel, field_validator

from pipelex.system.job_metadata import JobMetadata


class InferenceJobAbstract(ABC, BaseModel):
    job_metadata: JobMetadata

    @field_validator("job_metadata", mode="after")
    @classmethod
    def _leave_the_file_constraints_to_the_call(cls, job_metadata: JobMetadata) -> JobMetadata:
        """The job's metadata without its constraints on fetched files, which the call making the job already put in force.

        A job's metadata goes on into every usage record and event the job leaves, and the constraints on the run's files
        have no place there.
        """
        if not job_metadata.fetched_file_constraints:
            return job_metadata
        return job_metadata.model_copy(update={"fetched_file_constraints": ()})

    @abstractmethod
    def validate_before_execution(self):
        pass
