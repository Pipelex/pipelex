"""Carriers and helpers for the static absence-taint pass (optionals design D6).

The taint pass runs over a controller's dataflow at validation time, computing per-slot presence:
`guaranteed` or `maybe-absent`. A slot is maybe-absent (tainted) when it is fed by an optional
(`?`) input of the controller, by a pipe declaring an optional output, or by a pipe that would be
lifted (skipped) because one of its plain inputs is fed a maybe-absent slot. Presence markers on
a consuming pipe's own input declarations decide how taint propagates (D3 trichotomy): plain →
the pipe lifts and its output is tainted; `?` → absorbed, taint terminates; `!` → asserted at
run time, taint terminates.

Plural slots are never tainted (D4): a skipped plural output normalizes to an empty list and a
batched step compacts absent branch results, so a list slot is always guaranteed (possibly empty).
A step or a branch asking one value of a controller that can give a list stores a single slot, which
the pipe giving it inside that controller may leave absent (`asked_single_output_taint`).

The walk logic itself lives on the controllers (`PipeSequence.analyze_taint`,
`PipeParallel.analyze_branch_taint`, `PipeCondition.analyze_outcome_taint`); this module holds
the shared value objects and the presence-resolution helpers so the pipeline layer
(liftable-pipe inventory) can consume the same shapes without importing controller internals. `SlotTaint` itself lives in
`pipelex.pipe_machinery.memory_writes`, beside the model of what a nested controller stores in
its caller's memory, which carries it.
"""

from dataclasses import field
from typing import NamedTuple

from pydantic.dataclasses import dataclass

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import AuthoredPresence, VariableMultiplicity
from pipelex.pipe_controllers.controller_walk_memo import ControllerWalkMemo
from pipelex.pipe_machinery.memory_writes import SlotTaint
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.pipe_run_params import output_multiplicity_to_apply


@dataclass(frozen=True)
class LiftableStepInfo:
    """One pipe that may be lifted (skipped) within a controller's flow."""

    within_pipe_ref: str
    pipe_ref: str
    trigger_variable_names: tuple[str, ...]
    absence_source: str


@dataclass(frozen=True)
class ForceConsumptionInfo:
    """One `!` (force) consumption observed during a controller walk.

    ``is_asserting`` is True when the consumed slot was maybe-absent at that point of the flow
    (the `!` can fire — meaningful) and False when the slot was guaranteed present (the `!` can
    never fire in this flow — a candidate for the useless-`!` lint, subject to cross-flow
    aggregation: one asserting flow silences the redundant observations).
    """

    within_pipe_ref: str
    pipe_ref: str
    variable_name: str
    is_asserting: bool


@dataclass(frozen=True)
class SequenceTaintAnalysis:
    """Result of the taint walk over a PipeSequence's steps."""

    liftable_steps: tuple[LiftableStepInfo, ...]
    output_taint: SlotTaint | None
    force_consumptions: tuple[ForceConsumptionInfo, ...] = ()
    # The maybe-absent slots once the last step ran, which give the absence of what the sequence stores in its caller's memory.
    final_slot_taints: dict[str, SlotTaint] = field(default_factory=dict[str, SlotTaint])


@dataclass(frozen=True)
class ParallelTaintAnalysis:
    """Result of the taint walk over a PipeParallel's branches."""

    branch_taints: dict[str, SlotTaint]
    liftable_steps: tuple[LiftableStepInfo, ...]
    force_consumptions: tuple[ForceConsumptionInfo, ...] = ()


@dataclass(frozen=True)
class ConditionTaintAnalysis:
    """Result of the taint walk over a PipeCondition's outcomes: which outcome its own `?` inputs may lift."""

    liftable_steps: tuple[LiftableStepInfo, ...]
    force_consumptions: tuple[ForceConsumptionInfo, ...] = ()


class TaintTriggerScan(NamedTuple):
    """How a pipe consumes the currently tainted slots: the plain-consumed (lift-trigger)
    variable names, the first trigger's taint (for provenance chaining), and the `!`
    consumptions split by whether the slot was maybe-absent (asserting) or guaranteed
    (redundant candidate) at this point of the flow.
    """

    trigger_names: tuple[str, ...]
    trigger_taint: SlotTaint | None
    asserting_force_names: tuple[str, ...] = ()
    redundant_force_names: tuple[str, ...] = ()


