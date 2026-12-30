"""What a pipe stores in the working memory it runs on besides its own result, as the static analyses of its caller read it.

A PipeSequence runs its steps on its caller's memory, a PipeCondition runs its chosen outcome there, and a PipeParallel with
`add_each_output` adds each branch's result to it, so each stores names there that its caller's step never named. A calling
PipeSequence has three static analyses, and all three read those names from this one model, `MemoryWrite`, computed by the
pipe's `memory_writes`: the typed flow takes the spec a name holds, the needed inputs count a name always written as stored,
and the absence-taint walk takes why the name may hold an absence. A batched step and a PipeBatch run their pipe on copies
of the memory, so they store nothing beyond their result.

`SlotTaint` lives here, beside the model that carries it, so that `PipeAbstract` can declare `memory_writes`; the rest of
the absence-taint pass is in `pipelex.pipe_controllers.absence_taint`.
"""

from collections.abc import Iterable, Sequence
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict
from pydantic.dataclasses import dataclass
from typing_extensions import override

from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec


class AbsenceWay:
    """The way an absence took to a slot, step after step: its last step, and the way before it.

    A long sequence leaves an absence on slot after slot, each one step further than the last. So a way holds its own last step
    alone and shares the way before it, rather than copying every step, and its steps are put together only when a message
    tells them.

    Attributes:
        last_step: The last step, as a message tells it.
        previous: The way before that step, `None` when the step is the first.
        joined: The second way that led to the step, after `previous`, when it joins two.
        is_join: Whether the step joins the way of a caller and the way inside the pipe it called. Both may go through the same
            pipes, so each step up to a join is told once, where it first comes.
    """

    __slots__ = ("is_join", "joined", "known_length", "last_step", "previous", "previous_join", "steps_added_by_join")

    def __init__(self, *, last_step: str, previous: "AbsenceWay | None", joined: "AbsenceWay | None" = None, is_join: bool = False) -> None:
        self.last_step = last_step
        self.previous = previous
        self.joined = joined
        self.is_join = is_join
        # How many steps the way holds, once they were counted.
        self.known_length: int | None = None
        # The steps a join tells after those of the join before it, once they were told, and that join. Every step of the way
        # would be as many copies of the first ones as the way has joins.
        self.steps_added_by_join: tuple[str, ...] | None = None
        self.previous_join: AbsenceWay | None = None

    @property
    def steps(self) -> tuple[str, ...]:
        """Every step of the way, the first one first."""
        steps_after_join: list[str] = []
        way: AbsenceWay | None = self
        while way is not None and not way.is_join:
            steps_after_join.append(way.last_step)
            way = way.previous
        steps_by_join: list[tuple[str, ...]] = []
        while way is not None:
            steps_by_join.append(way.steps_told_by_join())
            way = way.previous_join
        return (*(step for steps_added in reversed(steps_by_join) for step in steps_added), *reversed(steps_after_join))

    def steps_told_by_join(self) -> tuple[str, ...]:
        """What this join tells after the join before it: the steps up to it that none before told, in the order a reader of
        `previous`, then of `joined`, first meets them.

        The joins that led to it are told first, the earliest one first, each from what those before it told.
        """
        # The joins to tell, the next one last.
        pending = self.untold_joins()
        # The steps told up to a join, by the join's identity, until the next one on the same way goes on from them.
        told_steps_by_join: dict[int, set[str]] = {}
        while pending:
            join = pending[-1]
            untold_joins_of_joined = join.joined.untold_joins() if join.joined is not None else []
            if untold_joins_of_joined:
                pending.extend(untold_joins_of_joined)
                continue
            pending.pop()
            if join.steps_added_by_join is not None:
                continue
            steps_since_join: list[str] = []
            previous = join.previous
            while previous is not None and not previous.is_join:
                steps_since_join.append(previous.last_step)
                previous = previous.previous
            told_steps: set[str]
            if previous is None:
                told_steps = set()
            elif id(previous) in told_steps_by_join:
                told_steps = told_steps_by_join.pop(id(previous))
            else:
                told_steps = set(previous.steps)
            steps_added: list[str] = []
            for step in (*reversed(steps_since_join), *(join.joined.steps if join.joined is not None else ()), join.last_step):
                if step not in told_steps:
                    told_steps.add(step)
                    steps_added.append(step)
            join.previous_join = previous
            join.known_length = len(told_steps)
            join.steps_added_by_join = tuple(steps_added)
            told_steps_by_join[id(join)] = told_steps
        return self.steps_added_by_join or ()

    def untold_joins(self) -> "list[AbsenceWay]":
        """The joins of the way whose steps were not told yet, the last one first: those before a told one were told with it."""
        untold_joins: list[AbsenceWay] = []
        way: AbsenceWay | None = self
        while way is not None and way.steps_added_by_join is None:
            if way.is_join:
                untold_joins.append(way)
            way = way.previous
        return untold_joins

    def __len__(self) -> int:
        """How many steps `steps` holds, counted from the nearest way before this one whose own count is known."""
        uncounted_ways: list[AbsenceWay] = []
        length = 0
        way: AbsenceWay | None = self
        while way is not None:
            if way.known_length is None and way.is_join:
                way.steps_told_by_join()
            if way.known_length is not None:
                length = way.known_length
                break
            uncounted_ways.append(way)
            way = way.previous
        for uncounted_way in reversed(uncounted_ways):
            length += 1
            uncounted_way.known_length = length
        return length

    @override
    def __eq__(self, other: object) -> bool:
        """Whether both ways tell the same steps, however each was put together."""
        if not isinstance(other, AbsenceWay):
            return NotImplemented
        return self is other or self.steps == other.steps

    @override
    def __hash__(self) -> int:
        return hash(self.steps)


