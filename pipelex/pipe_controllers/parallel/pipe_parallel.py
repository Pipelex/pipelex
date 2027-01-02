import builtins
import functools
from typing import TYPE_CHECKING, Any, Literal, cast, get_origin

from mthds.protocol.problem.registry import (
    CoreCode,
    MethodNameConflictConflict,
    MethodOptionalUnhandledSite,
    MethodOutputMultiplicityMismatchExpected,
)
from pydantic import PrivateAttr, ValidationError, field_validator
from typing_extensions import override

from pipelex import log
from pipelex.core.concepts.annotation_shapes import list_item_annotation, strip_optional
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.exceptions import ConceptValueError
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeRunError, PipeValidationError
from pipelex.core.pipes.inputs.exceptions import InputStuffSpecNotFoundError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import multiplicity_kind
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.exceptions import StuffFactoryError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import make_problem_item
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.graph.stuff_io_spec import make_stuff_io_spec
from pipelex.interpreter_hub import get_concept_library, get_optional_pipe, get_required_pipe
from pipelex.libraries.pipe.exceptions import PipeNotFoundError
from pipelex.pipe_controllers.absence_taint import (
    ForceConsumptionInfo,
    LiftableStepInfo,
    ParallelTaintAnalysis,
    asked_single_output_taint,
    is_plural_step_result,
    optional_input_taints,
    scan_taint_triggers,
)
from pipelex.pipe_controllers.batch.batch_contract import batched_pipe_refusal, failed_items_source
from pipelex.pipe_controllers.controller_walk_memo import ControllerWalkMemo, copy_of_needed_inputs, current_library_state, memo_for_walk
from pipelex.pipe_controllers.pipe_controller import PipeController
from pipelex.pipe_controllers.sub_pipe import SubPipe
from pipelex.pipe_machinery.memory_writes import MemoryWrite, SlotTaint
from pipelex.pipe_machinery.pipe_abstract import CompanionSlot
from pipelex.pipe_run.copied_values import count_copied_values
from pipelex.pipe_run.missing_item_failure import leave_gaps_out
from pipelex.pipe_run.pipe_run_budget import get_copied_values_tally
from pipelex.pipe_run.pipe_run_params import PipeRunParams, output_multiplicity_to_apply
from pipelex.system.invocation_path import branch_segment
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pipelex.core.stuffs.stuff import Stuff
    from pipelex.libraries.library_crate import LibraryCrate
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


