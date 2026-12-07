"""What a controller derives by walking the pipes it reaches, kept once per state of the libraries they resolve in.

A controller's needed inputs, what it stores in its caller's memory and the variables it requires are each built by
walking its steps, outcomes or branches, and each of those pipes' own walk in turn. Without a memo, a pipe that several
controllers of a method reach is walked once per path leading to it, so a method whose levels each reach the level below
twice is walked a number of times that doubles with each level. Keeping what each controller derived makes every walk
visit each pipe once.

The memo records the state tokens of the current pipe and concept libraries (`library_state`) and is discarded once
either differs: a library that loads or removes a pipe or a concept, or another library where a pipe code resolves
differently, never reads what was derived before.

A walk is guarded against cycles by the `visit_key` of each pipe it is inside of (`visited_pipes`), and stops at a pipe it
already visited. A pipe in no cycle is never reached again below itself, so what it derives is the same in every walk and is
kept as soon as it is derived. A pipe in a cycle, one that reaches itself through its pipe dependencies, derives what the
whole cycle settles on instead (`derive_in_walk`): the first walk to reach the cycle derives what each of its pipes asks
for, starting from what a walk stopping at a pipe already visited finds, then derives each of them again from what the
others last derived until nothing changes, and keeps it all. What a pipe in a cycle derives is then the same whichever pipe
the walk reached the cycle by, and each of its pipes is derived a bounded number of times per state of the libraries rather
than once per path leading to it.

The memo rests on one assumption: a pipe is never changed in place after it is built, and a changed pipe enters a library
as a new pipe, which replaces the library's state token.

A memo is a cache, never part of what its controller is. Pydantic compares the private attributes of two models, where a
controller keeps its memo, so every memo compares equal to every other: two controllers of one definition are equal
whatever each has derived, and comparing them never walks from a memo to its owner, whose memo it would compare again
without end. A controller holds a memo from its creation, an empty one that is valid for no controller, so that no
comparison weighs a memo against none. A copy of a memo, by `copy`, `deepcopy` or pickling, is empty.
"""

from collections.abc import Callable
from contextvars import ContextVar
from enum import StrEnum
from typing import Any, NamedTuple, Self, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.interpreter_hub import get_concept_library, get_optional_pipe, get_pipe_library
from pipelex.pipe_machinery.memory_writes import MemoryWrite
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