@dataclass(frozen=True, config=ConfigDict(arbitrary_types_allowed=True))
class SlotTaint:
    """A maybe-absent slot: where the absence originates and how it propagated here."""

    source: str
    origin_slot_name: str
    # The way the absence took from its origin to the slot, `None` for the slot it originates in.
    way: AbsenceWay | None = None

    @property
    def chain(self) -> tuple[str, ...]:
        """Every step the absence took from its origin to the slot, put together each time it is asked for."""
        return self.way.steps if self.way is not None else ()

    @property
    def chain_length(self) -> int:
        """How many steps `chain` holds."""
        return len(self.way) if self.way is not None else 0

    def carried_on(self, *, step: str) -> "SlotTaint":
        """The same absence one step further."""
        return SlotTaint(source=self.source, origin_slot_name=self.origin_slot_name, way=AbsenceWay(last_step=step, previous=self.way))

    def carried_through(self, *, inner_absence: "SlotTaint", step: str) -> "SlotTaint":
        """The same absence once it went through a called pipe, the way it took there being `inner_absence`'s, and one step further."""
        return SlotTaint(
            source=self.source,
            origin_slot_name=self.origin_slot_name,
            way=AbsenceWay(last_step=step, previous=self.way, joined=inner_absence.way, is_join=True),
        )

    def describe(self) -> str:
        description = f"Absence origin: {self.source}."
        if self.way is not None:
            description += f" Propagation: {' → '.join(self.chain)}."
        return description


class StoredSpec(BaseModel):
    """One of the values a name may hold once a step returns, and what stores it, as a message names it."""

    model_config = ConfigDict(frozen=True)

    # What stores the value, written to precede "as 'X'", e.g. "outcome 'stash_parcel' of pipe 'stash_by_mode'".
    stored_by: str
    stuff_spec: StuffSpec
    # Whether a pipe step's run stored the value, so that a step reading it takes the concept of a value stored as `Anything`
    # or `Dynamic` to be the one it reads, which only the run knows. A condition's outcomes are pipe stores. The value a name
    # held before a step that may leave it is not one when the sequence's caller passed it under a declared input or a binding
    # step stored it (`FlowSlot.is_stored_by_pipe_step`): a step reading it is held to its spec, as to any other declaration.
    is_stored_by_pipe_step: bool = True


class SpecDisagreement(BaseModel):
    """Why a name has no spec before the run although every value it may hold has one: the values have different specs.

    That is a condition whose outcomes store the name under different specs, or one whose outcomes store a value of another
    spec than the one an outcome storing nothing leaves. Unlike a value a pipe that does not resolve stores, which nothing
    can type before the run, the disagreement is seen at validation, so a binding reading the name is refused there.
    """

    model_config = ConfigDict(frozen=True)

    stored_specs: tuple[StoredSpec, ...]

    def describe(self, *, relative_to_domain: str) -> str:
        """Each value and what stores it, e.g. "outcome 'stash_crate' of pipe 'stash_by_mode' as 'Crate'; outcome ... as 'Parcel'"."""
        return "; ".join(
            f"{stored_spec.stored_by} as '{stored_spec.stuff_spec.to_bundle_representation(relative_to_domain=relative_to_domain)}'"
            for stored_spec in self.stored_specs
        )


