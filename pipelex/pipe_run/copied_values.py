"""The values a run copies as it binds them and as it starts branches, and the questions asked before each copy.

A binding step binds a deep copy, and each branch of a batch or a parallel starts on a deep copy of what it may read, so
a short method can copy one value many times over. Each such place states to the work policy
(`pipelex.system.work_policy`) what the run will have copied in all, this copy included, before it makes it.

The amounts live on the run's `CopiedValuesTally`, which its `PipeRunTally` holds, so the concurrent branches of the run
add to the same one. Nothing is counted when nobody will answer, nor in workflow code an orchestrator replays, where the
question may not be asked.
"""

import threading
from collections.abc import Generator, Iterable
from contextlib import contextmanager

from pipelex.core.stuffs.held_values import count_held_values
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable

# How many values a fan-out counts between two questions: the branches of one batch can hold many times the memory's values.
_VALUES_BETWEEN_QUESTIONS = 100_000


def count_copied_values(*, value: object) -> int:
    """How many values a deep copy of `value` copies, or 0 when the work policy will not be asked, so that nothing is counted for no one."""
    return count_held_values(value=value) if is_work_policy_askable() else 0


class CopiedValuesTally:
    """What one run has copied so far, and what its branches at work hold. Shared by every branch of the run.

    An amount is added before the question is asked: a refusal ends the run, and two branches asking from two threads
    each state the other's work.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bound_values = 0
        self._started_branches = 0
        self._branch_values = 0
        self._live_branches = 0
        self._live_values = 0

    def ask_to_bind(self, *, value: object) -> None:
        """Ask before a binding copies `value`.

        Raises:
            WorkRefusedError: The policy refuses the copy.
        """
        if not is_work_policy_askable():
            return
        nb_values = count_copied_values(value=value)
        with self._lock:
            self._bound_values += nb_values
            bound_values = self._bound_values
        check_work(place=WorkPlace.VALUE_BINDING, amounts={WorkMeasure.VALUES: bound_values})

    def ask_to_fan_out(self, *, branch_count: int, copied_values: Iterable[int]) -> None:
        """Ask before a batch or a parallel starts its branches, and as their values are counted, so that a long count stops at a refusal.

        Args:
            branch_count: How many branches it starts.
            copied_values: How many values each of them starts with a copy of (`count_copied_values`), read only when the policy is asked.

        Raises:
            WorkRefusedError: The policy refuses the branches.
        """
        if not is_work_policy_askable():
            return
        with self._lock:
            self._started_branches += branch_count
        nb_unasked_values = 0
        for branch_values in copied_values:
            nb_unasked_values += branch_values
            if nb_unasked_values >= _VALUES_BETWEEN_QUESTIONS:
                self._ask_about_branch_values(added_values=nb_unasked_values)
                nb_unasked_values = 0
        self._ask_about_branch_values(added_values=nb_unasked_values)

    def _ask_about_branch_values(self, *, added_values: int) -> None:
        with self._lock:
            self._branch_values += added_values
            amounts = {WorkMeasure.ITEMS: self._started_branches, WorkMeasure.VALUES: self._branch_values}
        check_work(place=WorkPlace.BRANCH_FAN_OUT, amounts=amounts)

    @contextmanager
    def live_branch(self, *, copied_values: int) -> Generator[None, None, None]:
        """Count one branch as at work for the length of the block, asking before it starts.

        Args:
            copied_values: How many values the branch starts with a copy of (`count_copied_values`).

        Raises:
            WorkRefusedError: The policy refuses one more branch at work.
        """
        if not is_work_policy_askable():
            yield
            return
        with self._lock:
            self._live_branches += 1
            self._live_values += copied_values
            amounts = {WorkMeasure.ITEMS: self._live_branches, WorkMeasure.VALUES: self._live_values}
        try:
            check_work(place=WorkPlace.LIVE_BRANCHES, amounts=amounts)
            yield
        finally:
            with self._lock:
                self._live_branches -= 1
                self._live_values -= copied_values