class PipeParallel(PipeController):
    type: Literal["PipeParallel"] = "PipeParallel"

    parallel_sub_pipes: list[SubPipe]
    add_each_output: bool
    # What the parallel derived by walking its branches, kept for the state of the libraries it was derived in
    # (`ControllerWalkMemo`). An empty memo until the parallel derives something, never `None`: pydantic compares private
    # attributes, and every memo equals every other, so what the parallel derived never changes what it equals.
    _walk_memo: ControllerWalkMemo = PrivateAttr(default_factory=ControllerWalkMemo)

    def _current_walk_memo(self) -> ControllerWalkMemo:
        """The memo of what this parallel derived from the current pipe and concept libraries, a fresh one once either changed."""
        library_state = current_library_state()
        memo = self._walk_memo
        if not memo.is_valid_for(owner=self, library_state=library_state):
            memo = ControllerWalkMemo.make_for(owner=self, library_state=library_state)
            self._walk_memo = memo
        return memo

    @field_validator("parallel_sub_pipes", mode="before")
    @classmethod
    def validate_parallel_sub_pipes(cls, parallel_sub_pipes: list[SubPipe]) -> list[SubPipe]:
        seen_output_names: set[str] = set()
        for sub_pipe in parallel_sub_pipes:
            if not sub_pipe.output_name:
                msg = f"PipeParallel '{cls.code}' sub-pipe '{sub_pipe.pipe_code}' output name not specified"
                raise ValueError(msg)
            if sub_pipe.output_name in seen_output_names:
                msg = (
                    f"PipeParallel '{cls.code}' sub-pipe '{sub_pipe.pipe_code}' output name '{sub_pipe.output_name}' "
                    "is already used by another sub-pipe"
                )
                raise ValueError(msg)
            seen_output_names.add(sub_pipe.output_name)
        return parallel_sub_pipes

    @override
    def required_variables(self) -> set[str]:
        return set()

    @override
    def memory_writes(self, *, visited_pipes: set[str] | None = None) -> dict[str, MemoryWrite]:
        """Each branch's result, when the parallel adds each output: its branches run on copies of the memory, and only
        the results it adds come back to it, every one of them on every run, as a value or as the absence its branch
        resolved (`analyze_branch_taint`).
        """
        if not self.add_each_output:
            return {}
        if visited_pipes is None:
            visited_pipes = set()
        if self.visit_key in visited_pipes:
            return {}
        memo = memo_for_walk(pipe=self, memo=self._current_walk_memo(), visited_pipes=visited_pipes)
        if memo.memory_writes is not None:
            return dict(memo.memory_writes)
        memo.count_steps(nb_steps=len(self.parallel_sub_pipes))
        branch_taints = self._analyze_branch_taint(visited_pipes={*memo.stopping_keys, self.visit_key}, memo=memo).branch_taints
        branch_writes: dict[str, MemoryWrite] = {}
        for branch in self.parallel_sub_pipes:
            if not branch.output_name:
                continue
            branch_pipe = get_optional_pipe(pipe_code=branch.pipe_code)
            branch_writes[branch.output_name] = MemoryWrite(
                stuff_spec=self._branch_result_spec(branch=branch, branch_pipe=branch_pipe) if branch_pipe is not None else None,
                absence=branch_taints.get(branch.output_name),
            )
        memo.memory_writes = branch_writes
        return dict(branch_writes)

    def _branch_result_spec(self, *, branch: SubPipe, branch_pipe: "PipeAbstract") -> StuffSpec:
        """The spec of a branch's result, a branch batching over one of the parallel's own inputs, never over another branch's result."""
        list_spec = self.inputs.root.get(branch.batch_params.input_list_stuff_name) if branch.batch_params is not None else None
        return branch.result_spec(step_pipe=branch_pipe, may_batch_over_failed_items=list_spec is not None and list_spec.optional_items)

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        if visited_pipes is None:
            visited_pipes = set()

        # If we've already visited this pipe, stop recursion
        if self.visit_key in visited_pipes:
            return InputStuffSpecsFactory.make_empty()

        # Built once per state of the current libraries, so a branch pipe that several controllers reach is walked once
        # rather than once per path leading to it.
        memo = memo_for_walk(pipe=self, memo=self._current_walk_memo(), visited_pipes=visited_pipes)
        if memo.needed_inputs is not None:
            return copy_of_needed_inputs(needed_inputs=memo.needed_inputs)

        # Add this pipe to visited set for recursive calls
        visited_pipes_with_current = {*memo.stopping_keys, self.visit_key}

        needed_inputs = InputStuffSpecsFactory.make_empty()

        for sub_pipe in self.parallel_sub_pipes:
            pipe = get_required_pipe(pipe_code=sub_pipe.pipe_code, referring_pipe_code=self.code)
            # Use the centralized recursion detection
            pipe_needed_inputs = pipe.needed_inputs(visited_pipes=visited_pipes_with_current)
            memo.count_steps(nb_steps=1 + len(pipe_needed_inputs.root))
            if sub_pipe.batch_params:
                try:
                    stuff_spec = pipe_needed_inputs.get_required_stuff_spec(variable_name=sub_pipe.batch_params.input_item_stuff_name)
                except InputStuffSpecNotFoundError as exc:
                    msg = (
                        f"Batch input item named '{sub_pipe.batch_params.input_item_stuff_name}' is not "
                        f"in this Parallel Pipe '{self.code}' input requirements: {pipe_needed_inputs}"
                    )
                    raise PipeValidationError(message=msg).with_error_code(CoreCode.METHOD_WIRING_INVALID) from exc
                # A branch batches over a plain name only: a dotted `batch_over` is refused on a branch, since it binds.
                needed_inputs.add_stuff_spec(
                    variable_name=sub_pipe.batch_params.input_list_stuff_name,
                    concept=stuff_spec.concept,
                    multiplicity=True,
                )
                for input_name, stuff_spec in pipe_needed_inputs.items:
                    if input_name != sub_pipe.batch_params.input_item_stuff_name:
                        needed_inputs.add_stuff_spec(
                            variable_name=input_name,
                            concept=stuff_spec.concept,
                            multiplicity=stuff_spec.multiplicity,
                            presence=stuff_spec.presence,
                            optional_items=stuff_spec.optional_items,
                        )
            else:
                for input_name, stuff_spec in pipe_needed_inputs.items:
                    needed_inputs.add_stuff_spec(
                        variable_name=input_name,
                        concept=stuff_spec.concept,
                        multiplicity=stuff_spec.multiplicity,
                        presence=stuff_spec.presence,
                        optional_items=stuff_spec.optional_items,
                    )
        memo.needed_inputs = copy_of_needed_inputs(needed_inputs=needed_inputs)
        return needed_inputs

    @override
    def validate_inputs_static(self):
        pass

    @override
    def validate_inputs_with_library(self):
        """Hold each batched branch's pipe to what a batch asks of the pipe it runs."""
        for sub_pipe in self.parallel_sub_pipes:
            if sub_pipe.batch_params is None:
                continue
            branch_pipe = get_required_pipe(pipe_code=sub_pipe.pipe_code, referring_pipe_code=self.code)
            batch_refusal = batched_pipe_refusal(
                calling_pipe=self, batch_label=f"branch '{sub_pipe.output_name}'", batched_pipe=branch_pipe, batch_params=sub_pipe.batch_params
            )
            if batch_refusal is not None:
                raise batch_refusal

    @override
    def validate_output_static(self):
        if self.output.multiplicity is not None:
            msg = (
                f"PipeParallel '{self.code}' output must not declare a multiplicity: "
                "a parallel combination is a named composite, never a list (a list aggregation is PipeBatch's shape)."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                domain_code=self.domain_code,
                pipe_code=self.code,
            ).with_params(declared=multiplicity_kind(multiplicity=self.output.multiplicity), expected=MethodOutputMultiplicityMismatchExpected.SINGLE)
        output_concept = self.output.concept
        if Concept.is_native_concept(concept=output_concept):
            native_code = NativeConceptCode(output_concept.code)
            if not native_code.is_composite:
                msg = (
                    f"PipeParallel '{self.code}' output '{output_concept.concept_ref}' is invalid: "
                    "the output of a parallel must be 'Composite' or a structured concept whose fields "
                    "correspond to the branch result names."
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    provided_concept_code=output_concept.concept_ref,
                ).with_params(declared=output_concept.concept_ref, expected=[NativeConceptCode.COMPOSITE.concept_ref], pipe_type=self.type)

    @override
    def validate_output_with_library(self):
        """Check that the declared output structure can hold the branch results.

        The declared output is either `Composite` (the untyped composition vehicle — accepts any
        branch names) or a structured concept whose fields are compatible with the branch `result`
        names: required fields ⊆ result names, result names ⊆ declared fields. This turns the
        runtime combine failure into an author-time error surfaced by `/validate`.
        """
        try:
            structure_class = get_concept_library().get_structure_class(concept=self.output.concept)
        except ConceptValueError as exc:
            # A plain ValueError would escape the /validate sweep and abort the whole bundle;
            # convert it so this pipe alone is reported as failed.
            msg = (
                f"PipeParallel '{self.code}' output '{self.output.concept.concept_ref}' has no registered "
                f"structure class ('{self.output.concept.structure_class_name}'): {exc}"
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
            ).with_params(declared=self.output.concept.concept_ref, expected=[NativeConceptCode.COMPOSITE.concept_ref], pipe_type=self.type) from exc
        if issubclass(structure_class, CompositeContent):
            return

        result_names = {sub_pipe.output_name for sub_pipe in self.parallel_sub_pipes if sub_pipe.output_name}
        declared_fields = set(structure_class.model_fields.keys())
        required_fields = {field_name for field_name, field_info in structure_class.model_fields.items() if field_info.is_required()}

        missing_required_fields = required_fields - result_names
        if missing_required_fields:
            msg = (
                f"PipeParallel '{self.code}' output '{self.output.concept.concept_ref}' requires field(s) "
                f"{sorted(missing_required_fields)} that no branch produces. Branch result names: {sorted(result_names)}. "
                "Each required field of the output structure must match a branch result name."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
                variable_names=sorted(missing_required_fields),
            ).with_params(declared=self.output.concept.concept_ref, expected=[NativeConceptCode.COMPOSITE.concept_ref], pipe_type=self.type)

        extraneous_result_names = result_names - declared_fields
        if extraneous_result_names:
            msg = (
                f"PipeParallel '{self.code}' output '{self.output.concept.concept_ref}' has no field for branch "
                f"result(s) {sorted(extraneous_result_names)}. Declared fields: {sorted(declared_fields)}. "
                "Every branch result name must match a field of the output structure, or use 'Composite' "
                "as the output for an untyped composition."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
                variable_names=sorted(extraneous_result_names),
            ).with_params(declared=self.output.concept.concept_ref, expected=[NativeConceptCode.COMPOSITE.concept_ref], pipe_type=self.type)

        self._validate_branch_output_types(structure_class=structure_class)
        self._refuse_failed_items_in_fields()

        # D11 static rule: a REQUIRED field cannot be fed by a maybe-absent branch — absorption
        # (field-level None) only exists for non-required fields. The runtime guard in
        # `_run_branches_and_combine` is the belt-and-suspenders for this check.
        branch_taints = self.analyze_branch_taint().branch_taints
        for sub_pipe in self.parallel_sub_pipes:
            result_name = sub_pipe.output_name
            if not result_name:
                continue
            branch_taint = branch_taints.get(result_name)
            if branch_taint is None:
                continue
            field_info = structure_class.model_fields.get(result_name)
            if field_info is not None and field_info.is_required():
                msg = (
                    f"PipeParallel '{self.code}': branch '{sub_pipe.pipe_code}' may resolve absent "
                    f"({branch_taint.describe()}), but field '{result_name}' of output "
                    f"'{self.output.concept.concept_ref}' is required. Make the field optional "
                    f"(required = false) or sink the absence upstream (a `?` input on the branch path)."
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    provided_concept_code=self.output.concept.concept_ref,
                    variable_names=[result_name],
                ).with_params(input=result_name, site=MethodOptionalUnhandledSite.PARALLEL_BRANCH)

    def _refuse_failed_items_in_fields(self) -> None:
        """Refuse a branch's list that may hold failed items: a field of a structure cannot hold a gap.

        Raises:
            PipeValidationError: ``OPTIONAL_NOT_HANDLED`` at the site ``parallel_branch``, naming the branch and the way out.
        """
        for branch in self.parallel_sub_pipes:
            branch_pipe = get_required_pipe(pipe_code=branch.pipe_code, referring_pipe_code=self.code)
            if not branch.output_name or not self._branch_result_spec(branch=branch, branch_pipe=branch_pipe).optional_items:
                continue
            output_ref = self.output.to_bundle_representation(relative_to_domain=self.domain_code)
            source: str
            if branch.batch_params is not None:
                source = failed_items_source(batched_pipe=branch_pipe, batch_label=f"branch '{branch.output_name}'")
            else:
                given_ref = branch_pipe.output.to_bundle_representation(relative_to_domain=branch_pipe.domain_code)
                source = f"its pipe '{branch_pipe.code}' declares its output '{given_ref}'"
            msg = (
                f"PipeParallel '{self.code}' puts the result of branch '{branch.output_name}' in a field of its output '{output_ref}', but that "
                f"list may hold failed items, which a field cannot show: {source}. Declare the output of '{self.code}' as "
                f"'{NativeConceptCode.COMPOSITE}' with `add_each_output = true`, then build the '{output_ref}' with a PipeCompose that declares "
                f"'{branch.output_name}' as a plain list, which reads the items that exist."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.OPTIONAL_NOT_HANDLED,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
                variable_names=[branch.output_name],
            ).with_params(input=branch.output_name, site=MethodOptionalUnhandledSite.PARALLEL_BRANCH)

    @override
    def walk_for_runs(self) -> None:
        """A run also reads the absence-taint walk of the branches, which the validation makes only for a structured output."""
        super().walk_for_runs()
        self.analyze_branch_taint()

    def analyze_branch_taint(self) -> ParallelTaintAnalysis:
        """Static taint over the branches (D6): which branch results are maybe-absent.

        Within the parallel's frame, the maybe-absent slots are exactly its own `?`-declared
        inputs (a tainted slot declared plain at the parallel's boundary lifts the whole
        parallel — the enclosing controller's concern, not this walk's). A branch is
        maybe-absent when it is liftable (a plain input fed by an optional input of the
        parallel), when its pipe declares an optional output, or when it asks one value of a
        controller that may give none (`asked_single_output_taint`); a plural branch result is
        never maybe-absent, since a list may hold gaps but is never absent itself (D4).
        """
        return self._analyze_branch_taint(visited_pipes=None, memo=None)

    def _analyze_branch_taint(self, *, visited_pipes: set[str] | None, memo: ControllerWalkMemo | None) -> ParallelTaintAnalysis:
        """The taint walk of the branches (`analyze_branch_taint`).

        Args:
            visited_pipes: The recursion guard of the walk this one runs inside, `memory_writes`'s, handed to each branch's
                needed inputs and to the pipe it asks for one value; `None` for a walk of its own.
            memo: The memo `memory_writes` derives the walk for, which counts what it reads; `None` for a walk of its own.
        """
        input_taints = optional_input_taints(pipe=self)
        branch_taints: dict[str, SlotTaint] = {}
        liftable_steps: list[LiftableStepInfo] = []
        force_consumptions: list[ForceConsumptionInfo] = []
        for sub_pipe in self.parallel_sub_pipes:
            branch_pipe = get_optional_pipe(pipe_code=sub_pipe.pipe_code)
            if branch_pipe is None:
                continue
            trigger_scan = scan_taint_triggers(branch_pipe, slot_taints=input_taints, visited_pipes=visited_pipes, memo=memo)
            for asserting_name in trigger_scan.asserting_force_names:
                force_consumptions.append(
                    ForceConsumptionInfo(
                        within_pipe_ref=self.pipe_ref, pipe_ref=branch_pipe.pipe_ref, variable_name=asserting_name, is_asserting=True
                    )
                )
            for redundant_name in trigger_scan.redundant_force_names:
                force_consumptions.append(
                    ForceConsumptionInfo(
                        within_pipe_ref=self.pipe_ref, pipe_ref=branch_pipe.pipe_ref, variable_name=redundant_name, is_asserting=False
                    )
                )
            if trigger_scan.trigger_names and trigger_scan.trigger_taint is not None:
                liftable_steps.append(
                    LiftableStepInfo(
                        within_pipe_ref=self.pipe_ref,
                        pipe_ref=branch_pipe.pipe_ref,
                        trigger_variable_names=trigger_scan.trigger_names,
                        absence_source=trigger_scan.trigger_taint.source,
                    ),
                )
            if not sub_pipe.output_name:
                continue
            if is_plural_step_result(
                branch_pipe, step_output_multiplicity=sub_pipe.output_multiplicity, has_batch_params=sub_pipe.batch_params is not None
            ):
                continue
            if trigger_scan.trigger_names and trigger_scan.trigger_taint is not None:
                branch_taints[sub_pipe.output_name] = trigger_scan.trigger_taint.carried_on(
                    step=(
                        f"branch '{branch_pipe.code}' may be skipped when '{trigger_scan.trigger_names[0]}' is absent"
                        f" → result '{sub_pipe.output_name}'"
                    )
                )
            elif branch_pipe.output.presence.is_optional:
                branch_taints[sub_pipe.output_name] = SlotTaint(
                    source=f"optional output of branch pipe '{branch_pipe.code}' (result '{sub_pipe.output_name}')",
                    origin_slot_name=sub_pipe.output_name,
                )
            else:
                asked_taint = asked_single_output_taint(
                    called_pipe=branch_pipe,
                    is_one_value_asked=sub_pipe.output_multiplicity is not None,
                    slot_taints=input_taints,
                    output_slot_name=sub_pipe.output_name,
                    visited_pipes=visited_pipes or {self.visit_key},
                    memo=memo,
                )
                if asked_taint is not None:
                    branch_taints[sub_pipe.output_name] = asked_taint
        return ParallelTaintAnalysis(
            branch_taints=branch_taints,
            liftable_steps=tuple(liftable_steps),
            force_consumptions=tuple(force_consumptions),
        )

    @override
    def lifted_companion_slots(self) -> list[CompanionSlot]:
        """The slots the base class derives from `memory_writes`, each credited to the branch pipe producing it.

        When an `add_each_output` parallel is lifted, every branch result slot it would have written is resolved, a recorded
        absence for a single result and an empty list for a plural one (D4), exactly the names its caller's analyses count as
        stored, a branch whose pipe does not resolve included, which is credited to the pipe its branch names.
        """
        producing_pipe_codes: dict[str, str] = {}
        for branch in self.parallel_sub_pipes:
            if branch.output_name:
                branch_pipe = get_optional_pipe(pipe_code=branch.pipe_code)
                producing_pipe_codes[branch.output_name] = branch_pipe.code if branch_pipe is not None else branch.pipe_code
        return [
            companion_slot._replace(producing_pipe_code=producing_pipe_codes.get(companion_slot.slot_name, companion_slot.producing_pipe_code))
            for companion_slot in super().lifted_companion_slots()
        ]

    # Note: builtins.type because the `type: Literal["PipeParallel"]` field shadows the
    # builtin in this class body, where signature annotations are evaluated.
    def _validate_branch_output_types(self, *, structure_class: builtins.type[StuffContent]) -> None:
        """Check each branch's output concept against its target field's content class.

        Compatibility is conceptual, not type equality: a branch fits a field when its
        output concept's structure class IS the field's content class or a subclass of
        it — refinement is honored structurally because a refining concept's generated
        class inherits from the refined concept's class (e.g. refines-Text ⇒ subclass
        of TextContent). This is exactly the relation pydantic accepts when
        `StuffFactory.combine_stuffs()` validates the combined content at run time, so
        the check turns that runtime failure into an author-time `/validate` error.

        Conservative by design: fields whose annotation is not a plain StuffContent
        subclass (primitives from .mthds-generated structures, Optionals, unions) and
        branches whose RESOLVED result is plural are skipped rather than guessed at.
        """
        for sub_pipe in self.parallel_sub_pipes:
            if not sub_pipe.output_name or sub_pipe.output_name not in structure_class.model_fields:
                continue
            field_annotation = structure_class.model_fields[sub_pipe.output_name].annotation
            if not isinstance(field_annotation, type) or not issubclass(field_annotation, StuffContent):
                continue
            branch_pipe = get_required_pipe(pipe_code=sub_pipe.pipe_code, referring_pipe_code=self.code)
            if output_multiplicity_to_apply(
                base_multiplicity=branch_pipe.output.multiplicity,
                override_multiplicity=sub_pipe.output_multiplicity,
            ).is_multiple_outputs_enabled:
                # A list-producing branch combines as a ListContent, not as the item class. Plurality
                # is the run path's answer (declaration + step override), not the declaration alone:
                # a `nb_output = 1` step on a plural branch yields the single form, and reading only
                # the declaration would skip a check the runtime then fails in `combine_stuffs`.
                continue
            try:
                branch_structure_class = get_concept_library().get_structure_class(concept=branch_pipe.output.concept)
            except ConceptValueError as exc:
                # Same conversion as the output lookup above: keep the failure per-pipe.
                msg = (
                    f"PipeParallel '{self.code}' branch '{sub_pipe.pipe_code}' output "
                    f"'{branch_pipe.output.concept.concept_ref}' has no registered structure class "
                    f"('{branch_pipe.output.concept.structure_class_name}'): {exc}"
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    provided_concept_code=branch_pipe.output.concept.concept_ref,
                    variable_names=[sub_pipe.output_name],
                ).with_params(
                    declared=branch_pipe.output.concept.concept_ref, expected=_concepts_held_as(content_class=field_annotation), pipe_type=self.type
                ) from exc
            if not issubclass(branch_structure_class, field_annotation):
                msg = (
                    f"PipeParallel '{self.code}' branch '{sub_pipe.pipe_code}' produces "
                    f"'{branch_pipe.output.concept.concept_ref}' (structure '{branch_structure_class.__name__}') for result "
                    f"'{sub_pipe.output_name}', but field '{sub_pipe.output_name}' of output "
                    f"'{self.output.concept.concept_ref}' expects '{field_annotation.__name__}'. "
                    "The branch output concept must match the field's content class or refine a concept that does."
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    provided_concept_code=branch_pipe.output.concept.concept_ref,
                    variable_names=[sub_pipe.output_name],
                ).with_params(
                    declared=branch_pipe.output.concept.concept_ref, expected=_concepts_held_as(content_class=field_annotation), pipe_type=self.type
                )

    @override
    def traced_branch_count(self) -> int:
        return len(self.parallel_sub_pipes)

    @override
    def pipe_dependencies(self) -> set[str]:
        return {sub_pipe.pipe_code for sub_pipe in self.parallel_sub_pipes}

    async def _run_branches_and_combine(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None,
        library_crate: "LibraryCrate | None",
    ) -> PipeOutput:
        """Run all branches on deep copies of the memory, then always combine their outputs.

        Shared by live and dry run: the sub-pipes' own run_pipe dispatch honors the run mode,
        so live and dry runs stamp the same combined main stuff shape.
        """
        # A requested final_stuff_code applies to this pipe's own final output — the COMBINED
        # stuff (e.g. PipeBatch pre-allocates it so its aggregated item identity matches the
        # branch's final output in the graph). Capture it and clear it before fanning out, so the
        # branch runs (which deep-copy the params) don't stamp it on their own outputs.
        final_stuff_code = pipe_run_params.final_stuff_code
        pipe_run_params.final_stuff_code = None

        # The parallel records how many branches it runs, and how it combines them, as it starts, before any branch runs.
        execution_data_dict: dict[str, Any] = {
            "branch_count": self.traced_branch_count(),
            "add_each_output": self.add_each_output,
            "combined_output_concept": self.output.concept.concept_ref,
        }
        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)

        branch_count = len(self.parallel_sub_pipes)
        memory_values = count_copied_values(value=working_memory)
        copied_values_tally = get_copied_values_tally()
        copied_values_tally.ask_to_fan_out(branch_count=branch_count, copied_values=[memory_values] * branch_count)

        graph_values = GraphTracerManager.graph_values_recorded_under(trace_context=job_metadata.trace_context)

        async def _run_branch(*, branch_index: int) -> "Stuff | AbsenceRecord":
            """Run one branch and keep only what the parallel combines: its main stuff or its recorded absence.

            The branch's working memory, with every intermediate value its steps added, is dropped as soon as the branch ends.
            """
            sub_pipe = self.parallel_sub_pipes[branch_index]
            # The count this pipe's caller asks for is asked of the combined output, which no branch gives.
            branch_run_params = pipe_run_params.make_deep_copy()
            branch_run_params.output_multiplicity = None
            with copied_values_tally.live_branch(copied_values=memory_values):
                # Held here until the branch ends, since the graph's values know the copy by it.
                branch_memory = working_memory.make_deep_copy()
                if graph_values is not None:
                    graph_values.note_memory_copy(memory=working_memory, copied_memory=branch_memory)
                pipe_output = await sub_pipe.run_pipe(
                    calling_pipe_code=self.code,
                    job_metadata=job_metadata.for_child_at(segment=branch_segment(branch_number=branch_index + 1), run_mode=pipe_run_params.run_mode),
                    working_memory=branch_memory,
                    sub_pipe_run_params=branch_run_params,
                    library_crate=library_crate,
                )
                return pipe_output.working_memory.resolve_main_stuff()

        # Each branch's pipe is named by its invocation path, whose `branch_<n>` segment numbers the branches from 1 in
        # the order they are declared; a branch that batches runs as the PipeBatch made for it, at that segment.
        branch_factories: list[Callable[[], Awaitable[Stuff | AbsenceRecord]]] = [
            functools.partial(_run_branch, branch_index=branch_index) for branch_index in range(branch_count)
        ]

        # Every branch starts at once. When one fails, its siblings still running are awaited to their end before the
        # failure of the lowest branch is raised, as a PipeBatch does with its items: no branch is left at work past this
        # pipe, so none outlives the run that started it, whose teardown follows the failure.
        branch_results = await gather_bounded(branch_factories, max_concurrency=None)

        structure_class = get_concept_library().get_structure_class(concept=self.output.concept)
        seen_output_names: set[str] = set()
        output_stuffs: dict[str, Stuff] = {}
        output_stuff_contents: dict[str, StuffContent] = {}

        for output_index, branch_resolved in enumerate(branch_results):
            sub_pipe_output_name = branch_output_name(
                pipe_code=self.code,
                sub_pipe=self.parallel_sub_pipes[output_index],
                seen_output_names=seen_output_names,
                run_mode=pipe_run_params.run_mode,
            )
            seen_output_names.add(sub_pipe_output_name)
            if isinstance(branch_resolved, AbsenceRecord):
                # Combine under absence (D11): a required structured field cannot be fed a hole —
                # typed error (statically unreachable once Step D's taint pass lands). Otherwise the
                # absent component is omitted from the combine — a non-required structured field
                # absorbs it as field-level None — and a ledger note keeps observability.
                if not issubclass(structure_class, CompositeContent):
                    field_info = structure_class.model_fields.get(sub_pipe_output_name)
                    if field_info is not None and field_info.is_required():
                        sub_pipe_code = self.parallel_sub_pipes[output_index].pipe_code
                        msg = (
                            f"PipeParallel '{self.code}': branch '{sub_pipe_code}' resolved absent "
                            f"({branch_resolved.reason}), but field '{sub_pipe_output_name}' of output "
                            f"'{self.output.concept.concept_ref}' is required. Make the field optional "
                            f"(required = false) or sink the absence upstream (a `?` input on the branch path)."
                        )
                        raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code).with_error_code(
                            CoreCode.METHOD_OPTIONAL_UNHANDLED
                        )
                if self.add_each_output:
                    # Branch results are parent slots only under add_each_output — same gate as the
                    # present arm below and as lifted_companion_slots(). Writing the record without
                    # the gate would clobber an unrelated same-named parent value.
                    branch_record = (
                        branch_resolved
                        if branch_resolved.variable_name == sub_pipe_output_name
                        else branch_resolved.model_copy(update={"variable_name": sub_pipe_output_name})
                    )
                    # Resolution, not a note: a stale value under the result name must not outrank it.
                    working_memory.record_resolved_absence(branch_record)
                log.verbose(f"PipeParallel '{self.code}': branch result '{sub_pipe_output_name}' is absent, omitted from the combine")
                continue
            output_stuff = branch_resolved
            if self.add_each_output:
                working_memory.add_new_stuff(name=sub_pipe_output_name, stuff=output_stuff)
            output_stuffs[sub_pipe_output_name] = output_stuff
            output_content = output_stuff.content
            if output_stuff.is_list and not issubclass(structure_class, CompositeContent):
                # A field cannot show a gap, while a composite holds each branch's list as the branch gave it.
                output_content = leave_gaps_out(
                    content=cast("ListContent[StuffContent]", output_content),
                    list_label=f"the result '{sub_pipe_output_name}' of pipe '{self.code}'",
                    giving_pipe_code=self.parallel_sub_pipes[output_index].pipe_code,
                    pipe_run_params=pipe_run_params,
                )
            output_stuff_contents[sub_pipe_output_name] = output_content

        # Always combine the branch outputs into the declared output concept and stamp it as main stuff:
        # a pipe run always resolves its declared output — the combine is the parallel's value arm.
        try:
            combined_output_stuff = StuffFactory.combine_stuffs(
                concept=self.output.concept,
                stuff_contents=output_stuff_contents,
                name=output_name,
                code=final_stuff_code,
            )
        except StuffFactoryError as exc:
            # The combine validates the branch results against this parallel's declared output, and
            # the caller's method sets both: which branch feeds which field, what each branch
            # produces and whether it produces a list. A mismatch (a list branch feeding a single
            # field, a concept its field does not accept, a required field no branch feeds) is the
            # caller's to fix, and the message names only the output concept, the result name and
            # the combined fields' validation errors.
            # The output concept as the author writes it in this bundle, in the next step as in the restatement below.
            output_concept_ref = self._concept_ref_for_message(concept=self.output.concept, package_alias=None)
            # When the refusal is a branch whose multiplicity differs from its field's, say which one to change;
            # any other refusal leaves as it came, coded as an output that does not fit its concept.
            next_steps = self._multiplicity_next_steps(structure_class=structure_class, output_stuffs=output_stuffs)
            if not next_steps:
                # The combine's own message can quote a structure class's validator, which a deployment may have
                # written: it stays the operator's, and the caller reads the code's sentence over the refused fields.
                # A refusal of the whole structure, such as a model validator's, names no field: the caller reads the
                # fields the branches fed, which the refusal is about together.
                refused_field_names = _refused_field_names(exc=exc)
                exc.with_error_code(CoreCode.PIPE_OUTPUT_INVALID).with_params(
                    output_concept=output_concept_ref,
                    fields=sorted(refused_field_names if refused_field_names is not None else output_stuff_contents),
                )
                raise
            lead = f"PipeParallel '{self.code}' cannot combine its branch results into its output '{output_concept_ref}'."
            message_parts = [lead, *next_steps.values()]
            # Keep what the combine said about every other field it refused, so a second fault is not hidden
            # behind the multiplicity one.
            refused_fields = _refused_field_names(exc=exc)
            if refused_fields is None or refused_fields - next_steps.keys():
                message_parts.append(f"The combine also reported: {exc.message}")
            # A StuffFactoryError raised from the combine's own: a run failure is reported as its root fault, and
            # of two faults of the same class on the chain the outer one, which restates the inner with a remedy,
            # is that root (see `pipe_run.located_failure.find_root_fault`), so every surface reports this one.
            # It is the method's fault like the refusal it restates: its sentence names the first branch to change, and
            # when several branches differ from their fields, its items name each one, so no branch to change is hidden.
            multiplicity_params = {result_name: self._multiplicity_params(result_stuff=output_stuffs[result_name]) for result_name in next_steps}
            first_result_name = next(iter(next_steps))
            multiplicity_refusal = (
                StuffFactoryError(" ".join(message_parts))
                .with_error_code(CoreCode.PIPE_OUTPUT_MULTIPLICITY)
                .with_params(output=first_result_name, **multiplicity_params[first_result_name])
            )
            if len(next_steps) > 1:
                multiplicity_refusal.with_items(
                    items=[
                        make_problem_item(
                            code=CoreCode.PIPE_OUTPUT_MULTIPLICITY,
                            params={"pipe": self.code, "output": result_name, **branch_params},
                        )
                        for result_name, branch_params in multiplicity_params.items()
                    ]
                )
            raise multiplicity_refusal from exc
        # The combination holds each branch's result, which the run's graph records already: written out once more,
        # each is not counted against the repetition limits a second time.
        if graph_values is not None:
            graph_values.admit_gathering(stuff=combined_output_stuff, gathered=list(output_stuff_contents.values()))
        working_memory.set_new_main_stuff(
            stuff=combined_output_stuff,
            name=output_name,
        )

        # Register parallel combine edges BEFORE register_branch_outputs, because
        # register_parallel_combine snapshots the original branch producers from
        # _stuff_producer_map before register_controller_output overrides them
        self._register_parallel_combine_with_graph_tracer(
            job_metadata=job_metadata,
            combined_stuff=combined_output_stuff,
            branch_stuffs=output_stuffs,
        )

        # Register branch outputs with graph tracer so DATA edges flow from PipeParallel to downstream consumers
        self._register_branch_outputs_with_graph_tracer(
            job_metadata=job_metadata,
            output_stuffs=output_stuffs,
        )

        return PipeOutput(
            working_memory=working_memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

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
        return await self._run_branches_and_combine(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
            library_crate=library_crate,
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
        # Validate that all sub-pipes exist before dispatching the dry branches
        for sub_pipe in self.parallel_sub_pipes:
            try:
                get_required_pipe(pipe_code=sub_pipe.pipe_code, referring_pipe_code=self.code)
            except PipeNotFoundError as exc:
                msg = f"Dry run failed for pipe '{self.code}' (PipeParallel): sub-pipe '{sub_pipe.pipe_code}' not found"
                raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code) from exc

        return await self._run_branches_and_combine(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
            library_crate=library_crate,
        )

    @staticmethod
    def _multiplicity_params(*, result_stuff: "Stuff") -> dict[str, str]:
        """The multiplicity a branch result produced, and the one its field declares, which differs from it."""
        if result_stuff.is_list:
            return {"declared": "single", "produced": "list"}
        return {"declared": "list", "produced": "single"}

    def _multiplicity_next_steps(self, *, structure_class: builtins.type[StuffContent], output_stuffs: "dict[str, Stuff]") -> dict[str, str]:
        """Say, for each branch whose result and field differ only in multiplicity, which one to change.

        Called only after ``StuffFactory.combine_stuffs`` has refused the combination, to explain that
        refusal: it refuses nothing itself. Returns one sentence per result name it can explain.

        A branch result is a list when its content is a ``ListContent``. A field holds a list when its
        annotation, an ``X | None`` peeled, is a ``list[...]`` of content classes, and holds one item when it
        is any other content class. Every other field, a primitive list, a Python-authored ``ListContent``,
        a union or a dict, gets no sentence, and neither does a branch whose concept has no structure class
        or does not fit the field's item class: changing a multiplicity would not make those combine.

        The sentences quote with single quotes only: the dry run carries them inside a representation that
        would escape every single quote of a message that also held a double one.
        """
        if issubclass(structure_class, CompositeContent):
            return {}
        output_concept_ref = self._concept_ref_for_message(concept=self.output.concept, package_alias=None)
        next_steps: dict[str, str] = {}
        for sub_pipe in self.parallel_sub_pipes:
            result_name = sub_pipe.output_name
            if not result_name or result_name not in output_stuffs or result_name not in structure_class.model_fields:
                continue
            field_annotation, _ = strip_optional(annotation=structure_class.model_fields[result_name].annotation)
            field_item_class: Any
            is_field_plural: bool
            if get_origin(field_annotation) is list:
                is_field_plural = True
                field_item_class = list_item_annotation(annotation=field_annotation)
            elif isinstance(field_annotation, type) and issubclass(field_annotation, ListContent):
                # A Python-authored ListContent field: its item class is not read here, so whether a
                # multiplicity change would make the branch fit cannot be told, and no advice is given.
                continue
            elif isinstance(field_annotation, type) and issubclass(field_annotation, StuffContent):
                is_field_plural = False
                field_item_class = field_annotation
            else:
                continue
            branch_stuff = output_stuffs[result_name]
            is_branch_plural = branch_stuff.is_list
            if is_branch_plural == is_field_plural:
                continue
            # The advice is given only when the branch's concept fits the field's item class, so a field
            # whose items are not concept contents (a primitive list, a Python-authored ListContent) gets none.
            if not isinstance(field_item_class, type) or not issubclass(field_item_class, StuffContent):
                continue
            if not branch_stuff.concept.declares_a_structure_class:
                continue
            branch_item_class = get_concept_library().get_structure_class(concept=branch_stuff.concept)
            if not issubclass(branch_item_class, field_item_class):
                continue
            package_alias = (
                QualifiedRef.split_cross_package_ref(sub_pipe.pipe_code).alias if QualifiedRef.has_cross_package_prefix(sub_pipe.pipe_code) else None
            )
            item_concept_ref = self._concept_ref_for_message(concept=branch_stuff.concept, package_alias=package_alias)
            branch_ref = self._pipe_ref_for_message(pipe_ref=sub_pipe.pipe_code)
            # A multiplicity set on the branch itself (nb_output, multiple_output, batch_over) overrides the
            # pipe's declared output, so the branch alternative names that setting rather than the pipe's output.
            branch_alternative: str
            if sub_pipe.output_multiplicity is not None or sub_pipe.batch_params is not None:
                branch_alternative = (
                    f"or change the nb_output, multiple_output or batch_over that branch '{branch_ref}' sets in the parallel's branches"
                )
            elif is_branch_plural:
                branch_alternative = f"or make branch '{branch_ref}' output a single '{item_concept_ref}'"
            else:
                branch_alternative = f"or make branch '{branch_ref}' output '{item_concept_ref}[]'"
            if is_branch_plural:
                next_steps[result_name] = (
                    f"Branch '{branch_ref}' gives result '{result_name}' as a list, '{item_concept_ref}[]', but field "
                    f"'{result_name}' of '{output_concept_ref}' holds a single item. Declare the field as a list in the structure "
                    f"of '{output_concept_ref}', with type 'list', item_type 'concept' and item_concept_ref '{item_concept_ref}', "
                    f"{branch_alternative}."
                )
            else:
                next_steps[result_name] = (
                    f"Branch '{branch_ref}' gives result '{result_name}' as a single '{item_concept_ref}', but field "
                    f"'{result_name}' of '{output_concept_ref}' holds a list. Declare the field as a single concept in the "
                    f"structure of '{output_concept_ref}', with type 'concept' and concept_ref '{item_concept_ref}', "
                    f"{branch_alternative}."
                )
        return next_steps

    def _pipe_ref_for_message(self, *, pipe_ref: str) -> str:
        """A branch pipe as the author writes it in this parallel's bundle: its bare code in the parallel's own
        domain, its full ref otherwise.
        """
        own_domain_prefix = f"{self.domain_code}."
        if pipe_ref.startswith(own_domain_prefix):
            return pipe_ref.removeprefix(own_domain_prefix)
        return pipe_ref

    def _concept_ref_for_message(self, *, concept: Concept, package_alias: str | None) -> str:
        """A concept as the author writes it in this parallel's bundle: its bare code in the parallel's own
        domain, its ref behind the package alias when it comes from a dependency, its full ref otherwise.
        """
        if concept.domain_code == self.domain_code:
            return concept.code
        if package_alias is not None and not Concept.is_native_concept(concept):
            return f"{package_alias}->{concept.concept_ref}"
        return concept.concept_ref

    def _register_branch_outputs_with_graph_tracer(
        self,
        *,
        job_metadata: JobMetadata,
        output_stuffs: dict[str, "Stuff"],
    ) -> None:
        """Register branch outputs with the graph tracer.

        This re-registers each branch output's stuff_code as produced by the PipeParallel
        node, overriding the sub-pipe's registration so that DATA edges flow from
        PipeParallel to downstream consumers.

        Args:
            job_metadata: The job metadata containing trace context.
            output_stuffs: Mapping of output_name to the branch output Stuff.
        """
        trace_context = job_metadata.trace_context
        if trace_context is None:
            return
        # E1: in costs-only mode the GraphSpec is never assembled, so skip the controller-output
        # registration entirely — its IOSpec payloads (smart_dump / rendered_pretty_*) would be built
        # then discarded. The node ids minted by on_pipe_start are unaffected.
        if not trace_context.emit_graph_events:
            return
        tracer_manager = GraphTracerManager.get_instance()
        if tracer_manager is None or trace_context.parent_node_id is None:
            return
        graph_values = tracer_manager.graph_values_of(lookup_key=trace_context.lookup_key)
        for output_name_key, output_stuff in output_stuffs.items():
            output_spec = make_stuff_io_spec(
                name=output_name_key,
                stuff=output_stuff,
                include_data=trace_context.data_inclusion.stuff_json_content,
                is_output=True,
                graph_values=graph_values,
            )
            tracer_manager.register_controller_output(
                lookup_key=trace_context.lookup_key,
                node_id=trace_context.parent_node_id,
                output_spec=output_spec,
            )

    def _register_parallel_combine_with_graph_tracer(
        self,
        *,
        job_metadata: JobMetadata,
        combined_stuff: "Stuff",
        branch_stuffs: dict[str, "Stuff"],
    ) -> None:
        """Register parallel combine edges (branch outputs → combined output).

        Creates PARALLEL_COMBINE edges showing how individual branch results
        are merged into the combined output.

        Args:
            job_metadata: The job metadata containing trace context.
            combined_stuff: The combined output Stuff.
            branch_stuffs: Mapping of output_name to the branch output Stuff.
        """
        trace_context = job_metadata.trace_context
        if trace_context is None:
            return
        tracer_manager = GraphTracerManager.get_instance()
        if tracer_manager is None or trace_context.parent_node_id is None:
            return
        branch_stuff_codes = [stuff.stuff_code for stuff in branch_stuffs.values()]
        tracer_manager.register_parallel_combine(
            lookup_key=trace_context.lookup_key,
            combined_stuff_code=combined_stuff.stuff_code,
            branch_stuff_codes=branch_stuff_codes,
            parallel_controller_node_id=trace_context.parent_node_id,
        )

    @override
    async def _validate_before_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass

    @override
    async def _validate_after_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass


def branch_output_name(*, pipe_code: str, sub_pipe: SubPipe, seen_output_names: set[str], run_mode: PipeRunMode) -> str:
    """The name a branch's output is combined under, refused when the branch names none or one an earlier branch took.

    Args:
        pipe_code: The parallel's code.
        sub_pipe: The branch.
        seen_output_names: The names the earlier branches' outputs took.
        run_mode: The run's mode, which the refusal carries.

    Raises:
        PipeRunError: The branch names no output, or, under `method.name_conflict`, one an earlier branch took.
    """
    output_name = sub_pipe.output_name
    if not output_name:
        msg = f"PipeParallel '{pipe_code}': sub-pipe '{sub_pipe.pipe_code}' output name not specified"
        raise PipeRunError(message=msg, run_mode=run_mode, pipe_code=pipe_code)
    if output_name in seen_output_names:
        # TODO: check that at the blueprint / factory level
        msg = f"PipeParallel '{pipe_code}': sub-pipe '{sub_pipe.pipe_code}' duplicate output name '{output_name}'"
        raise (
            PipeRunError(message=msg, run_mode=run_mode, pipe_code=pipe_code)
            .with_error_code(CoreCode.METHOD_NAME_CONFLICT)
            .with_params(name=output_name, conflict=MethodNameConflictConflict.DUPLICATE_DECLARATION)
        )
    return output_name


def _refused_field_names(*, exc: StuffFactoryError) -> set[str] | None:
    """The top-level fields the combine's pydantic validation refused, or ``None`` when its cause says nothing."""
    cause = exc.__cause__
    if not isinstance(cause, ValidationError):
        return None
    refused_fields: set[str] = set()
    for error_details in cause.errors():
        location = error_details["loc"]
        if not location:
            # A refusal of the whole structure (a model-level validator) belongs to no field, so it can
            # never be explained by a field's multiplicity: report the combine's own message beside it.
            return None
        refused_fields.add(str(location[0]))
    return refused_fields


def _concepts_held_as(*, content_class: type[StuffContent]) -> list[str]:
    """The refs of the concepts whose content is ``content_class``, those a field of that class holds as they are."""
    return sorted(concept.concept_ref for concept in get_concept_library().list_concepts() if concept.structure_class_name == content_class.__name__)
