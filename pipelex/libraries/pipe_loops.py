"""Loops of pipes calling each other: allowed when a condition gives them a way out, refused at load when none does.

A controller calls the pipes it references: a sequence its steps, a parallel its branches, a batch its branch pipe and a
condition the outcome it chooses. Pipes that call each other round a loop are a valid method when the loop passes through
a pipe that chooses (`PipeAbstract.chosen_outcomes`, a `PipeCondition`) and one of whose outcomes leaves it: a `continue`,
or a pipe whose run can end, even one going round loops of its own that have a way out. A run goes round such a loop
until the condition chooses that way out, each turn bounded by the runtime (`PipeRunParams.max_loop_turns`), and a dry run
follows it once (`PipeAbstract.run_pipe`). A loop with no such pipe on it can never end, so the load refuses it with `method.cycle`, naming
the loop in order.

The check asks which pipes can end: a pipe that calls nothing, a pipe that runs everything it calls once each of them can
end, and a condition with an outcome that can end, a `continue` or a pipe that can end. An outcome leading into another
loop that has its own way out can therefore end too, however the loops are nested. A `fail` ends no loop the way the
method means it to, so it counts only for a condition on no loop at all. The pipes that cannot end are exactly those that
go round a loop with no way out, and the check reports one such loop. It runs in time linear in the pipes and their
references, propagating from each pipe that ends to the pipes that call it.
"""

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, NamedTuple

from mthds.protocol.problem.registry import CoreCode, MethodCycleKind

from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.pipe_controllers.condition.special_outcome import SpecialOutcome

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


PipeResolver = Callable[[str], "PipeAbstract | None"]

# A loop of pipes calling each other: the `visit_key` of each of its pipes, with those of the pipes of the loop it calls.
PipeLoop = dict[str, tuple[str, ...]]


class PipeCallGraph(NamedTuple):
    """The pipes reached from some pipes through the pipes they call, and what each calls, by `visit_key`."""

    pipes_by_key: dict[str, "PipeAbstract"]
    # Each pipe's callees, once each and in a stable order, so what is read from the graph is the same on every load.
    callees_by_key: dict[str, list[str]]


def make_pipe_call_graph(*, pipes: Iterable["PipeAbstract"], resolve_pipe: PipeResolver) -> PipeCallGraph:
    """The call graph of `pipes` and of every pipe they reach, a reference `resolve_pipe` resolves to None left out."""
    pipes_by_key: dict[str, PipeAbstract] = {}
    for pipe in pipes:
        pipes_by_key.setdefault(pipe.visit_key, pipe)
    callees_by_key: dict[str, list[str]] = {}
    pending = list(pipes_by_key.values())
    while pending:
        pipe = pending.pop()
        if pipe.visit_key in callees_by_key:
            continue
        callee_keys: list[str] = []
        for dependency_ref in sorted(pipe.pipe_dependencies()):
            callee = resolve_pipe(dependency_ref)
            if callee is None:
                continue
            pipes_by_key.setdefault(callee.visit_key, callee)
            callee_keys.append(callee.visit_key)
            pending.append(callee)
        callees_by_key[pipe.visit_key] = list(dict.fromkeys(callee_keys))
    return PipeCallGraph(pipes_by_key=pipes_by_key, callees_by_key=callees_by_key)


def find_loop_of_each_pipe(*, pipe: "PipeAbstract", resolve_pipe: PipeResolver) -> dict[str, PipeLoop | None]:
    """The loop each pipe reached from `pipe` is on, itself included, by `visit_key`: None for a pipe on no loop.

    Loops sharing a pipe count as one, so two pipes are on one loop exactly when each reaches the other. It takes a time
    linear in the pipes reached and their references.
    """
    callees_by_key = make_pipe_call_graph(pipes=[pipe], resolve_pipe=resolve_pipe).callees_by_key
    loops_by_key: dict[str, PipeLoop | None] = {}
    for component in _strongly_connected_components(callees_by_key=callees_by_key):
        loop: PipeLoop | None = None
        if _is_loop(component=component, callees_by_key=callees_by_key):
            loop = {key: tuple(callee_key for callee_key in callees_by_key[key] if callee_key in component) for key in component}
        loops_by_key.update(dict.fromkeys(component, loop))
    return loops_by_key


