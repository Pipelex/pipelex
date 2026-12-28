"""The budget of pipe runs one run may start, whatever how they nest.

The stack limit, `[interpreter.pipe_run] pipe_stack_limit`, bounds how deeply pipe runs nest, which leaves how many a run
starts open: a controller whose steps or branches each run the level below again multiplies them with each level, so a
method of a few lines per level can start a number of pipe runs that doubles with each one. Every pipe run therefore adds
one to its run's tally (:func:`spend_pipe_run`), refused past the budget with
:class:`~pipelex.pipeline.exceptions.PipeRunBudgetError` before it starts.

**One tally per run, in one process.** The outermost pipe run opens the tally (:func:`scoped_pipe_run_budget`), and every
pipe run below it joins it, a batch's or a parallel's concurrent branches included, each run as a task in its own copy of
the context that shares the one mutable tally. A validation's sweep dry-runs each pipe of the bundle as a run of its own,
each with a tally of its own. The tally lives in one process, so a distributed run counts each part it runs elsewhere
against a budget of its own, such as each workflow a batch dispatches for one of its items: there the bound holds for each
such part, not for the run as a whole.

**The budget travels with the run.** `PipeRunParamsFactory` writes the deployment's `max_pipe_runs` into the run's
`PipeRunParams`, which a worker receives with its job, so the worker applies the budget its run was started with. This
module reads no configuration, so the pipe machinery can count without importing the configuration singleton.
"""

import threading
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from pipelex.pipe_run.copied_values import CopiedValuesTally
from pipelex.pipeline.exceptions import PipeRunBudgetError


class PipeRunTally:
    """The pipe runs one run has started so far, against its budget.

    The scope holds this one mutable object rather than a number, so every context copied from the scope's shares it: the
    concurrent branches of a batch or a parallel, each run as a task in its own copy of the context, all add to the same
    tally. Under asyncio an add runs between two awaits, so no other coroutine interleaves with it; the lock makes it
    atomic across threads too.
    """

    def __init__(self) -> None:
        # What the run copies as it binds values and starts branches, which the work policy is asked about.
        self.copied_values = CopiedValuesTally()
        self._started = 0
        self._lock = threading.Lock()

    @property
    def started(self) -> int:
        """How many pipe runs the run has started so far."""
        return self._started

    def add_within(self, *, budget: int) -> bool:
        """Count one more pipe run when the tally stays within `budget`, and say whether it did; past it, count nothing."""
        with self._lock:
            if self._started >= budget:
                return False
            self._started += 1
            return True


_scoped_pipe_run_tally: ContextVar[PipeRunTally | None] = ContextVar("scoped_pipe_run_tally", default=None)


@contextmanager
def scoped_pipe_run_budget() -> Generator[PipeRunTally, None, None]:
    """Count the pipe runs the block starts against one tally: the one a scope around it opened, else a new one."""
    open_tally = _scoped_pipe_run_tally.get()
    if open_tally is not None:
        yield open_tally
        return
    tally = PipeRunTally()
    token = _scoped_pipe_run_tally.set(tally)
    try:
        yield tally
    finally:
        _scoped_pipe_run_tally.reset(token)


def get_copied_values_tally() -> CopiedValuesTally:
    """The tally of what the current run copies, or a new one outside any run, such as for a controller called on its own."""
    open_tally = _scoped_pipe_run_tally.get()
    return open_tally.copied_values if open_tally is not None else CopiedValuesTally()


def spend_pipe_run(*, tally: PipeRunTally, pipe_code: str, budget: int) -> None:
    """Count the run of `pipe_code` about to start on `tally`, refused when it would pass the budget.

    Args:
        tally: The run's tally, from the budget scope the pipe run opened or joined.
        pipe_code: The pipe about to run, which a refusal names.
        budget: The run's budget, as its `PipeRunParams` carries it.

    Raises:
        PipeRunBudgetError: The run has already started as many pipe runs as its budget allows; nothing is counted.
    """
    if tally.add_within(budget=budget):
        return
    msg = (
        f"Running pipe '{pipe_code}' would start more than {budget} pipe runs in this run, the most this runtime starts "
        "for one run. Make the method run fewer pipes, such as with fewer steps or branches that each run the level below "
        "again, or raise `max_pipe_runs` under `[interpreter.pipe_run]` in `.pipelex/pipelex.toml`."
    )
    raise PipeRunBudgetError(msg, pipe_code=pipe_code, budget=budget)
