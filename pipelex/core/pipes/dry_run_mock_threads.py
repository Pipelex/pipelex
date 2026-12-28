"""The pool of worker threads that a dry run builds its mocks in, off the event loop.

A dry run builds a mock value for every input it is not given and every object a pipe would ask a model for, and a
caller's concept structure decides how much that is: objects nested in objects, texts filled to a field's `min_length`,
texts drawn from a field's `pattern`. That is pure Python work, bounded by the dry run's budgets
(`pipelex.core.pipes.declared_item_count`) but able to take seconds within them, so on the event loop it would hold up
every other request or activity the loop serves. Every mock build pipelex reaches from asynchronous code runs in this
pool, through `run_dry_run_mock_build`: the mock inputs of a run or a validation (`prepare_pipe_job`), the mock objects
of a dry object-generation or structured-search leaf, a spreadsheet read's mock records, a function pipe's mock output, a
compose pipe's fallback mock and a pipe signature's mock output.

The call runs in a copy of the caller's context, so it reads the budget scopes the caller opened and adds to the same
tally, whose adds are atomic across threads. The pool is bounded, like the method-load pool and for the same reason: a
burst of dry runs never takes the threads asyncio's default executor lends every other blocking call of the process.
"""

from collections.abc import Callable
from typing import ParamSpec, TypeVar

from pipelex.tools.misc.async_utils import WorkerThreads

_T = TypeVar("_T")
_P = ParamSpec("_P")

#: How many mock builds run at once in a process.
DRY_RUN_MOCK_MAX_THREADS = 4

DRY_RUN_MOCK_THREADS = WorkerThreads(name="pipelex-dry-run-mock", max_workers=DRY_RUN_MOCK_MAX_THREADS)


async def run_dry_run_mock_build(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Run a dry run's mock build in the dry-run mock pool, off the event loop, in a copy of the caller's context.

    A cancellation of the caller goes through only once the build has ended, or at once when no thread has taken it yet
    (`WorkerThreads.run`).
    """
    return await DRY_RUN_MOCK_THREADS.run(func, *args, **kwargs)
