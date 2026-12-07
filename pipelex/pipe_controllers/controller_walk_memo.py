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
already visited. What a walk that cut a cycle short derives depends on what it visited, so a controller keeps only what a
walk that visited none of the pipes it reaches (`reachable_visit_keys`) derived: that is the same whatever else the walk
visited (`is_independent_of_walk`), and is the controller's own answer, the one a walk starting from it finds.

Each such derivation opens a walk of its own (`derive_in_walk`), and inside it a pipe of a cycle, which the walk reaches
with some pipe it reaches already visited, is derived once and kept for the rest of that walk: every path of the walk
that reaches it again reads what it derived first. A walk then derives each pipe it reaches once, whichever path reached
it, rather than once per path; what it keeps is dropped when it ends, since another walk reaches the cycle from elsewhere.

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
from typing import Any, Self, TypeVar, cast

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


def reachable_visit_keys(*, pipe: PipeAbstract) -> frozenset[str]:
    """The `visit_key` of every pipe `pipe` reaches through its pipe dependencies, at any depth, itself excepted."""
    reached_keys: set[str] = {pipe.visit_key}
    pending_pipes: list[PipeAbstract] = [pipe]
    while pending_pipes:
        pending_pipe = pending_pipes.pop()
        for dependency_code in pending_pipe.pipe_dependencies():
            dependency = get_optional_pipe(pipe_code=dependency_code)
            if dependency is None or dependency.visit_key in reached_keys:
                continue
            reached_keys.add(dependency.visit_key)
            pending_pipes.append(dependency)
    return frozenset(reached_keys - {pipe.visit_key})


def is_independent_of_walk(*, pipe: PipeAbstract, memo: ControllerWalkMemo, visited_pipes: set[str]) -> bool:
    """Whether what `pipe` derives inside a walk that visited `visited_pipes` is what it derives in any walk.

    It is unless the walk visited a pipe `pipe` reaches, which only a cycle does: the pipe's own walk then stops at that
    pipe, which it would otherwise enter.
    """
    if memo.reachable_visit_keys is None:
        memo.reachable_visit_keys = reachable_visit_keys(pipe=pipe)
    return memo.reachable_visit_keys.isdisjoint(visited_pipes)


class WalkQuantity(StrEnum):
    """What a controller derives by walking the pipes it reaches, named as the field of its memo that keeps it."""

    NEEDED_INPUTS = "needed_inputs"
    MEMORY_WRITES = "memory_writes"
    TYPED_FLOW = "typed_flow"
    ACCEPTED_DECLARED_NAMES = "accepted_declared_names"


WalkValueT = TypeVar("WalkValueT")

# What each walk under way in this context derived for the pipes of a cycle it reached, the innermost walk last.
_walk_memos: ContextVar[tuple[dict[tuple[str, WalkQuantity], Any], ...]] = ContextVar("walk_memos", default=())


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
    """What `pipe` derives as `quantity` inside a walk that visited `visited_pipes`, derived once per walk at most.

    Args:
        pipe: The controller deriving it.
        memo: The controller's memo for the current state of the libraries.
        quantity: What it derives, the field of the memo that keeps it.
        visited_pipes: The `visit_key` of each pipe the walk is inside of.
        derive: Derives it by walking the pipes the controller reaches.
        cut_value: What a walk finds at a pipe it is already inside of, or `None` where it never stops there.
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
    if cut_value is not None and pipe.visit_key in visited_pipes:
        return cut_value()
    walk_memos = _walk_memos.get()
    if is_independent_of_walk(pipe=pipe, memo=memo, visited_pipes=visited_pipes):
        kept = cast("WalkValueT | None", getattr(memo, quantity))
        if kept is not None:
            return kept
        # The controller's own answer, derived in a walk of its own and kept once per state of the libraries.
        token = _walk_memos.set((*walk_memos, {}))
        try:
            value = derive()
        finally:
            _walk_memos.reset(token)
        setattr(memo, quantity, value)
        return value
    # A pipe of a cycle: derived once per walk, whichever path of the walk reached it.
    if not walk_memos:
        token = _walk_memos.set(({},))
        try:
            return derive()
        finally:
            _walk_memos.reset(token)
    walk_memo = walk_memos[-1]
    entry_key = (pipe.visit_key, quantity)
    if entry_key in walk_memo:
        return cast("WalkValueT", walk_memo[entry_key])
    value = derive()
    walk_memo[entry_key] = value
    return value


def copy_of_needed_inputs(*, needed_inputs: InputStuffSpecs) -> InputStuffSpecs:
    """A copy a caller may add to without changing what the memo keeps: the specs are shared, never changed in place."""
    return InputStuffSpecs(root=dict(needed_inputs.root))
