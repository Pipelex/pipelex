"""The typed flow of a PipeSequence: what each name in working memory holds, step by step, as a stuff spec.

The flow is built in step order. The sequence's declared inputs seed it; a pipe step's `result` takes its
pipe's output spec, made plural by `batch_over`, `nb_output` or `multiple_output`; a binding step contributes
the spec it derives. A pipe step also contributes what its pipe stores on the memory it runs on besides its
result (`step_memory_writes`): a nested sequence's steps and a condition's outcome run on the caller's
memory, and a PipeParallel with `add_each_output` stores each branch's result there. A name a later step
always stores replaces what was there, so a binding's root is typed by the latest value stored under it; a
name a step stores on some runs only, as a condition whose `continue` outcome stores nothing, keeps its spec
when the value stored has the same one, and is untyped otherwise.

A binding's root is untyped in two ways. The values it may hold have different specs, as the outcomes of a
condition storing it under different concepts: that is seen before the run (`SpecDisagreement`), so the
binding is refused as `binding_path_unresolved`. Or a pipe that does not resolve at validation, a dependency
not loaded yet, stored it: nothing can type it before the run, so the binding is assumed to deliver and the
run derives it from the value it holds, checking it there against what reads it.

`step_memory_writes` is the one place a step's stores beside its result are computed: the sequence's needed
inputs and its absence-taint walk read them from it too, so the three analyses agree on every name.

The flow serves three checks: a binding types its root from it, every pipe step is checked against the spec
the flow carries for each name its pipe declares, whichever declared input, pipe step or binding put it there,
and a binding ending the sequence is checked against the sequence's output.

A pipe step's result is typed by the output its pipe declares. A pipe declaring `Anything` or `Dynamic`, as a
condition whose outcomes produce different concepts must, stores a value whose concept is known only when it
runs, so a step reading it is assumed to get the concept it reads, as from a pipe that does not resolve. The
flow keeps what stored each value (`FlowSlot.is_stored_by_pipe_step`), and so does each value a disagreement
lists (`StoredSpec.is_stored_by_pipe_step`), so a declared input or a binding's value a step may leave in
place is checked as any other, whatever spec it holds.
"""

from typing import NamedTuple

from pydantic import BaseModel, ConfigDict

from pipelex.core.concepts.concept import Concept
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.interpreter_hub import get_concept_library, get_optional_pipe
from pipelex.libraries.concept.concept_library_abstract import ConceptLibraryAbstract
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.pipe_controllers.binding.binding_concept_resolvers import LibraryConceptWalkResolver, library_concept_key
from pipelex.pipe_controllers.binding.binding_derivation import BindingDerivation, BindingRoot, derive_binding
from pipelex.pipe_controllers.binding.binding_step import BindingStep
from pipelex.pipe_controllers.binding.exceptions import BindingPathUnresolvedError
from pipelex.pipe_controllers.controller_walk_memo import ControllerWalkMemo, LibraryWalks
from pipelex.pipe_controllers.sub_pipe import SubPipe
from pipelex.pipe_machinery.memory_writes import (
    MemoryWrite,
    SpecDisagreement,
    distinct_stored_specs,
    is_same_value_spec,
    possible_values,
    size_of_writes,
    spec_of_either_value,
    writes_after_tolerated_failure,
)
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.validation_error_types import PipeValidationErrorType

# A step of a PipeSequence, as the runtime holds it: a pipe step or a binding step.
SequenceStep = SubPipe | BindingStep


class FlowSlot(BaseModel):
    """What a name holds at a point of the flow, which step stored it, and which binding step, if one did."""

    model_config = ConfigDict(frozen=True)

    # `None` when the flow cannot type the value: a pipe that does not resolve (an unloaded dependency) stored it, or the
    # values it may hold have different specs, which `disagreement` then says.
    stuff_spec: StuffSpec | None
    binding_step_index: int | None = None
    # Set only when `stuff_spec` is `None` because the values the name may hold have different specs, seen before the run.
    disagreement: SpecDisagreement | None = None
    # The index of the step that stored the value, as its result or as a name its pipe stores besides, `None` for a value
    # the sequence's caller passed in, one of its declared inputs.
    producer_step_index: int | None = None

    @property
    def may_hold_failed_items(self) -> bool:
        """Whether the name may hold a list with failed items: one of the values it may hold is typed `X?[]`."""
        if self.stuff_spec is not None:
            return self.stuff_spec.optional_items
        return self.disagreement is not None and any(stored_spec.stuff_spec.optional_items for stored_spec in self.disagreement.stored_specs)

    @property
    def is_stored_by_pipe_step(self) -> bool:
        """Whether a pipe step stored the value, as its result or as a name its pipe stores besides, rather than the sequence's
        caller under a declared input or a binding step.

        The concept of a value a pipe step stored as `Anything` or `Dynamic` is known only when it runs, so a step reading it is
        assumed to get the concept it reads. A declared input is a contract the caller is held to, and a binding derives its
        concept from a path, so a value either one put there is checked as any other.
        """
        return self.producer_step_index is not None and self.binding_step_index is None


