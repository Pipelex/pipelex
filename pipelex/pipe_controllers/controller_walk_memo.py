"""What a controller derives by walking the pipes it reaches, kept once per state of the libraries they resolve in.

A controller's needed inputs, what it stores in its caller's memory and the variables it requires are each built by
walking its steps, outcomes or branches, and each of those pipes' own walk in turn. Without a memo, a pipe that several
controllers of a method reach is walked once per path leading to it, so a method whose levels each reach the level below
twice is walked a number of times that doubles with each level. Keeping what each controller derived makes every walk
visit each pipe once.

The memo records the state tokens of the current pipe and concept libraries (`library_state`) and is discarded once
either differs: a library that loads or removes a pipe or a concept, or another library where a pipe code resolves
differently, never reads what was derived before.

A walk is guarded against loops by the `visit_key` of each pipe it is inside of (`visited_pipes`), and stops at a pipe it
is already inside of. Every one of those pipes reaches the pipe being walked, so that pipe reaches one of them only when
both are on one loop (`PipeLoop`). A controller whose walk is inside no other pipe of its loop derives the same whatever
else the walk visited, and keeps it in the memo itself. Otherwise what it derives depends on the visited pipes its own
walk stops at, and on nothing else: two walks that stop at the same pipes explore the same pipes before them. So it is
kept by the pipes the walk stops at (`walk_stopping_keys`), in a memo of its own for each (`memo_for_walk`), and every
answer is the one a walk keeping nothing gives. For the same reason a controller hands each pipe it calls the visited
pipes its own walk stops at, with itself, rather than every pipe the walk is inside of: what is derived for a controller,
and the steps it takes, then follow from the controller and those pipes alone, whichever walk came first.

Pipes that call each other in many ways can still be walked from many different sets of stopping pipes, so the walks count
their steps (`LibraryWalks`): one for each pipe they look at, and one for each name they carry from it, with one more for
each value the name may hold when those values disagree and for each pipe an absence went through to reach it. Names and
calls that are only looked up, to find which inputs may be absent or which pipes a walk stops at, count for a fraction of a
step (`_LOOKUPS_PER_STEP`). All the walks made in one state of the libraries share one count, so a method's validation,
which walks from every pipe, has one budget however many pipes the method holds. Past `[interpreter.method_limits]
max_needed_inputs_walk_steps`, the method is refused (`NeededInputsWalkBudgetError`). The count never depends on the order
the pipes of a method are walked in. What a memo already holds is read without a step, and a validation works out
everything a run reads (`PipeController.walk_for_runs`), so a run of a validated method takes none. A run whose libraries
were loaded without being validated, such as a worker's, fills the memos itself, with a count of its own.

A condition whose outcomes need one name under different specs keeps the need of whichever outcome it reads last, in the
order of a set, which may differ from one process to the next. What such a condition needs may then differ between two
processes, and so may the steps of a sequence calling it, by about one for each of the sequence's steps.

The memo rests on one assumption: a pipe is never changed in place after it is built, and a changed pipe enters a library
as a new pipe, which replaces the library's state token.

A memo is a cache, never part of what its controller is. Pydantic compares the private attributes of two models, where a
controller keeps its memo, so every memo compares equal to every other: two controllers of one definition are equal
whatever each has derived, and comparing them never walks from a memo to its owner, whose memo it would compare again
without end. A controller holds a memo from its creation, an empty one that is valid for no controller, so that no
comparison weighs a memo against none. A copy of a memo, by `copy`, `deepcopy` or pickling, is empty.
"""

from typing import Any, Self, TypeVar, cast
from weakref import WeakValueDictionary

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.config import get_config
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.interpreter_hub import get_concept_library, get_optional_pipe, get_pipe_library
from pipelex.libraries.pipe_loops import PipeLoop, find_loop_of_each_pipe
from pipelex.pipe_controllers.binding.binding_derivation import ClassBackedConcepts, WalkableConcept
from pipelex.pipe_controllers.exceptions import NeededInputsWalkBudgetError
from pipelex.pipe_machinery.memory_writes import MemoryWrite, SlotTaint
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract

# How many lookups count as one step. A lookup only reads a name or a call already at hand, where a step reads a pipe's answer
# and carries it on, which takes tens of times as long.
_LOOKUPS_PER_STEP = 10


