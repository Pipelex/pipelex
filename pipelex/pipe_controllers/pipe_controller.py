from abc import abstractmethod
from typing import TYPE_CHECKING, Literal, final

from typing_extensions import override

from pipelex import log
from pipelex.cogt.content_generation.mock_draws import scoped_mock_draws
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.dry_run_mock_threads import run_dry_run_mock_build
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.pipe_reading_stored_inputs import PipeReadingStoredInputs
from pipelex.pipe_run.pipe_run_params import PipeRunParams, output_multiplicity_to_apply
from pipelex.system.job_metadata import JobMetadata

if TYPE_CHECKING:
    from pipelex.libraries.library_crate import LibraryCrate


class PipeController(PipeReadingStoredInputs):
    pipe_category: Literal["PipeController"] = "PipeController"

    @property
    def class_name(self) -> str:
        return self.__class__.__name__

    @override
    @abstractmethod
    def pipe_dependencies(self) -> set[str]:
        """Return the pipes that are dependencies of the pipe.
        - PipeBatch: The pipe that is being batched
        - PipeCondition: The pipes in the outcome_map
        - PipeSequence: The pipes in the steps
        """

    def walk_for_runs(self) -> None:
        """Walk the pipes this one reaches for what a run reads and the validation of the pipe itself did not ask for.

        Its library's validation calls it on each controller, so that everything a run reads was worked out within the
        validation's budget (`pipelex.pipe_controllers.controller_walk_memo`): a run of a validated method takes no step of its
        own, and is never refused for steps its validation did not count. A controller whose runs read more overrides it.
        """
        self.memory_writes()

    @override
    async def dry_run_loop_back(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        """Close a loop in a dry run: the pipe, already being dry-run further up the path, stands for its declared output.

        The pipe is not dry-run again, which would follow the loop until the stack limit: the dry run already on the path
        proves the pipe, and the loop is proven from it to this call. The call's result is a mock of the pipe's declared
        output, as many items as it is asked for, and so is each value the pipe always stores in the memory it runs on
        besides its result (`memory_writes`), so the steps after the call read what a turn of the loop would leave them.
        """
        log.verbose(f"Dry run of {self.type} '{self.code}' closes a loop: {' -> '.join(pipe_run_params.loop_closed_by(pipe_ref=self.library_key))}")
        log.debug(
            "A dry run reached a pipe already on its path and recorded the call as a loop back to it",
            fields={"pipe_code": self.code, "pipe_stack": pipe_run_params.pipe_stack_str},
        )
        typed_specs = [
            WorkingMemoryFactory.convert_stuff_spec_to_typed_named(stuff_spec=memory_write.stuff_spec, name=slot_name)
            for slot_name, memory_write in self.memory_writes().items()
            if memory_write.stuff_spec is not None and memory_write.is_always_written
        ]
        output_slot_name = output_name or self.code
        resolution = output_multiplicity_to_apply(
            base_multiplicity=self.output.multiplicity, override_multiplicity=pipe_run_params.output_multiplicity
        )
        output_spec = StuffSpec(
            concept=self.output.concept,
            multiplicity=(resolution.specific_output_count or True) if resolution.is_multiple_outputs_enabled else None,
        )
        typed_output_spec = WorkingMemoryFactory.convert_stuff_spec_to_typed_named(stuff_spec=output_spec, name=output_slot_name)
        # One scope for all the values, which stand at one place: their numbers are ranked together, so no two share one.
        with scoped_mock_draws(
            pipe_code=self.code, dry_run_place=job_metadata.dry_run_place, slot="what a loop back gives", type_name=self.output.concept.concept_ref
        ):
            *written_stuffs, output_stuff = [
                await run_dry_run_mock_build(
                    WorkingMemoryFactory.make_mock_stuff, typed_spec, pipe_code=self.code, dry_run_place=job_metadata.dry_run_place
                )
                for typed_spec in (*typed_specs, typed_output_spec)
            ]
        for typed_spec, written_stuff in zip(typed_specs, written_stuffs, strict=True):
            working_memory.set_stuff(name=typed_spec.variable_name, stuff=written_stuff)
        working_memory.set_new_main_stuff(stuff=output_stuff, name=output_name)
        return PipeOutput(working_memory=working_memory, pipeline_run_id=job_metadata.run_metadata.pipeline_run_id)

    @final
    @override
    async def _live_run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        return await self._live_run_controller_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
            library_crate=library_crate,
        )

    @final
    @override
    async def _dry_run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        return await self._dry_run_controller_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
            library_crate=library_crate,
        )

    @abstractmethod
    async def _live_run_controller_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        pass

    @abstractmethod
    async def _dry_run_controller_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        pass