def find_loop_without_exit(*, pipes: Iterable["PipeAbstract"], resolve_pipe: PipeResolver) -> list["PipeAbstract"] | None:
    """The first loop of pipes calling each other that no condition on it can leave, None when every loop has a way out.

    Args:
        pipes: The pipes of the library, each with the pipes it calls.
        resolve_pipe: Resolves a reference a pipe makes to the pipe it names, None for one that names no loaded pipe,
            such as a pipe of a package this library did not load, which cannot call back into it.

    Returns:
        The pipes around the loop, starting and ending with the same pipe, or None.
    """
    pipes_by_key, callees_by_key = make_pipe_call_graph(pipes=pipes, resolve_pipe=resolve_pipe)
    components = _strongly_connected_components(callees_by_key=callees_by_key)
    cyclic_keys: set[str] = set()
    for component in components:
        if _is_loop(component=component, callees_by_key=callees_by_key):
            cyclic_keys |= component
    ending_keys = _pipes_that_can_end(pipes_by_key=pipes_by_key, callees_by_key=callees_by_key, cyclic_keys=cyclic_keys, resolve_pipe=resolve_pipe)
    for component in components:
        stuck_keys = (component & cyclic_keys) - ending_keys
        if not stuck_keys:
            continue
        loop_keys = _find_cycle(keys=sorted(stuck_keys, key=lambda key: pipes_by_key[key].pipe_ref), callees_by_key=callees_by_key)
        if loop_keys is not None:
            return [pipes_by_key[key] for key in loop_keys]
    return None


def check_pipe_loops_have_exits(*, pipes: Iterable["PipeAbstract"], resolve_pipe: PipeResolver) -> None:
    """Refuse a library holding a loop of pipes calling each other that no condition on it can leave.

    Raises:
        LibraryLoadingError: With `method.cycle`, naming the loop in order, such as `a -> b -> c -> a`.
    """
    loop = find_loop_without_exit(pipes=pipes, resolve_pipe=resolve_pipe)
    if loop is None:
        return
    loop_text = " -> ".join(pipe.code for pipe in loop)
    msg = (
        f"These pipes call each other in a loop that nothing can leave: {loop_text}. A loop must pass through a PipeCondition "
        "with an outcome that leaves it, such as `continue` or a pipe that does not lead back into the loop, so that the run "
        "can stop going round it. Give one of its conditions such an outcome, or remove the call that closes the loop."
    )
    loop_codes = [pipe.code for pipe in loop]
    raise LibraryLoadingError(msg).with_error_code(CoreCode.METHOD_CYCLE).with_params(kind=MethodCycleKind.PIPE, cycle=loop_codes)


def _pipes_that_can_end(
    *,
    pipes_by_key: dict[str, "PipeAbstract"],
    callees_by_key: dict[str, list[str]],
    cyclic_keys: set[str],
    resolve_pipe: PipeResolver,
) -> set[str]:
    """The pipes whose run can end, rather than go round a loop for ever.

    A pipe that runs every pipe it calls can end once each of them can. A condition (`PipeAbstract.chosen_outcomes`) can end
    once one of its outcomes can: a `continue`, which runs nothing, a reference to no loaded pipe, which cannot call back
    into this library, or a pipe that can end. A `fail` stops the run, which ends no loop the way the method means it to,
    so it counts only for a condition on no loop (`cyclic_keys`).
    """
    ending_keys: set[str] = set()
    pending_keys: list[str] = []
    # For a pipe that runs all it calls, how many of its callees are not yet known to end.
    unended_count_by_key: dict[str, int] = {}
    callers_by_key: dict[str, list[str]] = {key: [] for key in callees_by_key}
    for key, callee_keys in callees_by_key.items():
        for callee_key in callee_keys:
            callers_by_key[callee_key].append(key)
    for key, callee_keys in callees_by_key.items():
        outcomes = pipes_by_key[key].chosen_outcomes()
        if outcomes is None:
            unended_count_by_key[key] = len(callee_keys)
            if not callee_keys:
                ending_keys.add(key)
                pending_keys.append(key)
            continue
        if _has_an_outcome_that_ends(outcomes=outcomes, is_on_a_loop=key in cyclic_keys, resolve_pipe=resolve_pipe):
            ending_keys.add(key)
            pending_keys.append(key)
    while pending_keys:
        ended_key = pending_keys.pop()
        for caller_key in callers_by_key[ended_key]:
            if caller_key in ending_keys:
                continue
            if caller_key in unended_count_by_key:
                unended_count_by_key[caller_key] -= 1
                if unended_count_by_key[caller_key] > 0:
                    continue
            # A condition calls only its outcomes, so one of them ending is a way out of it.
            ending_keys.add(caller_key)
            pending_keys.append(caller_key)
    return ending_keys