def optional_input_taints(*, pipe: PipeAbstract) -> dict[str, SlotTaint]:
    """The slots a controller's own frame may find absent: each single input it declares optional (`?`).

    An input it declares plain or `!` is present inside it, since an absence there lifts the controller or fails it at its
    boundary, and a list input is never absent (D4).
    """
    return {
        input_name: _optional_input_taint(pipe=pipe, input_name=input_name)
        for input_name, stuff_spec in pipe.inputs.root.items()
        if _may_be_absent(stuff_spec=stuff_spec)
    }


def _may_be_absent(*, stuff_spec: StuffSpec) -> bool:
    return stuff_spec.presence.is_optional and not stuff_spec.is_multiple()


def _optional_input_taint(*, pipe: PipeAbstract, input_name: str) -> SlotTaint:
    return SlotTaint(source=f"optional input '{input_name}' of pipe '{pipe.code}'", origin_slot_name=input_name)


def absent_input_taints(*, pipe: PipeAbstract, absent_input_name: str | None) -> dict[str, SlotTaint]:
    """The slots a controller's own frame finds absent when its caller does not give one of its optional inputs, none for `None`."""
    if absent_input_name is None:
        return {}
    stuff_spec = pipe.inputs.root.get(absent_input_name)
    if stuff_spec is None or not _may_be_absent(stuff_spec=stuff_spec):
        return {}
    return {absent_input_name: _optional_input_taint(pipe=pipe, input_name=absent_input_name)}


def asked_single_output_taint(
    *,
    called_pipe: PipeAbstract,
    is_one_value_asked: bool,
    slot_taints: dict[str, SlotTaint],
    output_slot_name: str | None,
    visited_pipes: set[str],
    memo: ControllerWalkMemo | None,
) -> SlotTaint | None:
    """Why a step asking one value of a pipe that can give a list may store nothing, though the pipe itself is not skipped.

    Such a pipe declares a list, or one `Anything` or `Dynamic`, which a list fits too. Its declaration cannot say that the value
    may be absent, a list carrying no `?` and being empty when nobody asks for one value. So the pipe is asked
    (`PipeAbstract.single_output_absence`): once per optional input that the caller's slot of that name may leave absent, then
    for an absence of its own. An optional input the caller always gives is left out, whatever the pipe would do without it.

    Args:
        called_pipe: The pipe the step or the branch runs, whose result is not a list here.
        is_one_value_asked: Whether the call carries a request for one value, its own or one passed on. Without it, one `Anything`
            over a skipped pipe declaring a list is an empty list.
        slot_taints: The caller's maybe-absent slots as the step runs.
        output_slot_name: The name the step stores its result under, if any.
        visited_pipes: The recursion guard, the caller included.
        memo: The memo the caller's walk derives something for, which counts what the walk reads; `None` for a walk that
            is made again each time it is asked for, and counts nothing.
    """
    is_open_to_a_list = called_pipe.output.concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}
    if not called_pipe.output.is_multiple() and not (is_one_value_asked and is_open_to_a_list):
        return None
    if memo is not None:
        memo.count_lookups(nb_lookups=len(called_pipe.inputs.root))
    slot_note = f" → slot '{output_slot_name}'" if output_slot_name else ""
    nothing_given = f"pipe '{called_pipe.code}', asked for a single output, then gives none{slot_note}"
    for input_name, stuff_spec in called_pipe.inputs.root.items():
        caller_taint = slot_taints.get(input_name)
        if caller_taint is None or not _may_be_absent(stuff_spec=stuff_spec):
            continue
        absence = called_pipe.single_output_absence(absent_input_name=input_name, visited_pipes=visited_pipes)
        if absence is not None and absence.source == _optional_input_taint(pipe=called_pipe, input_name=input_name).source:
            # The absence is the caller's, so it is told from where it started there rather than from the called pipe's input.
            # Both ways may go through the same pipes, whose steps are told once.
            return SlotTaint(
                source=caller_taint.source,
                origin_slot_name=caller_taint.origin_slot_name,
                chain=tuple(dict.fromkeys((*caller_taint.chain, *absence.chain, nothing_given))),
            )
    own_absence = called_pipe.single_output_absence(absent_input_name=None, visited_pipes=visited_pipes)
    if own_absence is None:
        return None
    return SlotTaint(source=own_absence.source, origin_slot_name=own_absence.origin_slot_name, chain=(*own_absence.chain, nothing_given))


