"""The pool of worker threads that a run's caller inputs are shaped, checked and bound in, off the event loop.

Shaping a caller's inputs builds every item of a structured input through its generated class, whose validators search
each field's `pattern`, and the entry pipe's input gate searches the `pattern` of every constrained slot in each of its
values. Both are pure Python work, bounded by the run's pattern-search budget (`pipelex.core.pipes.pattern_search_budgets`)
but able to take seconds within it, so on the event loop they would hold up every other request or activity the loop
serves. They run in this pool, through `run_input_work`: the shaping in `prepare_pipe_job` and the gate's contract check
in the content generator's ``check_input_contracts`` leaf (`check_input_contracts_with_texts`), which the entry pipe's input
gate calls. A `PipeStructure` step binding the records of the spreadsheet it was given to its row concept runs here too, for
the same reason: every cell is converted and every row validated.

The call runs in a copy of the caller's context, so it charges the budgets the caller opened. The pool is bounded, like
the method-load pool and for the same reason: a burst of runs never takes the threads asyncio's default executor lends
every other blocking call of the process.
"""

from collections.abc import Callable
from typing import ParamSpec, TypeVar

from pipelex.tools.misc.async_utils import WorkerThreads

_T = TypeVar("_T")
_P = ParamSpec("_P")

#: How many shapings, checks and bindings of run inputs run at once in a process.
RUN_INPUT_MAX_THREADS = 4

RUN_INPUT_THREADS = WorkerThreads(name="pipelex-run-input", max_workers=RUN_INPUT_MAX_THREADS)


async def run_input_work(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Shape, check or bind a run's inputs in the run-input pool, off the event loop, in a copy of the caller's context.

    A cancellation of the caller goes through only once the call has ended, or at once when no thread has taken it yet
    (`WorkerThreads.run`).
    """
    return await RUN_INPUT_THREADS.run(func, *args, **kwargs)