class SequenceTypedFlow(BaseModel):
    """The typed flow of one sequence: the derivation of each binding step, and what each pipe step can read."""

    model_config = ConfigDict(frozen=True)

    # By step index, for each binding step whose root the flow types.
    binding_derivations: dict[int, BindingDerivation]
    # By step index, the derived spec of each binding step whose root the flow types.
    binding_specs: dict[int, StuffSpec]
    # By pipe-step index, the slots its pipe reads as the step runs, among the declared inputs and what earlier steps stored:
    # each input the pipe declares, and the list the step batches over. None for a step whose pipe does not resolve.
    slots_by_pipe_step: dict[int, dict[str, FlowSlot]]
    # The flow after the last step.
    final_slots: dict[str, FlowSlot]
    # The slots the steps stored, as they stand after the last step: what the sequence leaves in the memory it runs on.
    written_slots: dict[str, FlowSlot]
    # The names some step stores on every run, among the written slots.
    always_written_names: frozenset[str]
    # By pipe-step index, what the step stores besides its result (`step_memory_writes`), for the walks that follow the flow.
    memory_writes_by_pipe_step: dict[int, dict[str, MemoryWrite]]


class SequenceFlowMemo(ControllerWalkMemo):
    """What one PipeSequence derived from one state of the libraries its steps resolve in, kept so it is built once.

    Beside what every controller keeps (`ControllerWalkMemo`), a sequence keeps its typed flow, the numbers of its steps and
    the declared inputs its steps accept, which depend only on the sequence's own steps and on the pipes and concepts they
    resolve to in the current library, and are kept on the same terms.
    """

    typed_flow: SequenceTypedFlow | None = None
    # The number of each step as its author wrote the sequence (`authored_step_numbers`), so a step is numbered at once.
    step_numbers: list[int] | None = None
    # The declared inputs the check of each step accepts for every pipe step reading the caller's value under them.
    accepted_declared_names: frozenset[str] | None = None


class DerivedBinding(NamedTuple):
    """What a binding step binds: the derivation of its path, and the spec of the value it stores."""

    derivation: BindingDerivation
    stuff_spec: StuffSpec


def is_authored_step(*, step: SequenceStep) -> bool:
    """Whether the author wrote this step: the binding a sequence writes for a dotted `batch_over` is no step of theirs."""
    return not (isinstance(step, BindingStep) and step.is_dotted_batch_over)


def authored_step_numbers(*, steps: list[SequenceStep]) -> list[int]:
    """The number of each step, by step index, counting from 1, as their author wrote the sequence.

    The binding a sequence writes for a dotted `batch_over` is no step of the author's: it shares the number of the pipe
    step it was written for, which follows it.
    """
    step_numbers: list[int] = []
    next_number = 1
    for step in steps:
        step_numbers.append(next_number)
        if is_authored_step(step=step):
            next_number += 1
    return step_numbers


def authored_step_count(*, steps: list[SequenceStep]) -> int:
    """The number of steps the author wrote, the number `authored_step_numbers` gives the last of them."""
    return sum(1 for step in steps if is_authored_step(step=step))


def resolve_library_concept(*, concept_library: ConceptLibraryAbstract, concept_ref: str) -> Concept | None:
    """The library's concept for a ref, looked up directly, then among a dependency's aliased keys when one alone matches."""
    try:
        return concept_library.get_required_concept(concept_ref=concept_ref)
    except ConceptLibraryError:
        candidate_keys = concept_library.list_concept_keys_for_ref(concept_ref=concept_ref)
        if len(candidate_keys) != 1:
            return None
        return concept_library.get_required_concept(concept_ref=candidate_keys[0])