def scan_taint_triggers(
    pipe: PipeAbstract, *, slot_taints: dict[str, SlotTaint], visited_pipes: set[str] | None = None, memo: ControllerWalkMemo | None = None
) -> TaintTriggerScan:
    """Apply the D3 trichotomy to a pipe's needed inputs against the given taint map.

    A tainted slot consumed PLAIN is a lift trigger; consumed `?` (absorb) or `!` (assert),
    the taint terminates at that consumption. `!` consumptions are also classified for the
    useless-`!` lint: asserting when the slot was tainted, redundant when it was guaranteed.

    `visited_pipes` is handed to the pipe's `needed_inputs` when the scan runs inside a walk that
    is itself guarded against recursion, as `memory_writes` is, so a pipe that reaches itself again
    through its steps stops there. `memo` is the memo that walk derives something for, which counts the needed inputs the scan
    reads and the steps of the absence it carries on; a scan made again each time it is asked for has none, and counts nothing.
    """
    trigger_names: list[str] = []
    trigger_taint: SlotTaint | None = None
    asserting_force_names: list[str] = []
    redundant_force_names: list[str] = []
    needed_inputs = pipe.needed_inputs(visited_pipes=visited_pipes)
    if memo is not None:
        memo.count_lookups(nb_lookups=len(needed_inputs.root))
    for variable_name, needed_stuff_spec in needed_inputs.root.items():
        incoming_taint = slot_taints.get(variable_name)
        match effective_consumption_presence(pipe=pipe, variable_name=variable_name, needed_stuff_spec=needed_stuff_spec):
            case AuthoredPresence.PLAIN:
                if incoming_taint is not None:
                    trigger_names.append(variable_name)
                    if trigger_taint is None:
                        trigger_taint = incoming_taint
            case AuthoredPresence.FORCE:
                if incoming_taint is not None:
                    asserting_force_names.append(variable_name)
                else:
                    redundant_force_names.append(variable_name)
            case AuthoredPresence.OPTIONAL | AuthoredPresence.TOLERANT:
                continue
    if memo is not None and trigger_taint is not None:
        memo.count_lookups(nb_lookups=len(trigger_taint.chain))
    return TaintTriggerScan(
        trigger_names=tuple(trigger_names),
        trigger_taint=trigger_taint,
        asserting_force_names=tuple(asserting_force_names),
        redundant_force_names=tuple(redundant_force_names),
    )


def is_plural_step_result(
    pipe: PipeAbstract,
    *,
    step_output_multiplicity: VariableMultiplicity | None,
    has_batch_params: bool,
) -> bool:
    """Whether a step's result slot is plural — a plural result is never tainted (D4:
    a lifted plural output is the empty list; a batched step compacts).

    Plurality is resolved exactly like the run path resolves it (declared multiplicity + the
    step-level override), so the static promise matches what a lifted execution records: a count
    of one — on either side — is the single form, not a one-item list.
    """
    if has_batch_params:
        return True
    return output_multiplicity_to_apply(
        base_multiplicity=pipe.output.multiplicity,
        override_multiplicity=step_output_multiplicity,
    ).is_multiple_outputs_enabled


def effective_consumption_presence(*, pipe: PipeAbstract, variable_name: str, needed_stuff_spec: StuffSpec) -> AuthoredPresence:
    """The presence marker governing how `pipe` consumes the given needed input.

    The pipe's OWN input declaration wins when it exists — that is the boundary contract
    (D5: boundaries explicit); a controller's aggregated needs carry its children's markers,
    which must not override the declared boundary. Mirrors the runtime `_scan_input_presence`.
    """
    declared_stuff_spec = pipe.inputs.root.get(variable_name)
    if declared_stuff_spec is not None:
        return declared_stuff_spec.presence
    return needed_stuff_spec.presence
