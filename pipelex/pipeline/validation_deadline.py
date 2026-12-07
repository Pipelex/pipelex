"""The deadline of one in-process validation's dry runs.

A validation dry-runs every pipe of the method on mock inputs, and once more to draw its graph. A dry run calls no
model, so an ordinary method validates in seconds, but a method whose every level runs the level below several times
makes its dry runs start many pipe runs, on the event loop of the process that validates it. The in-process validation
(`validate_bundles_in_process`) opens a deadline of `[interpreter.method_limits] max_validation_dry_run_seconds` when it
starts, and each stretch of its dry runs, the sweep of its pipes and the dry run of its graph, runs under it: past it the
dry run under way is cancelled at its next pipe run, every pipe run handing the event loop back before it starts, and the
validation is refused with `ValidationDeadlineError`. A dry run outside such a validation, and every run, has no deadline.
"""

import asyncio
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import NamedTuple

from pipelex.config import get_config
from pipelex.pipeline.exceptions import ValidationDeadlineError


class _ValidationDeadline(NamedTuple):
    """When the dry runs of the validation in scope must have ended, on the event loop's clock, and the limit it came from."""

    when: float
    limit_seconds: float


_validation_deadline: ContextVar[_ValidationDeadline | None] = ContextVar("validation_deadline", default=None)


@contextmanager
def scoped_validation_deadline() -> Generator[None]:
    """Open the deadline of one validation's dry runs, `max_validation_dry_run_seconds` from now, unless one is open.

    A deadline already in scope is kept, so a validation nested in another ends with the outer one. Must be entered
    with an event loop running: the deadline is read on its clock.
    """
    if _validation_deadline.get() is not None:
        yield
        return
    limit_seconds = get_config().interpreter.method_limits.max_validation_dry_run_seconds
    deadline = _ValidationDeadline(when=asyncio.get_running_loop().time() + limit_seconds, limit_seconds=limit_seconds)
    token = _validation_deadline.set(deadline)
    try:
        yield
    finally:
        _validation_deadline.reset(token)


@asynccontextmanager
async def within_validation_deadline() -> AsyncGenerator[None]:
    """Run the dry runs inside under the deadline in scope, refusing the validation once it passes.

    With no deadline in scope, such as a dry run outside an in-process validation, nothing is bounded.

    Raises:
        ValidationDeadlineError: The deadline passed before the dry runs inside ended.
    """
    deadline = _validation_deadline.get()
    if deadline is None:
        yield
        return
    timeout = asyncio.timeout_at(deadline.when)
    try:
        async with timeout:
            yield
    except TimeoutError as timeout_error:
        # Only this deadline's expiry refuses the validation: a timeout of the dry runs' own propagates as it is.
        if not timeout.expired():
            raise
        msg = f"The validation's dry runs ran past {deadline.limit_seconds} seconds and were stopped."
        raise ValidationDeadlineError(msg, limit_seconds=deadline.limit_seconds) from timeout_error
