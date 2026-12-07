from abc import ABC, abstractmethod

from pipelex.pipeline.pipeline import Pipeline


class PipelineManagerAbstract(ABC):
    """The registry of the runs in flight in this process, each under its caller's identity and its run id.

    A run id may be chosen by its caller, so it names a run only among that caller's runs: two callers may each have a run
    in flight under the same id. The caller is the `user_id` the run is attributed to (`RunMetadata.user_id`), the one
    identity a deployment's auth mode binds; a deployment that identifies no caller attributes every run to one id, so
    every request there is one caller.
    """

    @abstractmethod
    def setup(self) -> None:
        pass

    @abstractmethod
    def teardown(self) -> None:
        pass

    @abstractmethod
    def get_optional_pipeline(self, *, user_id: str, pipeline_run_id: str) -> Pipeline | None:
        pass

    @abstractmethod
    def get_pipeline(self, *, user_id: str, pipeline_run_id: str) -> Pipeline:
        pass

    @abstractmethod
    def add_new_pipeline(self, *, pipe_code: str | None, user_id: str, pipeline_run_id: str | None = None) -> Pipeline:
        """Register a run for `user_id`, refusing an id this caller already has a run in flight under."""

    @abstractmethod
    def remove_pipeline(self, *, user_id: str, pipeline_run_id: str) -> None:
        """Forget a run's entry so the same caller can submit the same ``pipeline_run_id`` again later.

        Tolerant: a no-op when the entry is absent (setup may have failed before
        the registration committed).
        """
