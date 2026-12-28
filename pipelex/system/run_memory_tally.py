"""What one run keeps in memory, totalled over its steps and its reads, and the question asked before it keeps more.

A run's steps and the leaves that read its stored values each bound their own work, and the run keeps what all of them give. The
outermost pipe run opens the run's tally (`PipeAbstract.run_pipe`), and every pipe, batch branch and read inside it joins it. A
leaf in another process counts its own call, and so does a load made outside any run.

The tally holds no limit and reads no setting: the work policy answers from the totals (`WorkPlace.RUN_MEMORY`), so the workflow
code of a run may count on it and reach the same answer when it is replayed.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable


class RunMemoryTally:
    """The values and the characters one run keeps, shared by its concurrent branches."""

    def __init__(self) -> None:
        self.nb_values = 0
        self.nb_characters = 0


_scoped_run_memory_tally: ContextVar[RunMemoryTally | None] = ContextVar("scoped_run_memory_tally", default=None)


@contextmanager
def scoped_run_memory_tally() -> Generator[RunMemoryTally, None, None]:
    """Count what the block keeps in memory on one tally: the one a scope around it opened, else a new one."""
    open_tally = _scoped_run_memory_tally.get()
    if open_tally is not None:
        yield open_tally
        return
    tally = RunMemoryTally()
    token = _scoped_run_memory_tally.set(tally)
    try:
        yield tally
    finally:
        _scoped_run_memory_tally.reset(token)


def ask_to_hold(*, values: int, characters: int) -> None:
    """Add what the run is about to keep to what it holds, and ask the work policy about the totals.

    Nothing is added when nobody will answer. Outside any scope the amounts are judged alone.

    Raises:
        WorkRefusedError: The policy refuses what the run would hold in all.
    """
    if not is_work_policy_askable():
        return
    tally = _scoped_run_memory_tally.get() or RunMemoryTally()
    tally.nb_values += values
    tally.nb_characters += characters
    check_work(place=WorkPlace.RUN_MEMORY, amounts={WorkMeasure.VALUES: tally.nb_values, WorkMeasure.CHARACTERS: tally.nb_characters})
