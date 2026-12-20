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
visited (`is_independent_of_walk`).

The memo rests on one assumption: a pipe is never changed in place after it is built, and a changed pipe enters a library
as a new pipe, which replaces the library's state token.

A memo is a cache, never part of what its controller is. Pydantic compares the private attributes of two models, where a
controller keeps its memo, so every memo compares equal to every other: two controllers of one definition are equal
whatever each has derived, and comparing them never walks from a memo to its owner, whose memo it would compare again
without end. A controller holds a memo from its creation, an empty one that is valid for no controller, so that no
comparison weighs a memo against none. A copy of a memo, by `copy`, `deepcopy` or pickling, is empty.
"""

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.interpreter_hub import get_concept_library, get_optional_pipe, get_pipe_library
from pipelex.pipe_machinery.memory_writes import MemoryWrite, SlotTaint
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
    # By the optional input the caller may not give, `None` for none: why the controller, asked for one value, may give nothing.
    single_output_absences: dict[str | None, SlotTaint | None] = Field(default_factory=dict[str | None, SlotTaint | None])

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


def copy_of_needed_inputs(*, needed_inputs: InputStuffSpecs) -> InputStuffSpecs:
    """A copy a caller may add to without changing what the memo keeps: the specs are shared, never changed in place."""
    return InputStuffSpecs(root=dict(needed_inputs.root))