class ControllerWalkMemo(BaseModel):
    """What one controller derived from one state of the libraries the pipes it reaches resolve in, kept so it is built once."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # The controller that built the memo, `None` for an empty memo, compared by identity only. A shallow copy of the
    # controller shares the memo object, and must not read it.
    owner: Any = Field(default=None, repr=False)
    # The state tokens of the pipe library and of the concept library the memo was built in, `(0, 0)` for an empty memo: no
    # library state has the token 0.
    library_state: tuple[int, int] = (0, 0)
    # The `visit_key` of every pipe the controller reaches through its pipe dependencies, at any depth, itself excepted.
    reachable_visit_keys: frozenset[str] | None = None
    # Whether the controller reaches itself through its pipe dependencies: whether it is in a cycle.
    reaches_itself: bool | None = None
    needed_inputs: InputStuffSpecs | None = None
    memory_writes: dict[str, MemoryWrite] | None = None
    required_variables: frozenset[str] | None = None

    def is_valid_for(self, *, owner: object, library_state: tuple[int, int]) -> bool:
        return self.owner is owner and self.library_state == library_state

    @override
    def __eq__(self, other: object) -> bool:
        """Every memo equals every other, so that what a controller derived never takes part in what it equals."""
        if isinstance(other, ControllerWalkMemo):
            return True
        return NotImplemented

    # A memo is never hashed, as the controller holding it, a mutable model, is not. Python's own idiom for an unhashable
    # class beside its `__eq__`, which mypy reads as an override of `object.__hash__`.
    __hash__ = None  # type: ignore[assignment]

    @override
    def __copy__(self) -> Self:
        """A copy is empty: what the memo derived belongs to the controller that built it."""
        return self.__class__()

    @override
    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        """A copy is empty, and never copies the controller that owns the memo, which would copy the memo again."""
        return self.__class__()

    @override
    def __reduce__(self) -> tuple[type[Self], tuple[()]]:
        """A pickled memo comes back empty, as a copy does: the controller unpickled beside it never built what it derived."""
        return (self.__class__, ())


def current_library_state() -> tuple[int, int]:
    """The state tokens of the current pipe library and concept library, which a memo is valid for."""
    return (get_pipe_library().state_token, get_concept_library().state_token)


class WalkQuantity(StrEnum):
    """What a controller derives by walking the pipes it reaches, named as the field of its memo that keeps it."""

    NEEDED_INPUTS = "needed_inputs"
    MEMORY_WRITES = "memory_writes"
    TYPED_FLOW = "typed_flow"
    ACCEPTED_DECLARED_NAMES = "accepted_declared_names"


WalkValueT = TypeVar("WalkValueT")

# How many times the pipes of a cycle are derived again from what the others last derived, at most. What they derive stops
# changing after a few passes, about as many as its cycles nest; a cycle that has not settled by then keeps what its last
# pass derived, so the walk stays bounded whatever the method.
_MAX_CYCLE_PASSES = 10


def _ensure_reach(*, pipe: PipeAbstract, memo: ControllerWalkMemo) -> frozenset[str]:
    """The `visit_key` of every pipe `pipe` reaches, itself excepted, found once per memo with whether it reaches itself."""
    if memo.reachable_visit_keys is not None:
        return memo.reachable_visit_keys
    reached_keys: set[str] = set()
    reaches_itself = False
    pending_pipes: list[PipeAbstract] = [pipe]
    while pending_pipes:
        pending_pipe = pending_pipes.pop()
        for dependency_code in pending_pipe.pipe_dependencies():
            dependency = get_optional_pipe(pipe_code=dependency_code)
            if dependency is None:
                continue
            if dependency.visit_key == pipe.visit_key:
                reaches_itself = True
                continue
            if dependency.visit_key in reached_keys:
                continue
            reached_keys.add(dependency.visit_key)
            pending_pipes.append(dependency)
    memo.reaches_itself = reaches_itself
    memo.reachable_visit_keys = frozenset(reached_keys)
    return memo.reachable_visit_keys


class _CycleEntry(NamedTuple):
    """One thing one pipe of a cycle derives, with how to derive it again and the memo it is kept in once the cycle settles."""

    memo: ControllerWalkMemo
    quantity: WalkQuantity
    derive: Callable[[], Any]


class _CycleWalk:
    """The walk of the pipes of one cycle, the pipes that reach one pipe and that it reaches, until what they derive settles.

    The pipes of the cycle ask each other for what they derive, through `derive_in_walk`, which answers from this walk. It
    holds what each pipe of the cycle last derived (`values`), in the order each was first derived, so that a pipe is
    derived again after the pipes it asks.
    """

    def __init__(self, *, root: PipeAbstract, root_reach: frozenset[str]) -> None:
        self.root_key = root.visit_key
        self.root_reach = root_reach
        self.values: dict[tuple[str, WalkQuantity], Any] = {}
        self.entries: dict[tuple[str, WalkQuantity], _CycleEntry] = {}
        self.in_progress: set[tuple[str, WalkQuantity]] = set()
        self.is_cut = False

    def includes(self, *, pipe: PipeAbstract, reach: frozenset[str]) -> bool:
        """Whether `pipe`, which reaches the pipes `reach`, is in the cycle: it reaches the root of the walk and is reached by it."""
        return pipe.visit_key == self.root_key or (pipe.visit_key in self.root_reach and self.root_key in reach)

    def value_of(
        self,
        *,
        pipe: PipeAbstract,
        memo: ControllerWalkMemo,
        quantity: WalkQuantity,
        visited_pipes: set[str],
        derive: Callable[[], Any],
        cut_value: Callable[[], Any] | None,
    ) -> Any:
        """What `pipe` of the cycle derives, as this walk last derived it.

        The first time it is asked, it is derived then. A pipe the walk is already inside of, which a walk without a memo
        stops at, answers what a stop finds until it is derived again.
        """
        entry_key = (pipe.visit_key, quantity)
        if entry_key in self.values:
            return self.values[entry_key]
        kept = getattr(memo, quantity)
        if kept is not None:
            # Settled by an earlier walk of this cycle, which derived everything it depends on.
            return kept
        if cut_value is not None and (entry_key in self.in_progress or pipe.visit_key in visited_pipes):
            self.is_cut = True
            if entry_key not in self.in_progress:
                self.values[entry_key] = cut_value()
                self.entries[entry_key] = _CycleEntry(memo=memo, quantity=quantity, derive=derive)
            return cut_value()
        self.in_progress.add(entry_key)
        try:
            value = derive()
        finally:
            self.in_progress.discard(entry_key)
        self.values[entry_key] = value
        self.entries[entry_key] = _CycleEntry(memo=memo, quantity=quantity, derive=derive)
        return value

    def settle(self) -> None:
        """Derive every pipe of the cycle again from what the others last derived until nothing changes, then keep it all."""
        is_changed = self.is_cut
        pass_count = 0
        while is_changed and pass_count < _MAX_CYCLE_PASSES:
            pass_count += 1
            self.is_cut = False
            entry_count = len(self.entries)
            is_changed = False
            for entry_key, entry in list(self.entries.items()):
                value = entry.derive()
                if value != self.values[entry_key]:
                    self.values[entry_key] = value
                    is_changed = True
            is_changed = is_changed or self.is_cut or len(self.entries) != entry_count
        for entry_key, entry in self.entries.items():
            setattr(entry.memo, entry.quantity, self.values[entry_key])


# The walks of the cycles being settled in this context, the innermost last: a pipe of a cycle reaches only cycles below it.
_cycle_walks: ContextVar[tuple[_CycleWalk, ...]] = ContextVar("cycle_walks", default=())


def derive_in_walk(
    *,
    pipe: PipeAbstract,
    memo: ControllerWalkMemo,
    quantity: WalkQuantity,
    visited_pipes: set[str],
    derive: Callable[[], WalkValueT],
    cut_value: Callable[[], WalkValueT] | None,
    copy: Callable[[WalkValueT], WalkValueT] | None = None,
) -> WalkValueT:
    """What `pipe` derives as `quantity` inside a walk that visited `visited_pipes`, from its memo once it is derived.

    Args:
        pipe: The controller deriving it.
        memo: The controller's memo for the current state of the libraries.
        quantity: What it derives, the field of the memo that keeps it.
        visited_pipes: The `visit_key` of each pipe the walk is inside of.
        derive: Derives it by walking the pipes the controller reaches.
        cut_value: What a walk that stops at a pipe it is already inside of finds, or `None` where no walk stops.
        copy: A copy of a kept value that the caller may change without changing what is kept, `None` for a value no
            caller changes.
    """
    value = _derive_in_walk(pipe=pipe, memo=memo, quantity=quantity, visited_pipes=visited_pipes, derive=derive, cut_value=cut_value)
    return value if copy is None else copy(value)


def _derive_in_walk(
    *,
    pipe: PipeAbstract,
    memo: ControllerWalkMemo,
    quantity: WalkQuantity,
    visited_pipes: set[str],
    derive: Callable[[], WalkValueT],
    cut_value: Callable[[], WalkValueT] | None,
) -> WalkValueT:
    """What `derive_in_walk` answers, possibly the very value kept."""
    reach = _ensure_reach(pipe=pipe, memo=memo)
    if not memo.reaches_itself:
        # In no cycle: the walk never reaches the pipe again below itself, so what it derives is the same in every walk.
        if cut_value is not None and pipe.visit_key in visited_pipes:
            return cut_value()
        is_kept = reach.isdisjoint(visited_pipes)
        kept = cast("WalkValueT | None", getattr(memo, quantity))
        if is_kept and kept is not None:
            return kept
        value = derive()
        if is_kept:
            setattr(memo, quantity, value)
        return value
    cycle_walks = _cycle_walks.get()
    for cycle_walk in reversed(cycle_walks):
        if cycle_walk.includes(pipe=pipe, reach=reach):
            value = cycle_walk.value_of(pipe=pipe, memo=memo, quantity=quantity, visited_pipes=visited_pipes, derive=derive, cut_value=cut_value)
            return cast("WalkValueT", value)
    kept = cast("WalkValueT | None", getattr(memo, quantity))
    if kept is not None:
        return kept
    cycle_walk = _CycleWalk(root=pipe, root_reach=reach)
    token = _cycle_walks.set((*cycle_walks, cycle_walk))
    try:
        cycle_walk.value_of(pipe=pipe, memo=memo, quantity=quantity, visited_pipes=visited_pipes, derive=derive, cut_value=cut_value)
        cycle_walk.settle()
    finally:
        _cycle_walks.reset(token)
    return cast("WalkValueT", cycle_walk.values[pipe.visit_key, quantity])


def copy_of_needed_inputs(*, needed_inputs: InputStuffSpecs) -> InputStuffSpecs:
    """A copy a caller may add to without changing what the memo keeps: the specs are shared, never changed in place."""
    return InputStuffSpecs(root=dict(needed_inputs.root))
