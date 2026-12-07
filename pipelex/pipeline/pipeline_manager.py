from typing import TypeAlias

from pydantic import Field, RootModel
from typing_extensions import override

from pipelex.pipeline.exceptions import PipelineManagerAlreadyExistsError, PipelineManagerNotFoundError
from pipelex.pipeline.pipeline import Pipeline
from pipelex.pipeline.pipeline_factory import PipelineFactory
from pipelex.pipeline.pipeline_manager_abstract import PipelineManagerAbstract

# A run's entry is keyed by its caller's `user_id` and its run id, in that order: a run id names a run only among its
# caller's runs (`PipelineManagerAbstract`).
PipelineManagerKey: TypeAlias = tuple[str, str]
PipelineManagerRoot: TypeAlias = dict[PipelineManagerKey, Pipeline]


class PipelineManager(PipelineManagerAbstract, RootModel[PipelineManagerRoot]):
    root: PipelineManagerRoot = Field(default_factory=PipelineManagerRoot)

    @override
    def setup(self):
        pass

    @override
    def teardown(self):
        self.root.clear()

    @override
    def get_optional_pipeline(self, *, user_id: str, pipeline_run_id: str) -> Pipeline | None:
        return self.root.get((user_id, pipeline_run_id))

    @override
    def get_pipeline(self, *, user_id: str, pipeline_run_id: str) -> Pipeline:
        pipeline = self.get_optional_pipeline(user_id=user_id, pipeline_run_id=pipeline_run_id)
        if pipeline is None:
            msg = f"Pipeline {pipeline_run_id} not found"
            raise PipelineManagerNotFoundError(msg)
        return pipeline

    @override
    def add_new_pipeline(self, *, pipe_code: str | None, user_id: str, pipeline_run_id: str | None = None) -> Pipeline:
        if pipeline_run_id is not None and (user_id, pipeline_run_id) in self.root:
            msg = f"Pipeline {pipeline_run_id} already exists"
            raise PipelineManagerAlreadyExistsError(msg).with_params(pipeline_run_id=pipeline_run_id)
        pipeline = PipelineFactory.make_pipeline(pipeline_run_id=pipeline_run_id)
        self.root[user_id, pipeline.pipeline_run_id] = pipeline
        return pipeline

    @override
    def remove_pipeline(self, *, user_id: str, pipeline_run_id: str) -> None:
        self.root.pop((user_id, pipeline_run_id), None)