class LibraryWalks:
    """What the walks made in one state of the libraries share: the loops of the pipes, the declared structures their bindings
    go through, and the count of their steps.
    """

    def __init__(self, *, max_steps: int) -> None:
        self.max_steps = max_steps
        self.step_count = 0
        # The lookups made since the last ones that counted as a step.
        self._pending_lookup_count = 0
        # By `visit_key`, the loop each pipe reached so far is on, None for a pipe on none.
        self._loops_by_key: dict[str, PipeLoop | None] = {}
        # By library key, the concepts read so far whose fields are declared (`LibraryConceptWalkResolver`), so that a concept
        # many bindings read has its fields read once. Any change to the concepts makes another state, with walks of its own.
        self.declared_structures: dict[str, WalkableConcept] = {}
        # The same for the concepts whose structure is a Python class.
        self.class_backed_concepts = ClassBackedConcepts()

    def count_steps(self, *, nb_steps: int) -> None:
        """Count steps taken by a walk, refusing the method once the walks take more than their budget.

        Raises:
            NeededInputsWalkBudgetError: The walks of this state of the libraries passed the budget.
        """
        self.step_count += nb_steps
        if self.step_count > self.max_steps:
            raise NeededInputsWalkBudgetError(budget=self.max_steps)

    def count_lookups(self, *, nb_lookups: int) -> None:
        """Count lookups made by a walk, several of which make one step.

        Raises:
            NeededInputsWalkBudgetError: The walks of this state of the libraries passed the budget.
        """
        nb_steps, self._pending_lookup_count = divmod(self._pending_lookup_count + nb_lookups, _LOOKUPS_PER_STEP)
        self.count_steps(nb_steps=nb_steps)

    def loop_of(self, *, pipe: PipeAbstract) -> PipeLoop | None:
        """The loop `pipe` is on, None when it is on none. Each pipe and each of its references is looked at once for all the walks."""
        if pipe.visit_key not in self._loops_by_key:
            self._loops_by_key.update(find_loop_of_each_pipe(pipe=pipe, resolve_pipe=self._resolve_unsorted_pipe))
        return self._loops_by_key[pipe.visit_key]

    def _resolve_unsorted_pipe(self, pipe_ref: str) -> PipeAbstract | None:  # kw-only: ignore
        """The pipe a reference names, None for one whose loop is known: it reaches no pipe whose loop is not, so it is on none of theirs."""
        pipe = get_optional_pipe(pipe_code=pipe_ref)
        if pipe is None or pipe.visit_key in self._loops_by_key:
            return None
        return pipe


# By the state of the libraries they were made in, held by the memos valid for that state and gone with them.
_WALKS_BY_LIBRARY_STATE: WeakValueDictionary[tuple[int, int], LibraryWalks] = WeakValueDictionary()


def walks_in(*, library_state: tuple[int, int]) -> LibraryWalks:
    """What the walks made in this state of the libraries share, one object for all of them."""
    walks = _WALKS_BY_LIBRARY_STATE.get(library_state)
    if walks is None:
        walks = LibraryWalks(max_steps=get_config().interpreter.method_limits.max_needed_inputs_walk_steps)
        _WALKS_BY_LIBRARY_STATE[library_state] = walks
    return walks