def binding_path_unresolved_error(
    *, sequence_code: str, domain_code: str, binding_step: BindingStep, exc: BindingPathUnresolvedError
) -> PipeValidationError:
    msg = f"In pipe '{sequence_code}', the {binding_step.label} cannot be derived. {exc}"
    return PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.BINDING_PATH_UNRESOLVED,
        domain_code=domain_code,
        pipe_code=sequence_code,
        variable_names=[binding_step.from_path],
    ).with_params(path=exc.path, segment=exc.failed_segment, available_fields=exc.available_fields)


def derive_binding_spec(
    *, binding_step: BindingStep, root_spec: StuffSpec, sequence_code: str, domain_code: str, walks: LibraryWalks
) -> DerivedBinding:
    """Derive what a binding step binds from the spec of its root. `walks` are those of the current state of the libraries,
    which keep the structures the paths go through.

    Raises:
        PipeValidationError: ``BINDING_PATH_UNRESOLVED`` when the path cannot be walked from the root's concept, or when the
            concept it derives is not in the library.
    """
    concept_library = get_concept_library()
    try:
        # The root is walked from the key the library holds its concept under, which for a dependency package's
        # concept names the package, so the package's own definitions are read and never a host's of the same spelling.
        root_concept_key = library_concept_key(concept_library=concept_library, concept=root_spec.concept)
        derivation = derive_binding(
            path=binding_step.from_path,
            root=BindingRoot(concept_ref=root_concept_key, multiplicity=root_spec.multiplicity),
            resolver=LibraryConceptWalkResolver(
                concept_library=concept_library,
                declared_structures=walks.declared_structures,
                class_backed_concepts=walks.class_backed_concepts,
            ),
        )
    except BindingPathUnresolvedError as exc:
        raise binding_path_unresolved_error(sequence_code=sequence_code, domain_code=domain_code, binding_step=binding_step, exc=exc) from exc
    result_concept: Concept | None
    if derivation.is_bare_name:
        result_concept = root_spec.concept
    else:
        result_concept = resolve_library_concept(concept_library=concept_library, concept_ref=derivation.concept_ref)
    if result_concept is None:
        missing_exc = BindingPathUnresolvedError(
            f"Cannot bind '{binding_step.from_path}': the concept it derives, '{derivation.concept_ref}', is not in the library.",
            path=binding_step.from_path,
            failed_segment=binding_step.from_path.rsplit(".", maxsplit=1)[-1],
            available_fields=[],
        )
        raise binding_path_unresolved_error(sequence_code=sequence_code, domain_code=domain_code, binding_step=binding_step, exc=missing_exc)
    # A bare name binds the list with its gaps, and a path that goes on past a list leaves them out.
    derived_spec = StuffSpec(
        concept=result_concept,
        multiplicity=derivation.multiplicity,
        optional_items=derivation.is_bare_name and root_spec.optional_items,
    )
    return DerivedBinding(derivation=derivation, stuff_spec=derived_spec)


def step_memory_writes(*, step: SubPipe, step_pipe: PipeAbstract, visited_pipes: set[str]) -> dict[str, MemoryWrite]:
    """What a pipe step stores in the sequence's memory besides its result, as the typed flow, the needed inputs and the
    absence-taint walk of the sequence all read it.

    The step's pipe stores its `memory_writes`, unless the step batches: a batched step runs its pipe on a copy of the
    memory for each item, so only its result comes back. A step whose pipe is declared `??` may leave an absence under each
    single name it always stores, unless the step asks for several items, which tolerates no failure.
    """
    if step.batch_params is not None:
        return {}
    writes = step_pipe.memory_writes(visited_pipes=visited_pipes)
    if step.result_spec(step_pipe=step_pipe, may_batch_over_failed_items=False).presence.is_tolerant:
        return writes_after_tolerated_failure(pipe_code=step_pipe.code, writes=writes)
    return writes


def _slots_read_by_step(*, step: SubPipe, step_pipe: PipeAbstract, slots: dict[str, FlowSlot]) -> dict[str, FlowSlot]:
    """The slots a step's pipe reads, among those given: each input it declares, and the list the step batches over.

    They are all that the check of the step reads (`PipeSequence._step_input_refusal`). A flow is kept for as long as its
    library is, so a sequence of many steps keeps for each what the step reads rather than every slot the flow holds by then.
    """
    read_names = list(step_pipe.inputs.root)
    if step.batch_params is not None:
        read_names.append(step.batch_params.input_list_stuff_name)
    return {name: slots[name] for name in read_names if name in slots}


