import functools
from typing import TYPE_CHECKING, Any, Literal, cast

from mthds.protocol.problem.registry import CoreCode, MethodOptionalUnhandledSite
from typing_extensions import override

from pipelex import log
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME, WorkingMemory
from pipelex.core.pipes.exceptions import PipeRunError, PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity, is_multiplicity_compatible, multiplicity_kind
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.interpreter_hub import get_concept_library, get_pipe_router, get_required_pipe
from pipelex.pipe_controllers.batch.batch_contract import batch_result_spec, batched_pipe_refusal, failed_items_source
from pipelex.pipe_controllers.batch.batch_slots import (
    ItemEnd,
    fail_batch_without_success,
    given_absence_documents,
    is_failure_stopping_batch,
    item_end_of_absence,
    make_gaps,
)
from pipelex.pipe_controllers.batch.branch_file_constraints import BranchFileConstraints
from pipelex.pipe_controllers.failed_items_refusal import make_failed_items_refusal
from pipelex.pipe_controllers.pipe_controller import PipeController
from pipelex.pipe_controllers.returned_multiplicity import is_list_of_values, raise_undeclared_multiplicity
from pipelex.pipe_run.copied_values import count_copied_values
from pipelex.pipe_run.missing_item_failure import raise_missing_item_failure
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_budget import get_copied_values_tally
from pipelex.pipe_run.pipe_run_params import BatchParams, PipeRunParams
from pipelex.system.invocation_path import item_segment
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator, Sequence

    from pipelex.core.concepts.concept import Concept
    from pipelex.core.stuffs.stuff_content import StuffContent
    from pipelex.libraries.library_crate import LibraryCrate
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


BATCH_STOPPED_MESSAGE = "A batch stopped, because an item failed on something every item draws on"
"""The warning logged once when a batch starts no other item, with the batch, the pipe it runs and the place of the item that failed."""


def names_read_by_branch(*, branch_pipe: "PipeAbstract", input_item_stuff_name: str) -> set[str]:
    """The names a batch branch's pipe reads from the batch's working memory, which are all a branch is given a copy of.

    They are the branch pipe's declared inputs, the inputs its tree needs and the roots of the variables it requires, so a
    controller's children and a template's dotted paths are covered as well as the pipe's own declaration. The item's name
    is left out: the branch is handed its item on its own, under that name, whatever the batch's memory holds there.
    """
    read_names = set(branch_pipe.inputs.declared_names)
    read_names.update(branch_pipe.needed_inputs().declared_names)
    read_names.update(get_root_from_dotted_path(variable) for variable in branch_pipe.required_variables())
    read_names.discard(input_item_stuff_name)
    return read_names


def _count_branch_values(*, shared_values: int, items: "Sequence[StuffContent]") -> "Iterator[int]":
    """How many values each branch starts with a copy of: the shared inputs' and its own item's.

    Each branch copies its item apart from the others, so a part several items hold counts in each. An item the list
    holds several times is counted once and stated for each.
    """
    item_values_by_id: dict[int, int] = {}
    for item in items:
        if id(item) not in item_values_by_id:
            item_values_by_id[id(item)] = count_copied_values(value=item)
        yield shared_values + item_values_by_id[id(item)]