class ControllerWalkMemo(BaseModel):
    """What one controller derived from one state of the libraries the pipes it reaches resolve in, kept so it is built once."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # The controller that built the memo, `None` for an empty memo, compared by identity only. A shallow copy of the
    # controller shares the memo object, and must not read it.
    owner: Any = Field(default=None, repr=False)
    # The state tokens of the pipe library and of the concept library the memo was built in, `(0, 0)` for an empty memo: no
    # library state has the token 0.
    library_state: tuple[int, int] = (0, 0)
    # What the walks of that state share, `None` for an empty memo.
    held_walks: LibraryWalks | None = Field(default=None, repr=False)
    # The visited pipes the walk deriving what the memo holds stops at, none for the controller's own memo.
    stopping_keys: frozenset[str] = frozenset()
    needed_inputs: InputStuffSpecs | None = None
    memory_writes: dict[str, MemoryWrite] | None = None
    required_variables: frozenset[str] | None = None
    # By the optional input the caller may not give, `None` for none: why the controller, asked for one value, may give nothing.
    single_output_absences: dict[str | None, SlotTaint | None] = Field(default_factory=dict[str | None, SlotTaint | None])
    # By the visited pipes a walk of the controller stops at, what such a walk derives, in a memo of the same kind, and that
    # same memo by the visited pipes of the controller's loop, so the stopping pipes are looked for once (`memo_for_walk`).
    memos_by_stopping_keys: dict[frozenset[str], Any] = Field(default_factory=dict[frozenset[str], Any], repr=False)
    memos_by_visited_on_loop: dict[frozenset[str], Any] = Field(default_factory=dict[frozenset[str], Any], repr=False)

    @classmethod
    def make_for(cls, *, owner: PipeAbstract, library_state: tuple[int, int]) -> Self:
        """An empty memo for what `owner` derives in the state of the libraries `library_state` names, the current one."""
        return cls(owner=owner, library_state=library_state, held_walks=walks_in(library_state=library_state))

    @property
    def walks(self) -> LibraryWalks:
        """What the walks of the memo's state of the libraries share.

        Raises:
            PipelexUnexpectedError: The memo is an empty one, valid for no controller.
        """
        if self.held_walks is None:
            msg = "An empty walk memo belongs to no state of the libraries, so it has no walks to count."
            raise PipelexUnexpectedError(msg)
        return self.held_walks

    def count_steps(self, *, nb_steps: int) -> None:
        """Count steps of the walk deriving something for this memo, never made when a memo answers, so asking again is free.

        Raises:
            NeededInputsWalkBudgetError: The walks of this state of the libraries passed their budget.
        """
        self.walks.count_steps(nb_steps=nb_steps)

    def count_lookups(self, *, nb_lookups: int) -> None:
        """Count lookups of the walk deriving something for this memo, as `count_steps` counts its steps.

        Raises:
            NeededInputsWalkBudgetError: The walks of this state of the libraries passed their budget.
        """
        self.walks.count_lookups(nb_lookups=nb_lookups)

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


WalkMemoT = TypeVar("WalkMemoT", bound=ControllerWalkMemo)


def walk_stopping_keys(*, pipe: PipeAbstract, loop: PipeLoop, visited_pipes: frozenset[str], walks: LibraryWalks) -> frozenset[str]:
    """The `visit_key` of each pipe the walk of `pipe`, made inside `visited_pipes`, stops at.

    They are the visited pipes that `pipe` reaches through pipes the walk is not inside of, all on its loop.
    """
    reached_keys: set[str] = {pipe.visit_key}
    stopping_keys: set[str] = set()
    pending_keys: list[str] = [pipe.visit_key]
    nb_calls_followed = 0
    while pending_keys:
        callee_keys = loop[pending_keys.pop()]
        nb_calls_followed += len(callee_keys)
        for callee_key in callee_keys:
            if callee_key in reached_keys:
                continue
            reached_keys.add(callee_key)
            if callee_key in visited_pipes:
                stopping_keys.add(callee_key)
            else:
                pending_keys.append(callee_key)
    walks.count_lookups(nb_lookups=nb_calls_followed)
    return frozenset(stopping_keys)


def memo_for_walk(*, pipe: PipeAbstract, memo: WalkMemoT, visited_pipes: set[str]) -> WalkMemoT:
    """The memo holding what `pipe` derives inside a walk that visited `visited_pipes`: `memo`, its own, or the one of
    `memo`'s that the walks stopping at the same pipes share.

    Raises:
        NeededInputsWalkBudgetError: The walks of this state of the libraries passed their budget.
    """
    if not visited_pipes:
        return memo
    loop = memo.walks.loop_of(pipe=pipe)
    if loop is None:
        return memo
    visited_on_loop = frozenset(key for key in visited_pipes if key in loop)
    if not visited_on_loop:
        return memo
    cut_walk_memo = memo.memos_by_visited_on_loop.get(visited_on_loop)
    if cut_walk_memo is None:
        memo.walks.count_steps(nb_steps=len(visited_on_loop))
        stopping_keys = walk_stopping_keys(pipe=pipe, loop=loop, visited_pipes=visited_on_loop, walks=memo.walks)
        cut_walk_memo = memo.memos_by_stopping_keys.get(stopping_keys)
        if cut_walk_memo is None:
            cut_walk_memo = memo.__class__(
                owner=memo.owner, library_state=memo.library_state, held_walks=memo.held_walks, stopping_keys=stopping_keys
            )
            memo.memos_by_stopping_keys[stopping_keys] = cut_walk_memo
        memo.memos_by_visited_on_loop[visited_on_loop] = cut_walk_memo
    return cast("WalkMemoT", cut_walk_memo)


def copy_of_needed_inputs(*, needed_inputs: InputStuffSpecs) -> InputStuffSpecs:
    """A copy a caller may add to without changing what the memo keeps: the specs are shared, never changed in place."""
    return InputStuffSpecs(root=dict(needed_inputs.root))