class MemoryWrite(BaseModel):
    """What a pipe stores under one name of the memory it runs on, besides its result."""

    model_config = ConfigDict(frozen=True)

    # The spec of the value stored, `None` when it cannot be typed: a pipe that does not resolve stored it, or the values the
    # name may hold have different specs, which `disagreement` then says.
    stuff_spec: StuffSpec | None
    # Set only when `stuff_spec` is `None` because the values the name may hold have different specs.
    disagreement: SpecDisagreement | None = None
    # Why the name may hold an absence once the pipe returns, `None` when it always holds a value; a list never holds one.
    absence: SlotTaint | None = None
    # Whether every run of the pipe that returns stores the name. A run that does not, a condition's outcome that stores
    # nothing under it, its `continue` outcome included, leaves the caller's value in place. A pipe skipped for an absent
    # plain input still stores what it always stores, as an absence or an empty list (`PipeAbstract.lifted_companion_slots`).
    is_always_written: bool = True


def distinct_stored_specs(*, stored_specs: Iterable[StoredSpec]) -> tuple[StoredSpec, ...]:
    """The stored values given, each once, in the order they first come.

    Conditions choosing between the same pipes list what those pipes store once per way of reaching them, so what a name
    may hold is listed once however many ways lead to each value.
    """
    # A spec is not hashable, so values are looked for among those stored by the same pipe under a concept of the same name.
    kept_by_name: dict[tuple[str, str], list[StoredSpec]] = {}
    distinct_specs: list[StoredSpec] = []
    for stored_spec in stored_specs:
        kept_specs = kept_by_name.setdefault((stored_spec.stored_by, stored_spec.stuff_spec.concept.concept_ref), [])
        if stored_spec not in kept_specs:
            kept_specs.append(stored_spec)
            distinct_specs.append(stored_spec)
    return tuple(distinct_specs)


def size_of_writes(*, writes: dict[str, MemoryWrite]) -> int:
    """How many entries what a pipe stores is made of: each name, each value it may hold when they disagree, and each step of
    the way an absence took to it. That is what a walk carries from the pipe to its caller, and counts.
    """
    size = len(writes)
    # The last ones first: the way an absence took to a name often goes through the names before it, and is told once with theirs.
    for memory_write in reversed(writes.values()):
        if memory_write.disagreement is not None:
            size += len(memory_write.disagreement.stored_specs)
        if memory_write.absence is not None:
            size += memory_write.absence.chain_length
    return size


def possible_values(
    *, stored_by: str, stuff_spec: StuffSpec | None, disagreement: SpecDisagreement | None, is_stored_by_pipe_step: bool
) -> tuple[StoredSpec, ...] | None:
    """The values one side may leave under a name, as a disagreement lists them: the one value of a typed side, which `stored_by`
    names, or each value the side's own disagreement lists, with what stored it. `None` for a side nothing could type before
    the run, a pipe that does not resolve having stored it.
    """
    if stuff_spec is not None:
        return (StoredSpec(stored_by=stored_by, stuff_spec=stuff_spec, is_stored_by_pipe_step=is_stored_by_pipe_step),)
    if disagreement is not None:
        return disagreement.stored_specs
    return None


def is_same_value_spec(*, first_spec: StuffSpec | None, second_spec: StuffSpec | None) -> bool:
    """Whether two specs type the same value: the same concept and multiplicity. Presence aside, which an absence carries, and
    whether a list may hold gaps, since `X?[]` is an open list wherever multiplicities are compared (`spec_of_either_value`).
    """
    if first_spec is None or second_spec is None:
        return False
    return first_spec.concept == second_spec.concept and first_spec.multiplicity == second_spec.multiplicity


def spec_of_either_value(*, first_spec: StuffSpec | None, second_spec: StuffSpec | None) -> StuffSpec | None:
    """The spec of a name holding one of two values of the same spec (`is_same_value_spec`): a list that may hold failed items
    when either may, since validation cannot tell which of the two the run leaves.
    """
    if first_spec is not None and second_spec is not None and second_spec.optional_items:
        return second_spec
    return first_spec


class AlternativeWrites(NamedTuple):
    """What one alternative stores, and how a message names it, e.g. "outcome 'stash_parcel' of pipe 'stash_by_mode'"."""

    label: str
    writes: dict[str, MemoryWrite]


