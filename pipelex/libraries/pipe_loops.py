"""Loops of pipes calling each other: allowed when a condition gives them a way out, refused at load when none does.

A controller calls the pipes it references: a sequence its steps, a parallel its branches, a batch its branch pipe and a
condition the outcome it chooses. Pipes that call each other round a loop are a valid method when the loop passes through
a pipe that chooses (`PipeAbstract.chosen_outcomes`, a `PipeCondition`) and one of whose outcomes leaves it: a `continue`,
or a pipe from which the loop cannot be reached again. A run goes round such a loop until the condition chooses that way
out, each turn bounded by the runtime (`PipeRunParams.max_loop_turns`), and a dry run follows it once
(`PipeAbstract.run_pipe`). A loop with no such pipe on it can never end, so the load refuses it with `method.cycle`, naming
the loop in order.

The check works on the strongly connected components of the call graph, so it runs in time linear in the pipes and their
references whatever the shape of the graph. Within a component, every pipe that chooses an outcome leaving the component
is a way out; a loop that passes through none of them is a loop with no way out, and one exists exactly when the component
with those pipes taken out still holds a loop.
"""

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from mthds.protocol.problem.registry import CoreCode

from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.pipe_controllers.condition.special_outcome import SpecialOutcome

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


PipeResolver = Callable[[str], "PipeAbstract | None"]


def find_loop_without_exit(*, pipes: Iterable["PipeAbstract"], resolve_pipe: PipeResolver) -> list["PipeAbstract"] | None:
    """The first loop of pipes calling each other that no condition on it can leave, None when every loop has a way out.

    Args:
        pipes: The pipes of the library, each with the pipes it calls.
        resolve_pipe: Resolves a reference a pipe makes to the pipe it names, None for one that names no loaded pipe,
            such as a pipe of a package this library did not load, which cannot call back into it.

    Returns:
        The pipes around the loop, starting and ending with the same pipe, or None.
    """
    pipes_by_key: dict[str, PipeAbstract] = {}
    for pipe in pipes:
        pipes_by_key.setdefault(pipe.visit_key, pipe)
    # The call graph, each pipe's callees in a stable order so the loop reported is the same on every load.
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

    for component in _strongly_connected_components(callees_by_key=callees_by_key):
        is_loop = len(component) > 1 or any(key in callees_by_key[key] for key in component)
        if not is_loop:
            continue
        exit_keys = {key for key in component if _chooses_a_way_out(pipe=pipes_by_key[key], component=component, resolve_pipe=resolve_pipe)}
        loop_keys = _find_cycle(keys=sorted(component - exit_keys, key=lambda key: pipes_by_key[key].pipe_ref), callees_by_key=callees_by_key)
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
    raise LibraryLoadingError(msg).with_error_code(CoreCode.METHOD_CYCLE).with_params(kind="pipe", cycle=loop_codes)


def _chooses_a_way_out(*, pipe: "PipeAbstract", component: set[str], resolve_pipe: PipeResolver) -> bool:
    """Whether the pipe chooses among outcomes one of which leaves the loops of `component`.

    A `continue` leaves: the pipe returns without running anything. So does a pipe outside the component, from which none
    of its loops can be reached again. A `fail` stops the run, which ends no loop the way the method means it to.
    """
    outcomes = pipe.chosen_outcomes()
    if outcomes is None:
        return False
    for outcome in outcomes:
        if SpecialOutcome.is_fail(outcome):
            continue
        if SpecialOutcome.is_continue(outcome):
            return True
        target = resolve_pipe(outcome)
        if target is None or target.visit_key not in component:
            return True
    return False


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
