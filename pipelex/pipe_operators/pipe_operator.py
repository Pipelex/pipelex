from abc import abstractmethod
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, final

from typing_extensions import override

from pipelex.cogt.exceptions import ModelChoiceNotFoundError, ModelDeckChoiceUnresolvedError, ModelNotFoundError, ModelWaterfallError
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.file_format_sites import FileFormatSites
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeOperatorModelChoiceError
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.run_memory import ask_to_hold_result
from pipelex.interpreter_hub import get_concept_library
from pipelex.pipe_machinery.pipe_reading_stored_inputs import PipeReadingStoredInputs
from pipelex.pipe_operators.exceptions import PipeOperatorModelAvailabilityError
from pipelex.pipe_operators.produced_file_formats import ensure_produced_files_in_formats
from pipelex.pipe_operators.produced_file_naming import name_produced_files, prepare_naming_context
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.system.job_metadata import JobMetadata

if TYPE_CHECKING:
    from pipelex.core.stuffs.list_content import ListContent
    from pipelex.core.stuffs.stuff_content import StuffContent
    from pipelex.libraries.library_crate import LibraryCrate

PipeOperatorOutputType = TypeVar("PipeOperatorOutputType", bound=PipeOutput)


class PipeOperator(PipeReadingStoredInputs, Generic[PipeOperatorOutputType]):
    pipe_category: Literal["PipeOperator"] = "PipeOperator"

    @property
    def class_name(self) -> str:
        return self.__class__.__name__

    @final
    @contextmanager
    def locating_model_choice(self, *, field_name: str) -> Generator[None, None, None]:
        """Run a model deck check, raising its refusal located on this pipe and on the field that names the model.

        Every operator that names a model checks it against the deck when it is built, through this one
        wrapper, so an unknown model gives the same located ``PipeOperatorModelChoiceError`` whatever the
        pipe type — which bundle validation turns into one ``unknown_model`` item. ``field_name`` is the
        blueprint field the reference was written in (``model``, or ``model_to_structure`` on a
        ``PipeLLM``), the key a fix rewrites.

        A miss of a choice the deck names itself, the default a step naming no model runs on, is the deployment's
        fault and leaves unchanged as its ``ModelDeckChoiceUnresolvedError``: located on the pipe, it would read
        as the caller's unknown model, and its message, which names the deck's setting, would reach the caller.
        """
        try:
            yield
        except ModelDeckChoiceUnresolvedError:
            raise
        except ModelChoiceNotFoundError as model_choice_error:
            raise PipeOperatorModelChoiceError.make_from_model_choice_not_found(
                model_choice_error=model_choice_error,
                pipe_type=self.class_name,
                pipe_code=self.code,
                domain_code=self.domain_code,
                field_name=field_name,
            ) from model_choice_error

    def produced_file_format_sites(self, *, produced_concept: Concept) -> FileFormatSites:
        """The file-format sites the produced value is checked against.

        A declared output's are the ones its build resolved, which ride the pipe's output spec to any process. A `Dynamic`
        output's concept is the one the step resolved for the value it produced, so its sites are that concept's: the
        concept as the step attached it when it carries its resolved facts, else as the run's library holds it, since a
        concept that crossed a process boundary travels without them.
        """
        if not NativeConceptCode.is_dynamic_concept(concept_code=self.output.concept.code):
            return FileFormatSites.make_from_stuff_spec(stuff_spec=self.output)
        if produced_concept.meaning_facts is not None or produced_concept.file_format_fields is not None:
            return FileFormatSites.make_from_concept(concept=produced_concept)
        held_concept = get_concept_library().get_optional_concept(produced_concept.concept_ref)
        return FileFormatSites.make_from_concept(concept=held_concept or produced_concept)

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
        try:
            naming_context = await self._prepare_naming_context(
                job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
            )
            pipe_output = await self._live_run_operator_pipe(
                job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params, output_name=output_name
            )
            await self._name_produced_files(pipe_output=pipe_output, naming_context=naming_context)
            # A produced file is checked against its output's file formats once named, before any step reads it.
            main_stuff = pipe_output.main_stuff
            ask_to_hold_result(result=main_stuff.content)
            await ensure_produced_files_in_formats(
                pipe_code=self.code,
                output_concept_ref=main_stuff.concept.concept_ref,
                sites=self.produced_file_format_sites(produced_concept=main_stuff.concept),
                content=main_stuff.content,
                job_metadata=job_metadata,
                cogt_run_params=pipe_run_params.cogt_run_params,
            )

            # Read the concept from main_stuff, not self.output: when the pipe declares
            # `Dynamic` output, the runtime-resolved concept lives on main_stuff, while
            # self.output.concept stays Dynamic across runs.
            output_concept_code = main_stuff.concept.code
            output_concept_with_multiplicity = f"[bold green]{output_concept_code}[/bold green]"
            if main_stuff.is_list:
                list_content: ListContent[StuffContent] = main_stuff.as_list_content()  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
                nb_items = len(list_content.items)
                if nb_items == 0:
                    # Escaped, since the title is markup and Rich would read `[empty list]` as a tag and drop it; a count
                    # opens with a digit, which no tag does, so the two suffixes below print as written unescaped
                    output_concept_with_multiplicity += " \\[empty list]"
                elif nb_items == 1:
                    output_concept_with_multiplicity += " [1 item]"
                else:
                    output_concept_with_multiplicity += f" [{nb_items} items]"
            title = f"Output of pipe [red]{self.code}[/red] [yellow]→[/yellow] {output_concept_with_multiplicity}"
            main_stuff.pretty_print_stuff(title=title)

        except ModelWaterfallError as model_waterfall_error:
            raise PipeOperatorModelAvailabilityError(
                message=model_waterfall_error.message,
                run_mode=pipe_run_params.run_mode,
                pipe_type=self.class_name,
                pipe_code=self.code,
                pipe_stack=pipe_run_params.pipe_stack,
                model_handle=model_waterfall_error.model_handle,
                fallback_list=model_waterfall_error.fallback_list,
            ) from model_waterfall_error
        except ModelNotFoundError as model_not_found_error:
            raise PipeOperatorModelAvailabilityError(
                message=model_not_found_error.message,
                run_mode=pipe_run_params.run_mode,
                pipe_type=self.class_name,
                pipe_code=self.code,
                pipe_stack=pipe_run_params.pipe_stack,
                model_handle=model_not_found_error.model_handle,
                fallback_list=None,
            ) from model_not_found_error
        return pipe_output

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
        """Run the operator on its mocks and name what it produced, without checking the produced files' formats.

        A dry run checks a method's wiring with no inference: its produced files are mocks standing in for what the step
        would write, such as a blank PDF for every `PipeDocGen` whatever its `format`, or a WAV recording for every
        `PipeSpeechGen`, so judging their bytes would judge the mock, never the method. What a method states about its
        files is checked when it loads: a step naming its format is held to its output's `file_formats` there.
        """
        naming_context = await self._prepare_naming_context(job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params)
        pipe_output = await self._dry_run_operator_pipe(
            job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params, output_name=output_name
        )
        await self._name_produced_files(pipe_output=pipe_output, naming_context=naming_context)
        ask_to_hold_result(result=pipe_output.main_stuff.content)
        return pipe_output

    @final
    async def _prepare_naming_context(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams
    ) -> dict[str, Any] | None:
        """The inputs `output_filename` renders with, taken before the operator runs, or None when it names no file.

        Taken before the run, so an output the operator writes under one of its inputs' names never stands in for that input.
        """
        if self.output_filename is None:
            return None
        return await prepare_naming_context(
            output_filename=self.output_filename,
            working_memory=working_memory,
            job_metadata=job_metadata,
            pipe_run_params=pipe_run_params,
            pipe_code=self.code,
        )

    @final
    async def _name_produced_files(self, *, pipe_output: PipeOutput, naming_context: dict[str, Any] | None) -> None:
        """Name the files this operator produced from its `output_filename`, rendered with its inputs, in a live run and a
        dry run alike (spec: mthds-format.md, "Naming Produced Files").
        """
        if self.output_filename is None or naming_context is None:
            return
        await name_produced_files(
            output_filename=self.output_filename, main_stuff=pipe_output.main_stuff, naming_context=naming_context, pipe_code=self.code
        )

    @abstractmethod
    async def _live_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeOperatorOutputType:
        pass

    async def _dry_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeOperatorOutputType:
        """Default DRY behavior: reuse the live path — run_mode=DRY rides
        ``pipe_run_params.cogt_run_params`` into every assignment and the cogt leaf mocks, on any
        backend (inline or inside a Temporal activity). Operators whose dry behavior genuinely
        differs (e.g. ``PipeFunc`` mocks its output instead of running user code, ``PipeCompose``
        spends one mock item of the dry run's budget first) override this.
        """
        return await self._live_run_operator_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
        )