def may_batch_over_failed_items(*, step: SubPipe, slots: dict[str, FlowSlot]) -> bool:
    """Whether a step batches over a list that may hold failed items, as the slots it reads type it."""
    if step.batch_params is None:
        return False
    list_slot = slots.get(step.batch_params.input_list_stuff_name)
    return list_slot is not None and list_slot.may_hold_failed_items


def slot_after_write(*, prior_slot: FlowSlot | None, memory_write: MemoryWrite, step_index: int, step_label: str) -> FlowSlot:
    """What a name holds once a step stored it: the stored spec, or, when the step may leave the name as it was, the spec
    the stored value and the value already there agree on, untyped when they do not.

    A name left untyped records why when both sides are seen before the run, each typed or carrying a disagreement already:
    the disagreement lists every value of both sides, so that a step reading the name is checked against each. A side nothing
    could type, a pipe that does not resolve having stored it, leaves the name untyped with only the other side's disagreement,
    if it carries one. The value held before keeps what stored it, so a declared input or a binding's value the step may leave
    in place is still read as one (`StoredSpec.is_stored_by_pipe_step`). `step_index` is the storing step's, and `step_label`
    names it for that record, e.g. "step 2 (pipe 'swap_record')".
    """
    if memory_write.is_always_written or prior_slot is None:
        return FlowSlot(stuff_spec=memory_write.stuff_spec, disagreement=memory_write.disagreement, producer_step_index=step_index)
    if is_same_value_spec(first_spec=prior_slot.stuff_spec, second_spec=memory_write.stuff_spec):
        return prior_slot.model_copy(
            update={"stuff_spec": spec_of_either_value(first_spec=prior_slot.stuff_spec, second_spec=memory_write.stuff_spec)}
        )
    prior_values = possible_values(
        stored_by=f"the value it held before {step_label}, which the step leaves when it stores nothing,",
        stuff_spec=prior_slot.stuff_spec,
        disagreement=prior_slot.disagreement,
        is_stored_by_pipe_step=prior_slot.is_stored_by_pipe_step,
    )
    written_values = possible_values(
        stored_by=f"{step_label}, when it stores a value,",
        stuff_spec=memory_write.stuff_spec,
        disagreement=memory_write.disagreement,
        is_stored_by_pipe_step=True,
    )
    disagreement: SpecDisagreement | None
    if prior_values is None or written_values is None:
        disagreement = prior_slot.disagreement or memory_write.disagreement
    else:
        disagreement = SpecDisagreement(stored_specs=distinct_stored_specs(stored_specs=prior_values + written_values))
    return FlowSlot(stuff_spec=None, disagreement=disagreement, producer_step_index=step_index)


def untyped_root_error(*, sequence_code: str, domain_code: str, binding_step: BindingStep, disagreement: SpecDisagreement) -> PipeValidationError:
    """The refusal of a binding whose root's values have different specs, so that its concept is not known before the run."""
    root_name = binding_step.root_name
    msg = (
        f"Cannot bind '{binding_step.from_path}': the concept of '{root_name}' is not known before the run, because the outcomes that may "
        f"store it store it under different concepts: {disagreement.describe(relative_to_domain=domain_code)}. Store '{root_name}' under "
        "one concept in every outcome, or bind inside each outcome, where its concept is known."
    )
    exc = BindingPathUnresolvedError(msg, path=binding_step.from_path, failed_segment=root_name, available_fields=[])
    return binding_path_unresolved_error(sequence_code=sequence_code, domain_code=domain_code, binding_step=binding_step, exc=exc)


