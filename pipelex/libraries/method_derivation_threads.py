"""The pool of worker threads that derivations over a loaded method run in, off the event loop.

Some work reads a method already loaded and derives something from it, and a large method makes it long: the I/O
artifacts, input forms and report projections a validation derives from its open library, the walk run setup makes from
the entry pipe to find which steps read a run's file inputs (`pipelex.pipeline.file_input_consumers`), the problem of
an invalid method, whose items each offer the close matches of the name they miss, and the library typing a run's data
from its concepts alone (`pipelex.libraries.concepts_libraries`). It fetches nothing and reads no method's files, but on
the event loop it would hold up every other request or activity the loop serves.

It runs here rather than in the method-load pool (`pipelex.libraries.method_load_threads`), whose loads can each hold a
thread for seconds while a package is fetched on a miss or a sandbox judges a method's requirements: sharing those few
threads, a derivation would wait behind loads it has nothing to do with, so slow fetches would delay validations and run
setups whose own method had long been loaded. The pool is bounded like the others, so a burst of derivations never takes
the threads asyncio's default executor lends every other blocking call of the process.

The call runs in a copy of the caller's context, so it reads the current library its caller set.
"""

from collections.abc import Callable
from typing import ParamSpec, TypeVar

from pipelex.tools.misc.async_utils import WorkerThreads

_T = TypeVar("_T")
_P = ParamSpec("_P")

#: How many derivations over a loaded method run at once in a process.
METHOD_DERIVATION_MAX_THREADS = 4

METHOD_DERIVATION_THREADS = WorkerThreads(name="pipelex-method-derivation", max_workers=METHOD_DERIVATION_MAX_THREADS)


async def run_method_derivation(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Run a derivation over an already loaded method in the method-derivation pool, off the event loop.

    The call runs in a copy of the caller's context, and a cancellation of the caller goes through only once the call
    has ended, or at once when no thread has taken it yet (`WorkerThreads.run`).
    """
    return await METHOD_DERIVATION_THREADS.run(func, *args, **kwargs)