def merge_alternative_writes(*, alternatives: Sequence[AlternativeWrites]) -> dict[str, MemoryWrite]:
    """What a pipe stores when exactly one of several alternatives runs, as a condition runs one of its outcomes.

    A name is always written only if every alternative always writes it. It may hold an absence if any alternative may leave
    one. It keeps a spec only if every alternative storing it stores the same value spec; an alternative that does not store
    it leaves the caller's value, which the caller merges with what the name held before (`is_always_written` is then false).
    A name left untyped records why when it is seen before the run (`SpecDisagreement`), listing every value an alternative
    may leave: the alternatives typing it store it under different specs, or one of them stores it with a disagreement of its
    own. Otherwise an alternative that could not type it, a pipe that does not resolve having stored it, leaves it untyped
    with no disagreement.
    """
    # By name, in the order the alternatives first store them, what each alternative storing it stores, with its label.
    labeled_writes_by_name: dict[str, list[tuple[str, MemoryWrite]]] = {}
    for alternative in alternatives:
        for written_name, name_write in alternative.writes.items():
            labeled_writes_by_name.setdefault(written_name, []).append((alternative.label, name_write))
    merged_writes: dict[str, MemoryWrite] = {}
    for written_name, labeled_writes in labeled_writes_by_name.items():
        stored_writes = [name_write for _, name_write in labeled_writes]
        first_spec = stored_writes[0].stuff_spec
        is_typed = all(is_same_value_spec(first_spec=first_spec, second_spec=name_write.stuff_spec) for name_write in stored_writes)
        merged_spec = first_spec
        for name_write in stored_writes[1:]:
            merged_spec = spec_of_either_value(first_spec=merged_spec, second_spec=name_write.stuff_spec)
        absences = [name_write.absence for name_write in stored_writes if name_write.absence is not None]
        merged_writes[written_name] = MemoryWrite(
            stuff_spec=merged_spec if is_typed else None,
            disagreement=None if is_typed else _alternatives_disagreement(labeled_writes=labeled_writes),
            absence=absences[0] if absences else None,
            is_always_written=len(stored_writes) == len(alternatives) and all(name_write.is_always_written for name_write in stored_writes),
        )
    return merged_writes


def _alternatives_disagreement(*, labeled_writes: list[tuple[str, MemoryWrite]]) -> SpecDisagreement | None:
    """Why the alternatives storing a name leave it untyped, when it is seen before the run: the specs they store disagree, or
    one of them stores the name with a disagreement of its own. The disagreement lists every value an alternative may leave,
    those its own disagreement lists included, so that a step reading the name is checked against each. An alternative nothing
    could type, a pipe that does not resolve having stored the name, lists none. A value several alternatives lead to is
    listed once (`distinct_stored_specs`). `None` when the values listed agree.
    """
    stored_specs: list[StoredSpec] = []
    for label, name_write in labeled_writes:
        alternative_values = possible_values(
            stored_by=label, stuff_spec=name_write.stuff_spec, disagreement=name_write.disagreement, is_stored_by_pipe_step=True
        )
        if alternative_values is not None:
            stored_specs.extend(alternative_values)
    first_spec = stored_specs[0].stuff_spec if stored_specs else None
    if any(not is_same_value_spec(first_spec=first_spec, second_spec=stored_spec.stuff_spec) for stored_spec in stored_specs):
        return SpecDisagreement(stored_specs=distinct_stored_specs(stored_specs=stored_specs))
    return None


def taint_after_write(*, prior_taint: SlotTaint | None, memory_write: MemoryWrite) -> SlotTaint | None:
    """Why a name may hold an absence once a pipe stored it: the write's own reason, or, when the pipe may leave the name as
    it was, the reason it had before.
    """
    if memory_write.absence is not None:
        return memory_write.absence
    if memory_write.is_always_written:
        return None
    return prior_taint


def write_after_lift(*, memory_write: MemoryWrite, lift_taint: SlotTaint) -> MemoryWrite:
    """What a pipe that may be lifted stores under one name, joining the lift with a run, since the pipe may also run.

    The lift resolves a name the pipe always stores to an absence, which `lift_taint` describes, or to an empty list for a
    list (`PipeAbstract.lifted_companion_slots`), so such a single name may hold an absence, and a list never does. The lift
    leaves a name only some runs store as it was, as a run that does not store it does, so that write stands as runs make it.
    """
    if not memory_write.is_always_written:
        return memory_write
    if memory_write.stuff_spec is not None and memory_write.stuff_spec.is_multiple():
        return memory_write
    return memory_write.model_copy(update={"absence": lift_taint})


def writes_after_tolerated_failure(*, pipe_code: str, writes: dict[str, MemoryWrite]) -> dict[str, MemoryWrite]:
    """What a pipe whose output is declared `??` stores, joining a failure it tolerates with a run, since either may happen.

    A tolerated failure leaves the memory as the pipe found it, then resolves every name the pipe always stores as a lift
    does (`write_after_lift`), so such a single name may hold an absence. A name that may hold one already keeps its own reason.
    """
    return {
        written_name: memory_write
        if memory_write.absence is not None
        else write_after_lift(
            memory_write=memory_write,
            lift_taint=SlotTaint(source=f"a failure that pipe '{pipe_code}' tolerates (`??`)", origin_slot_name=written_name),
        )
        for written_name, memory_write in writes.items()
    }