def build_sequence_typed_flow(
    *,
    steps: list[SequenceStep],
    declared_inputs: InputStuffSpecs,
    sequence_code: str,
    domain_code: str,
    visited_pipes: set[str],
    memo: SequenceFlowMemo,
) -> SequenceTypedFlow:
    """Build the typed flow of a sequence's steps, deriving every binding whose root it types.

    Args:
        steps: The sequence's steps, in order.
        declared_inputs: The sequence's declared inputs, which seed the flow.
        sequence_code: The sequence's code, for messages.
        domain_code: The sequence's domain, for messages.
        visited_pipes: The `visit_key` of each pipe whose flow is being built, the sequence's own included, so a pipe
            reached again through its own steps contributes nothing more.
        memo: The memo the flow is built for, which counts the steps of the walk building it.

    Raises:
        NeededInputsWalkBudgetError: The walks of this state of the libraries passed their budget.
        PipeValidationError: ``BINDING_PATH_UNRESOLVED`` when a binding's path cannot be walked from its root's concept,
            when the concept it derives is not in the library, or when the values its root may hold have different specs.
    """
    slots: dict[str, FlowSlot] = {name: FlowSlot(stuff_spec=stuff_spec) for name, stuff_spec in declared_inputs.root.items()}
    written_names: set[str] = set()
    always_written_names: set[str] = set()
    binding_derivations: dict[int, BindingDerivation] = {}
    binding_specs: dict[int, StuffSpec] = {}
    slots_by_pipe_step: dict[int, dict[str, FlowSlot]] = {}
    memory_writes_by_pipe_step: dict[int, dict[str, MemoryWrite]] = {}
    step_numbers = authored_step_numbers(steps=steps)

    for step_index, step in enumerate(steps):
        if isinstance(step, BindingStep):
            written_names.add(step.output_name)
            always_written_names.add(step.output_name)
            root_slot = slots.get(step.root_name)
            if root_slot is not None and root_slot.disagreement is not None:
                raise untyped_root_error(sequence_code=sequence_code, domain_code=domain_code, binding_step=step, disagreement=root_slot.disagreement)
            if root_slot is None or root_slot.stuff_spec is None:
                # A root nothing types: an undeclared one, refused as a missing input of the sequence; or a value a pipe that
                # does not resolve stored, assumed to deliver as the rest of the sequence's checks assume, which the run
                # derives from the value it holds and checks against what reads it.
                slots[step.output_name] = FlowSlot(stuff_spec=None, binding_step_index=step_index, producer_step_index=step_index)
                continue
            derived_binding = derive_binding_spec(
                binding_step=step, root_spec=root_slot.stuff_spec, sequence_code=sequence_code, domain_code=domain_code, walks=memo.walks
            )
            binding_derivations[step_index] = derived_binding.derivation
            binding_specs[step_index] = derived_binding.stuff_spec
            slots[step.output_name] = FlowSlot(stuff_spec=derived_binding.stuff_spec, binding_step_index=step_index, producer_step_index=step_index)
            continue

        step_pipe = get_optional_pipe(pipe_code=step.pipe_code)
        if step_pipe is None:
            if step.output_name:
                written_names.add(step.output_name)
                always_written_names.add(step.output_name)
                slots[step.output_name] = FlowSlot(stuff_spec=None, producer_step_index=step_index)
            continue
        slots_by_pipe_step[step_index] = _slots_read_by_step(step=step, step_pipe=step_pipe, slots=slots)
        memo.count_lookups(nb_lookups=len(step_pipe.inputs.root))
        step_writes = step_memory_writes(step=step, step_pipe=step_pipe, visited_pipes=visited_pipes)
        memo.count_steps(nb_steps=1 + size_of_writes(writes=step_writes))
        memory_writes_by_pipe_step[step_index] = step_writes
        step_label = f"step {step_numbers[step_index]} (pipe '{step_pipe.code}')"
        for written_name, memory_write in step_writes.items():
            written_names.add(written_name)
            if memory_write.is_always_written:
                always_written_names.add(written_name)
            prior_slot = slots.get(written_name)
            if prior_slot is not None and prior_slot.disagreement is not None:
                memo.count_steps(nb_steps=len(prior_slot.disagreement.stored_specs))
            slots[written_name] = slot_after_write(prior_slot=prior_slot, memory_write=memory_write, step_index=step_index, step_label=step_label)
        if step.output_name:
            written_names.add(step.output_name)
            always_written_names.add(step.output_name)
            result_spec = step.result_spec(
                step_pipe=step_pipe,
                may_batch_over_failed_items=may_batch_over_failed_items(step=step, slots=slots_by_pipe_step[step_index]),
            )
            slots[step.output_name] = FlowSlot(stuff_spec=result_spec, producer_step_index=step_index)

    return SequenceTypedFlow(
        binding_derivations=binding_derivations,
        binding_specs=binding_specs,
        slots_by_pipe_step=slots_by_pipe_step,
        final_slots=slots,
        written_slots={name: slot for name, slot in slots.items() if name in written_names},
        always_written_names=frozenset(always_written_names),
        memory_writes_by_pipe_step=memory_writes_by_pipe_step,
    )
