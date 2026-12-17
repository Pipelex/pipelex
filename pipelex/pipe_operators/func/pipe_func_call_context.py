"""The `PipeFunc` call in flight in this context, for the in-process executor to run.

A `PipeFunc` step imports and checks its own function before it runs (`PipeFunc.bind_function`), and the executor it
hands the call to receives only the step's ref and `function_name`, the shape every executor shares, sandboxes
included. In `direct` mode the step holds the function the executor must run and the names of the inputs whose files the
function is handed, and it may be a step no library holds, such as one built from its blueprint by a programmatic caller:
the step names both here, for the duration of the call, and the in-process executor takes them from here before it looks
the step up in the library.
"""

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, NamedTuple


class PipeFuncCallInFlight(NamedTuple):
    """One call of a `PipeFunc` step: the step, the function it bound, the names of the inputs it declares, and its output's concept."""

    pipe_ref: str
    function: Callable[..., Any]
    input_names: tuple[str, ...]
    output_concept_ref: str


_CALL_IN_FLIGHT: ContextVar[PipeFuncCallInFlight | None] = ContextVar("pipe_func_call_in_flight", default=None)


@contextmanager
def pipe_func_call_in_flight(*, pipe_ref: str, function: Callable[..., Any], input_names: Sequence[str], output_concept_ref: str) -> Generator[None]:
    """Name the function the step `pipe_ref` bound as the one its call runs, the inputs it declares and the concept of its
    output, for the scope.
    """
    token = _CALL_IN_FLIGHT.set(
        PipeFuncCallInFlight(pipe_ref=pipe_ref, function=function, input_names=tuple(input_names), output_concept_ref=output_concept_ref)
    )
    try:
        yield
    finally:
        _CALL_IN_FLIGHT.reset(token)


def get_pipe_func_call_in_flight(*, pipe_ref: str) -> PipeFuncCallInFlight | None:
    """The call of the step `pipe_ref` in flight in this context, or None when no such call is."""
    call_in_flight = _CALL_IN_FLIGHT.get()
    if call_in_flight is None or call_in_flight.pipe_ref != pipe_ref:
        return None
    return call_in_flight