def _has_an_outcome_that_ends(*, outcomes: set[str], is_on_a_loop: bool, resolve_pipe: PipeResolver) -> bool:
    """Whether a condition has an outcome that ends whatever the other pipes do.

    That is a `continue`, a reference to no loaded pipe, or a `fail` when the condition is on no loop.
    """
    for outcome in outcomes:
        if SpecialOutcome.is_fail(outcome):
            if not is_on_a_loop:
                return True
            continue
        if SpecialOutcome.is_continue(outcome):
            return True
        if resolve_pipe(outcome) is None:
            return True
    return False


def _is_loop(*, component: set[str], callees_by_key: dict[str, list[str]]) -> bool:
    """Whether the pipes of a strongly connected component call each other round a loop: several pipes, or one calling itself."""
    return len(component) > 1 or any(key in callees_by_key[key] for key in component)


def _strongly_connected_components(*, callees_by_key: dict[str, list[str]]) -> list[set[str]]:
    """The strongly connected components of the call graph (Tarjan's algorithm, iterative so a long chain cannot reach the recursion limit)."""
    index_by_key: dict[str, int] = {}
    lowlink_by_key: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[set[str]] = []
    next_index = 0
    for root_key in callees_by_key:
        if root_key in index_by_key:
            continue
        # Each frame is a pipe and the position of the next callee to visit.
        frames: list[tuple[str, int]] = [(root_key, 0)]
        index_by_key[root_key] = lowlink_by_key[root_key] = next_index
        next_index += 1
        stack.append(root_key)
        on_stack.add(root_key)
        while frames:
            key, callee_position = frames[-1]
            callees = callees_by_key[key]
            if callee_position < len(callees):
                frames[-1] = (key, callee_position + 1)
                callee_key = callees[callee_position]
                if callee_key not in index_by_key:
                    index_by_key[callee_key] = lowlink_by_key[callee_key] = next_index
                    next_index += 1
                    stack.append(callee_key)
                    on_stack.add(callee_key)
                    frames.append((callee_key, 0))
                elif callee_key in on_stack:
                    lowlink_by_key[key] = min(lowlink_by_key[key], index_by_key[callee_key])
                continue
            frames.pop()
            if frames:
                caller_key = frames[-1][0]
                lowlink_by_key[caller_key] = min(lowlink_by_key[caller_key], lowlink_by_key[key])
            if lowlink_by_key[key] == index_by_key[key]:
                component: set[str] = set()
                while True:
                    member_key = stack.pop()
                    on_stack.discard(member_key)
                    component.add(member_key)
                    if member_key == key:
                        break
                components.append(component)
    return components


def _find_cycle(*, keys: list[str], callees_by_key: dict[str, list[str]]) -> list[str] | None:
    """A cycle among `keys` alone, following only calls between them, as the keys around it ending with the first; None when there is none."""
    allowed = set(keys)
    done: set[str] = set()
    for root_key in keys:
        if root_key in done:
            continue
        path: list[str] = [root_key]
        position_by_key: dict[str, int] = {root_key: 0}
        frames: list[tuple[str, int]] = [(root_key, 0)]
        while frames:
            key, callee_position = frames[-1]
            callees = [callee for callee in callees_by_key[key] if callee in allowed]
            if callee_position < len(callees):
                frames[-1] = (key, callee_position + 1)
                callee_key = callees[callee_position]
                if callee_key in position_by_key:
                    return [*path[position_by_key[callee_key] :], callee_key]
                if callee_key in done:
                    continue
                position_by_key[callee_key] = len(path)
                path.append(callee_key)
                frames.append((callee_key, 0))
                continue
            frames.pop()
            path.pop()
            del position_by_key[key]
            done.add(key)
    return None
