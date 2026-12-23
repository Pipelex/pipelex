"""A scope that watches every pipe run made inside it, whichever controller started it.

Every pipe run goes through `PipeAbstract.run_pipe`, the routed ones (a sequence's steps, a batch's branches) and the
direct ones alike (a condition's outcomes in a dry run, a parallel's branches), so it is the one place that sees each of
them. A validation sweep watches them to know which pipes its dry runs reached, with which inputs, and which of those runs
succeeded (`pipelex.pipeline.dry_run_coverage`).

The watcher is a context variable, for the reasons the sweep's other scopes are: the asyncio tasks a controller's fan-out
spawns inherit it, and concurrent sweeps never mix. Outside such a scope nothing watches, and a pipe run pays one
context variable read.
"""

from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pipelex.core.memory.working_memory import WorkingMemory
    from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
    from pipelex.pipe_run.pipe_run_params import PipeRunParams


class WatchedPipe(Protocol):
    """What a watcher reads of the pipe whose run it watches: every pipe has it (`PipeAbstract`)."""

    @property
    def pipe_ref(self) -> str: ...

    @property
    def visit_key(self) -> str: ...

    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> "InputStuffSpecs": ...


class PipeRunWatcher(Protocol):
    """What watches the pipe runs of a scope."""

    def watch(self, *, pipe: WatchedPipe, working_memory: "WorkingMemory", pipe_run_params: "PipeRunParams") -> AbstractContextManager[None]:
        """The scope of one pipe run, entered before the pipe runs and left when it ends.

        It is left normally when the pipe returned, and by the pipe's exception when it failed, which it never swallows.
        """
        ...


_pipe_run_watcher: ContextVar[PipeRunWatcher | None] = ContextVar("pipe_run_watcher", default=None)


def get_pipe_run_watcher() -> PipeRunWatcher | None:
    """The watcher of the pipe runs made in this context, if a scope installed one."""
    return _pipe_run_watcher.get()


@contextmanager
def watching_pipe_runs(*, watcher: PipeRunWatcher) -> Generator[None, None, None]:
    """Have ``watcher`` watch every pipe run made inside this scope, the ones a controller starts included."""
    token = _pipe_run_watcher.set(watcher)
    try:
        yield
    finally:
        _pipe_run_watcher.reset(token)
