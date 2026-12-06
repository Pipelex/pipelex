from uuid import uuid4

from pipelex.pipeline.pipeline import Pipeline


class PipelineFactory:
    @classmethod
    def make_pipeline(cls, *, pipeline_run_id: str | None = None) -> Pipeline:
        pipeline_run_id = pipeline_run_id or cls.make_pipeline_run_id()
        return Pipeline(
            pipeline_run_id=pipeline_run_id,
        )

    @classmethod
    def make_pipeline_run_id(cls) -> str:
        return str(uuid4())

    @classmethod
    def make_pipe_run_id(cls) -> str:
        return str(uuid4())

    @classmethod
    def make_execution_key(cls) -> str:
        """A key naming one execution of a run, minted by the runtime each time a run is set up.

        A run's id may be chosen by its caller and submitted again once the run has ended, so it names no single
        execution. The execution key does: it keys what the execution holds in this process, its library and its graph
        tracer, and its trace events are written under it as their writer, so the execution reads back its own events and
        no other's. It never leaves the runtime: the run is still reported under its id.
        """
        return f"exec_{uuid4().hex}"