class PipeBatch(PipeController):
    type: Literal["PipeBatch"] = "PipeBatch"

    branch_pipe_code: str
    batch_params: BatchParams

    @override
    def required_variables(self) -> set[str]:
        required_variables: set[str] = set()
        # 1. Check that the inputs of the branch_pipe are in the inputs of the pipe
        branch_pipe = get_required_pipe(pipe_code=self.branch_pipe_code, referring_pipe_code=self.code)
        required_variables.update(branch_pipe.inputs.variables)
        # 2. Check that the input_list_stuff_name is in the inputs of the pipe
        if self.batch_params.input_item_stuff_name not in required_variables:
            msg = f"Input item name '{self.batch_params.input_item_stuff_name}' not found in inputs of branch pipe '{self.branch_pipe_code}'"
            raise PipeValidationError(message=msg, domain_code=self.domain_code, pipe_code=self.code).with_error_code(CoreCode.METHOD_WIRING_INVALID)
        required_variables.remove(self.batch_params.input_item_stuff_name)
        required_variables.add(self.batch_params.input_list_stuff_name)
        return required_variables

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        return self.inputs

    @override
    def pipe_dependencies(self) -> set[str]:
        return {self.branch_pipe_code}

    @override
    def validate_inputs_static(self):
        pass

    @override
    def validate_inputs_with_library(self):
        # Check that the item name is in the inputs of the branch_pipe
        branch_pipe = get_required_pipe(pipe_code=self.branch_pipe_code, referring_pipe_code=self.code)
        if self.batch_params.input_item_stuff_name not in branch_pipe.inputs.variables:
            msg = f"Input item name '{self.batch_params.input_item_stuff_name}' not found in inputs of branch pipe '{self.branch_pipe_code}'"
            raise PipeValidationError(message=msg, domain_code=self.domain_code, pipe_code=self.code).with_error_code(CoreCode.METHOD_WIRING_INVALID)
        batch_refusal = batched_pipe_refusal(calling_pipe=self, batch_label="the batch", batched_pipe=branch_pipe, batch_params=self.batch_params)
        if batch_refusal is not None:
            raise batch_refusal
        self._refuse_unreadable_list(branch_pipe=branch_pipe)

    def _refuse_unreadable_list(self, *, branch_pipe: "PipeAbstract") -> None:
        """Refuse a list input that is not a list of what the branch pipe reads as its item.

        The concepts are compared as a sequence compares those of a list it declares and batches over
        (`PipeSequence._batched_list_refusal`), so both spellings of a batch give the same verdict. An item read as `Anything` or
        `Dynamic` takes any list (`ConceptLibrary.is_compatible`).

        Raises:
            PipeValidationError: ``INPUT_STUFF_SPEC_MISMATCH`` naming the list, or the item it does not satisfy.
        """
        list_name = self.batch_params.input_list_stuff_name
        item_name = self.batch_params.input_item_stuff_name
        list_spec = self.inputs.get_required_stuff_spec(list_name)
        list_ref = self._render_spec(concept=list_spec.concept, multiplicity=list_spec.multiplicity, optional_items=list_spec.optional_items)
        if not list_spec.is_multiple():
            open_list_ref = self._render_spec(concept=list_spec.concept, multiplicity=True)
            msg = (
                f"PipeBatch '{self.code}' batches over '{list_name}', which it declares as a single '{list_ref}', not a list: a batch runs its "
                f"pipe once per item of a list. Declare '{list_name}' as '{open_list_ref}', or run pipe '{branch_pipe.code}' on the value itself, "
                "without a batch."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
                domain_code=self.domain_code,
                pipe_code=self.code,
                variable_names=[list_name],
                provided_concept_code=list_spec.concept.concept_ref,
            ).with_params(input=list_name, declared=list_ref, expected=[open_list_ref])
        item_concept = branch_pipe.inputs.get_required_stuff_spec(item_name).concept
        if get_concept_library().is_compatible(tested_concept=list_spec.concept, wanted_concept=item_concept):
            return
        # Written in the branch pipe's bundle, where the advice has its author declare it; the rest is written in this one's.
        provided_ref = StuffSpec(concept=list_spec.concept).to_bundle_representation(relative_to_domain=branch_pipe.domain_code)
        needed_ref = self._render_spec(concept=item_concept)
        msg = (
            f"PipeBatch '{self.code}' batches over '{list_name}', which it declares as '{list_ref}', but pipe '{branch_pipe.code}' reads each item, "
            f"'{item_name}', as '{needed_ref}'. Declare '{item_name}' as '{provided_ref}' in pipe '{branch_pipe.code}', or declare '{list_name}' "
            f"as '{self._render_spec(concept=item_concept, multiplicity=True, optional_items=list_spec.optional_items)}'."
        )
        raise PipeValidationError(
            message=msg,
            error_type=PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
            domain_code=self.domain_code,
            pipe_code=self.code,
            variable_names=[item_name],
            provided_concept_code=list_spec.concept.concept_ref,
            required_concept_codes=[item_concept.concept_ref],
        ).with_params(pipe=branch_pipe.code, input=item_name, declared=needed_ref, expected=[provided_ref])

    def _render_spec(self, *, concept: "Concept", multiplicity: VariableMultiplicity | None = None, optional_items: bool = False) -> str:
        """A concept and multiplicity as an author writes them in this batch's domain."""
        return StuffSpec(
            concept=concept,
            multiplicity=multiplicity,
            optional_items=optional_items,
        ).to_bundle_representation(relative_to_domain=self.domain_code)

    @override
    def validate_output_static(self):
        pass

    @override
    def validate_output_with_library(self):
        """Hold the declared output to what a batch of the branch pipe stores: an open list of the concept the branch pipe gives.

        The list's length depends on the batched list and on the lists its branches give, so neither
        one value nor a fixed count can describe it. The sequence calling the batch is checked against this declaration, so a
        single output left here would make that sequence declare one value too, and a batch of it would store a list of lists.
        A list that may hold failed items (`batch_result_spec`) has to say so.

        Raises:
            PipeValidationError: ``INADEQUATE_OUTPUT_MULTIPLICITY`` for one value or a fixed count, else
                ``INADEQUATE_OUTPUT_CONCEPT`` for a list of another concept, else ``OPTIONAL_NOT_HANDLED`` for a list that may hold
                failed items and is not declared `X?[]`.
        """
        branch_pipe = get_required_pipe(pipe_code=self.branch_pipe_code, referring_pipe_code=self.code)
        branch_concept = branch_pipe.output.concept
        list_spec = self.inputs.root.get(self.batch_params.input_list_stuff_name)
        stored_spec = batch_result_spec(
            batched_pipe=branch_pipe,
            batch_params=self.batch_params,
            may_batch_over_failed_items=list_spec is not None and list_spec.optional_items,
        )
        stored_ref = stored_spec.to_bundle_representation(relative_to_domain=self.domain_code)
        declared_ref = self.output.to_bundle_representation(relative_to_domain=self.domain_code)
        is_concept_fitting = get_concept_library().is_compatible(tested_concept=branch_concept, wanted_concept=self.output.concept)
        if not is_multiplicity_compatible(source_multiplicity=True, target_multiplicity=self.output.multiplicity):
            # The declared concept is kept where it fits, such as the parent of the one the branch pipe gives.
            remedy_ref = (
                self._render_spec(concept=self.output.concept, multiplicity=True, optional_items=stored_spec.optional_items)
                if is_concept_fitting
                else stored_ref
            )
            msg = (
                f"PipeBatch '{self.code}' declares its output as '{declared_ref}', but a batch stores an open list, whose length depends on the "
                f"list it batches over. Declare its output as '{remedy_ref}'."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=branch_concept.concept_ref,
                required_concept_codes=[self.output.concept.concept_ref],
            ).with_params(declared=multiplicity_kind(multiplicity=self.output.multiplicity), expected=multiplicity_kind(multiplicity=True))
        if not is_concept_fitting:
            branch_ref = self._render_spec(
                concept=branch_concept, multiplicity=branch_pipe.output.multiplicity, optional_items=branch_pipe.output.optional_items
            )
            msg = (
                f"PipeBatch '{self.code}' declares its output as '{declared_ref}', but its branch pipe '{branch_pipe.code}' gives "
                f"'{branch_ref}', which a batch gathers as "
                f"'{stored_ref}'. Declare the batch's output as '{stored_ref}', or batch a pipe giving "
                f"'{self._render_spec(concept=self.output.concept)}'."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=branch_concept.concept_ref,
                required_concept_codes=[self.output.concept.concept_ref],
            ).with_params(declared=self.output.concept.concept_ref, expected=[branch_concept.concept_ref], pipe_type=self.type)
        if stored_spec.optional_items and not self.output.optional_items:
            raise make_failed_items_refusal(
                controller=self,
                source=failed_items_source(batched_pipe=branch_pipe, batch_label="the batch"),
                input_name=branch_pipe.code,
                site=MethodOptionalUnhandledSite.BATCH_RESULT,
            )

    @override
    async def _validate_before_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ) -> None:
        batch_params = pipe_run_params.batch_params or self.batch_params or BatchParams.make_default()
        input_list_stuff_name = batch_params.input_list_stuff_name
        # The list is named as its author wrote it, never by the private name a sequence binds a dotted `batch_over` under.
        list_label = batch_params.input_list_label
        if not self.inputs.is_variable_existing(variable_name=input_list_stuff_name):
            input_names = ", ".join(f"'{input_name}'" for input_name in self.inputs.variables) or "none"
            msg = f"The list '{list_label}' that PipeBatch '{self.code}' batches over is not among its inputs: {input_names}."
            raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code).with_error_code(CoreCode.METHOD_WIRING_INVALID)

        if not working_memory.is_stuff_exists(input_list_stuff_name):
            msg = f"The list '{list_label}' that PipeBatch '{self.code}' batches over is not in working memory."
            raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)

        input_stuff = working_memory.get_stuff(input_list_stuff_name)
        if not isinstance(input_stuff.content, ListContent):
            msg = (
                f"The value '{list_label}' that PipeBatch '{self.code}' batches over is not a list: it holds a "
                f"'{input_stuff.concept.concept_ref}', and a batch runs its pipe once per item of a list."
            )
            raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code).with_error_code(CoreCode.METHOD_WIRING_INVALID)

    @override
    async def _live_run_controller_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        batch_params = pipe_run_params.batch_params or self.batch_params or BatchParams.make_default()
        input_item_stuff_name = batch_params.input_item_stuff_name
        input_list_stuff_name = batch_params.input_list_stuff_name

        if pipe_run_params.final_stuff_code:
            pipe_run_params.final_stuff_code = None

        pipe_run_params.push_pipe_layer(pipe_code=self.branch_pipe_code)

        input_stuff = working_memory.get_stuff(input_list_stuff_name)
        input_content = cast("ListContent[StuffContent]", input_stuff.content)

        # TODO: Make commented code work when inputing images named "a.b.c"
        sub_pipe = get_required_pipe(pipe_code=self.branch_pipe_code, referring_pipe_code=self.code)
        batch_output_stuff_code = StuffFactory.make_stuff_code()

        item_count = len(input_content.items)
        item_concept = self.inputs.get_required_stuff_spec(input_list_stuff_name).concept
        # Worked out once for the whole batch: every branch runs the same pipe, so every branch reads the same names.
        branch_read_names = names_read_by_branch(branch_pipe=sub_pipe, input_item_stuff_name=input_item_stuff_name)
        shared_contents = [stuff.content for name in branch_read_names if (stuff := working_memory.get_optional_stuff(name)) is not None]
        # Worked out once as well: a branch that looked for its own among the constraints on every item's file would make
        # a batch's start cost the square of its width.
        branch_file_constraints = BranchFileConstraints.make(
            constraints=job_metadata.fetched_file_constraints,
            items=input_content.items,
            shared_contents=shared_contents,
        )
        shared_values = count_copied_values(value=shared_contents)
        copied_values_tally = get_copied_values_tally()
        if item_count > 0:
            # Before the first branch's job is built, since its memory is the first of the copies.
            copied_values_tally.ask_to_fan_out(
                branch_count=item_count, copied_values=_count_branch_values(shared_values=shared_values, items=input_content.items)
            )

        # A list read as `X[]` comes without its gaps, under the code of the list that has them. Its items are counted
        # otherwise, so they have codes of their own: the graph keeps one value per code.
        input_items_code = f"{input_stuff.stuff_code}-with-gaps" if input_content.has_gaps else input_stuff.stuff_code

        def _branch_input_item_code(*, branch_index: int) -> str:
            return f"{input_items_code}-branch-{branch_index}"

        # The absences every run is given, beside its own item: those of the values the batched pipe reads.
        shared_absences = [
            absence
            for name in sorted(branch_read_names)
            if working_memory.get_optional_stuff(name) is None and (absence := working_memory.get_optional_absence(name)) is not None
        ]
        shared_absence_documents = given_absence_documents(absences=shared_absences)
        graph_values = GraphTracerManager.graph_values_recorded_under(trace_context=job_metadata.trace_context)

        def _make_branch_job(*, branch_index: int) -> PipeJob:
            """The job branch ``branch_index`` dispatches: its own memory, its item, its run params and its place in the run."""
            # A branch starts with its own copy of what its pipe reads and of its item, never with a copy of the whole
            # working memory: copying the batched list once per branch made a batch's start cost its width times its
            # list's size, which on a durable backend held the workflow thread past its deadline. The copy keeps every
            # branch isolated all the same, so a branch that rewrites an input or its item in place (a PipeFunc can)
            # leaves the batched list, the batch's memory and every sibling branch as they were.
            item_content = input_content.items[branch_index]
            branch_memory: WorkingMemory
            item_input_stuff: Stuff | None = None
            if isinstance(item_content, GapContent):
                # A gap is handed to its run as an absent item, so the marker its pipe puts on the item decides: a plain one
                # skips the pipe with no work done, and the gap this run leaves in turn keeps the first one's reason.
                gap_record = item_content.record
                branch_memory = working_memory.make_deep_copy_of(
                    names=branch_read_names, absent_names={input_item_stuff_name: gap_record, MAIN_STUFF_NAME: gap_record}
                )
            else:
                branch_memory = working_memory.make_deep_copy_of(names=branch_read_names)
                item_input_stuff = StuffFactory.make_stuff(
                    code=_branch_input_item_code(branch_index=branch_index),
                    concept=item_concept,
                    content=item_content.model_copy(deep=True),
                    name=input_item_stuff_name,
                )
            if graph_values is not None:
                # A value a branch builds from its copies repeats what the run's values hold, in every branch alike.
                graph_values.note_memory_copy(memory=working_memory, copied_memory=branch_memory)
                if item_input_stuff is not None:
                    # The item is a copy of an item of the batched list, which the run's graph records already: written out
                    # twice, never more, it is not counted against the repetition limits a second time.
                    graph_values.admit_copy(stuff=item_input_stuff)
                    graph_values.note_copies(copies=[(item_content, item_input_stuff.content)], owner=branch_memory)
            if item_input_stuff is not None:
                branch_memory.set_new_main_stuff(stuff=item_input_stuff, name=input_item_stuff_name)

            # We create a deep copy of the run params to avoid modifying the original run params,
            # and we set the final stuff code to use the one provided for the branch pipe.
            # Note: we set output_multiplicity to None to allow inner pipes to use their own
            # multiplicity settings (e.g., a PipeLLM with output="Item[]" should still produce ListContent).
            # PipeBatch gathers the branches' results into one flat list, joining the lists of a pipe that declares one.
            # batch_params are this batch's own, which a batched step's params carry: left in place, they would have a
            # PipeBatch inside the branch read this batch's list and item names instead of its own.
            branch_pipe_run_params = pipe_run_params.model_copy(
                deep=True,
                update={
                    "final_stuff_code": f"{batch_output_stuff_code}-branch-{branch_index}",
                    "output_multiplicity": None,
                    "batch_params": None,
                },
            )
            # The item's pipe is named by its invocation path, whose `item_<n>` segment numbers the items from 1: the
            # item at index 0 of the list is `item_1`. A router that runs the item as an execution of its own hands it
            # this metadata, so every path that execution stamps continues the item's. It leaves out the constraints on the
            # files that only the other items hold, and no other.
            branch_job_metadata = job_metadata.for_child_at(segment=item_segment(item_number=branch_index + 1), run_mode=pipe_run_params.run_mode)
            if branch_job_metadata.fetched_file_constraints:
                branch_job_metadata = branch_job_metadata.model_copy(
                    update={"fetched_file_constraints": branch_file_constraints.for_branch(branch_index=branch_index)}
                )
            return PipeJobFactory.make_pipe_job(
                pipe=sub_pipe,
                job_metadata=branch_job_metadata,
                working_memory=branch_memory,
                pipe_run_params=branch_pipe_run_params,
                output_name=None,
                library_crate=library_crate,
            )

        # The job of the first item that exists is built before the batch starts, so the router judges whether the batch fits from
        # a job a branch then dispatches. A gap's job carries no item, so judging the batch by it would promise too little. An
        # empty list starts nothing, so it has nothing to judge.
        judged_branch_index = next((index for index, item in enumerate(input_content.items) if not isinstance(item, GapContent)), 0)
        judged_branch_job: PipeJob | None = None
        if item_count > 0:
            # Counted as at work while it is built and judged, so that its copies too are asked about before they are made.
            judged_branch_values = shared_values + count_copied_values(value=input_content.items[judged_branch_index])
            with copied_values_tally.live_branch(copied_values=judged_branch_values):
                judged_branch_job = _make_branch_job(branch_index=judged_branch_index)
                # Before the fan-out is recorded and before any branch starts: a batch the router refuses records no width and
                # bills no item. In-process routers answer yes without looking; a durable router may refuse a batch whose
                # branches would pass what its run's history can hold.
                get_pipe_router().check_batch_fits(
                    pipe_code=self.code,
                    input_list_label=batch_params.input_list_label,
                    item_count=item_count,
                    first_branch_job=judged_branch_job,
                )

        # The batch records its width the moment it knows it fits, before it starts any item.
        self._register_fan_out(job_metadata=job_metadata, item_count=item_count, branch_pipe=sub_pipe)
        # Read off the payload, never off live config: the bound was frozen into the run params at
        # submit time precisely so the fan-out shape stays a pure function of the run. See
        # `PipeRunParams.batch_max_concurrency`.
        max_concurrency = pipe_run_params.batch_max_concurrency
        # The router gives the advice on a live batch's width, since only it knows whether it runs the batch durably. A dry
        # run, which runs through this same method, is advised nothing: it starts no inference and no durable history.
        if pipe_run_params.run_mode.is_live:
            get_pipe_router().advise_on_batch(pipe_code=self.code, item_count=item_count, max_concurrency=max_concurrency)

        # Joining follows what the batched pipe declares, never the value a branch returns, so the result is known before any
        # run: a pipe declaring one `Anything` gives one item, also when the value it returns is a list.
        is_joining_lists = sub_pipe.output.is_multiple()
        # The batch built for a step's or a branch's `batch_over` declares no list: the list it gathers keeps its gaps.
        is_giving_plain_list = self.output.is_multiple() and not self.output.optional_items
        is_stopped = False

        def _end_of_item(*, branch_index: int, branch_result: Stuff | AbsenceRecord) -> ItemEnd:
            """How the item ended, from what its run gave and the absences the run was given."""
            if not isinstance(branch_result, AbsenceRecord):
                return ItemEnd.SUCCEEDED
            item_content = input_content.items[branch_index]
            item_absences = given_absence_documents(absences=[item_content.record]) if isinstance(item_content, GapContent) else []
            return item_end_of_absence(absence=branch_result, given_absences=[*item_absences, *shared_absence_documents])

        async def _run_branch(*, branch_index: int) -> tuple[Stuff | AbsenceRecord | None, ItemEnd]:
            """Run branch ``branch_index`` and keep only what the batch gathers: its main stuff or its recorded absence, and how it ended.

            The branch's working memory, with every intermediate value its steps added, is dropped as soon as the branch
            ends, so a batch holds one result per finished branch rather than one memory per branch until it aggregates.
            A branch whose turn comes once the batch stopped starts nothing and gives no result.
            """
            nonlocal judged_branch_job, is_stopped
            if is_stopped:
                return None, ItemEnd.NOT_STARTED
            live_values = shared_values + count_copied_values(value=input_content.items[branch_index])
            with copied_values_tally.live_branch(copied_values=live_values):
                pipe_job: PipeJob
                if branch_index == judged_branch_index and judged_branch_job is not None:
                    # Handed over and released: the batch keeps no reference to that branch's memory while it runs.
                    pipe_job = judged_branch_job
                    judged_branch_job = None
                else:
                    pipe_job = _make_branch_job(branch_index=branch_index)
                # `run_batch_branch`, not `run`: this is the one dispatch in the pipe tree whose
                # semantics are "a per-item fan-out branch". In-process routers treat it as a plain
                # run (the protocol's default body); a distributed router may isolate it.
                branch_output = await get_pipe_router().run_batch_branch(pipe_job=pipe_job)
                branch_result = branch_output.working_memory.resolve_main_stuff()
            item_end = _end_of_item(branch_index=branch_index, branch_result=branch_result)
            if not isinstance(branch_result, AbsenceRecord):
                # Checked as the branch ends, so that a refused result starts no further branch, as any failure of one does.
                self._refuse_undeclared_multiplicity(
                    branch_stuff=branch_result,
                    branch_pipe=sub_pipe,
                    branch_index=branch_index,
                    list_label=batch_params.input_list_label,
                    pipe_run_params=pipe_run_params,
                )
            elif item_end is ItemEnd.FAILED:
                if is_joining_lists:
                    # A pipe declaring a list has no slot to leave a gap in, so its failure is the batch's.
                    raise_missing_item_failure(
                        absence=branch_result,
                        preamble=f"Item {branch_index + 1} of '{batch_params.input_list_label}' gave no list because a pipe it ran failed",
                        giving_pipe_code=sub_pipe.code,
                        pipe_run_params=pipe_run_params,
                    )
                if is_giving_plain_list:
                    # The list this batch declares cannot hold the failure, so no further item is worth starting.
                    raise_missing_item_failure(
                        absence=branch_result,
                        preamble=(
                            f"Item {branch_index + 1} of '{batch_params.input_list_label}' gave nothing because a pipe it ran failed, "
                            f"and pipe '{self.code}' gives a list without missing items"
                        ),
                        giving_pipe_code=sub_pipe.code,
                        pipe_run_params=pipe_run_params,
                    )
                if is_failure_stopping_batch(absence=branch_result) and not is_stopped:
                    # Set in the item's own last step, before any other item starts, so a replay that sees the items end in
                    # the same order starts the same ones.
                    is_stopped = True
                    log.warning(
                        BATCH_STOPPED_MESSAGE,
                        fields={"pipe_code": self.code, "branch_pipe_code": sub_pipe.code, "branch_index": branch_index, "item_count": item_count},
                    )
            return branch_result, item_end

        # Build one factory per branch. Each factory but the first defers its working-memory deep copy until a slot of
        # gather_bounded's window takes it, so at most `max_concurrency` branch memories are made and alive at once.
        branch_factories: list[Callable[[], Awaitable[tuple[Stuff | AbsenceRecord | None, ItemEnd]]]] = []
        for branch_index, item in enumerate(input_content.items):
            # Register batch item extraction with graph tracer. A gap hands no stuff to its branch.
            if job_metadata.trace_context is not None and not isinstance(item, GapContent):
                tracer_manager = GraphTracerManager.get_instance()
                if tracer_manager is not None:
                    # Pass this PipeBatch's node_id so BATCH_ITEM edges can source from the controller
                    batch_controller_node_id = job_metadata.trace_context.parent_node_id
                    tracer_manager.register_batch_item_extraction(
                        lookup_key=job_metadata.trace_context.lookup_key,
                        list_stuff_code=input_stuff.stuff_code,
                        item_stuff_code=_branch_input_item_code(branch_index=branch_index),
                        item_index=branch_index,
                        batch_controller_node_id=batch_controller_node_id,
                    )

            branch_factories.append(functools.partial(_run_branch, branch_index=branch_index))

        # A sliding window: a branch starts as soon as any running branch ends, never waiting for a whole group to end.
        # Once a branch fails, its result refused included, no branch starts, the running ones finish, and the failure of the lowest index is raised.
        branch_ends = await gather_bounded(branch_factories, max_concurrency=max_concurrency)
        branch_results = [branch_result for branch_result, _ in branch_ends]
        item_ends = [item_end for _, item_end in branch_ends]

        output_items: list[StuffContent] = []
        # What each branch gave, by the place of its item in the batched list.
        branch_output_stuff_codes: dict[int, str] = {}
        gaps: dict[int, GapContent] = {}
        if not is_joining_lists:
            fail_batch_without_success(
                results=branch_results,
                ends=item_ends,
                batched_pipe_code=sub_pipe.code,
                list_label=batch_params.input_list_label,
                pipe_run_params=pipe_run_params,
            )
            gaps = make_gaps(results=branch_results, ends=item_ends, list_name=output_name or MAIN_STUFF_NAME, batched_pipe_code=sub_pipe.code)

        for branch_index, branch_result in enumerate(branch_results):
            if isinstance(branch_result, Stuff):
                if is_joining_lists:
                    # `_refuse_undeclared_multiplicity` let only a list through. The gaps it holds join with its items.
                    output_items.extend(cast("ListContent[StuffContent]", branch_result.content).items)
                else:
                    output_items.append(branch_result.content)
                branch_output_stuff_codes[branch_index] = branch_result.stuff_code
            elif branch_index in gaps:
                output_items.append(gaps[branch_index])

        list_content: ListContent[StuffContent] = ListContent(items=output_items)
        output_stuff = StuffFactory.make_stuff(
            concept=self.output.concept,
            content=list_content,
            name=output_name,
        )

        # The list holds each branch's result, or the items of the list it gave, which the run's graph records already: written
        # out once more, each is not counted against the repetition limits a second time. The items are named, never the
        # branches' lists, which the gathered list does not hold.
        if graph_values is not None:
            graph_values.admit_gathering(stuff=output_stuff, gathered=output_items)

        # Register batch aggregation with graph tracer
        if job_metadata.trace_context is not None:
            tracer_manager = GraphTracerManager.get_instance()
            if tracer_manager is not None:
                # Pass the PipeBatch's node_id (from trace_context.parent_node_id) so that
                # BATCH_AGGREGATE edges correctly target this PipeBatch node, not a parent
                # controller that may later finish and register as producer of the same output.
                # One edge per branch, from the result the branch gave, a list included, whatever number of items it added.
                batch_controller_node_id = job_metadata.trace_context.parent_node_id
                # Its index is the place of the branch's item in the batched list.
                for branch_index, item_stuff_code in branch_output_stuff_codes.items():
                    tracer_manager.register_batch_aggregation(
                        lookup_key=job_metadata.trace_context.lookup_key,
                        output_list_stuff_code=output_stuff.stuff_code,
                        item_stuff_code=item_stuff_code,
                        item_index=branch_index,
                        batch_controller_node_id=batch_controller_node_id,
                    )

        working_memory.set_new_main_stuff(
            stuff=output_stuff,
            name=output_name,
        )

        return PipeOutput(
            working_memory=working_memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

    def _refuse_undeclared_multiplicity(
        self, *, branch_stuff: "Stuff", branch_pipe: "PipeAbstract", branch_index: int, list_label: str, pipe_run_params: PipeRunParams
    ) -> None:
        """Refuse a branch's result that is one value where its pipe declares a list, or a list where it declares one value.

        No check before the run holds every pipe to the multiplicity it declares: a `PipeFunc` may return another value than its
        annotation says, and a `PipeSearch` gives one result whatever it declares. The batch joins or keeps a result as the
        pipe declares it, so such a value would have it store what its type denies, a list of lists among them.

        A pipe declaring one `Anything` or `Dynamic` may return a list, which is one item, and one value of a concept whose Python
        class is itself a list is one value (`is_list_of_values`).

        Raises:
            PipeRouterError: The refusal, coded `pipe.output_multiplicity` and located at the branch pipe, whose declaration the result
                contradicts, never at the batch, which for a step or a branch no author wrote.
        """
        is_list_declared = branch_pipe.output.is_multiple()
        branch_concept = branch_pipe.output.concept
        if not is_list_declared and branch_concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}:
            return
        is_list_returned = is_list_of_values(stuff=branch_stuff)
        if is_list_returned == is_list_declared:
            return
        declared_ref = branch_pipe.output.to_bundle_representation(relative_to_domain=branch_pipe.domain_code)
        declared_label, produced_label = ("a list", "a single value") if is_list_declared else ("a single value", "a list")
        produced_ref = StuffSpec(concept=branch_concept, multiplicity=None if is_list_declared else True).to_bundle_representation(
            relative_to_domain=branch_pipe.domain_code
        )
        msg = (
            f"Batched pipe '{branch_pipe.code}' declares its output as '{declared_ref}', {declared_label}, but its run on item "
            f"{branch_index + 1} of '{list_label}' returned {produced_label}. Declare its output as '{produced_ref}', as must the "
            f"inner pipe or the function's return type that gives it, or make it return {declared_label}."
        )
        raise_undeclared_multiplicity(
            message=msg, returning_pipe_code=branch_pipe.code, is_list_declared=is_list_declared, pipe_run_params=pipe_run_params
        )

    def _register_fan_out(self, *, job_metadata: JobMetadata, item_count: int, branch_pipe: "PipeAbstract") -> None:
        """Record the batch's width and the pipe each item runs, in its execution data and as its fan-out trace event."""
        execution_data_dict: dict[str, Any] = {
            "item_count": item_count,
            "branch_pipe_code": self.branch_pipe_code,
        }
        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)
        trace_node = self._trace_node(job_metadata=job_metadata)
        if trace_node is None:
            return
        trace_node.tracer_manager.register_batch_fan_out(
            lookup_key=trace_node.lookup_key,
            batch_node_id=trace_node.node_id,
            item_count=item_count,
            branch_pipe_code=branch_pipe.code,
            branch_pipe_ref=branch_pipe.pipe_ref,
            branch_pipe_type=branch_pipe.type,
        )

    @override
    async def _dry_run_controller_pipe(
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

    @override
    async def _validate_after_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass
