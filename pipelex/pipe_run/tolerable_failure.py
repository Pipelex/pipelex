"""The one decision that a failure is tolerated: the output marker `??`, applied to the run of a pipe.

A pipe whose output is declared `??` turns its own failure into an absence of the kind `failed`, which carries the problem the
run would have failed with, and the run goes on. The pipe router applies it around the run of every pipe
(`PipeRouterProtocol.run`), so a single step, a branch of a parallel, an outcome of a condition and an item of a batch meet the
same rule. `pipelex.pipe_run.failure_tolerance` writes the absence of a failure tolerated here.

The decision is a pure function of the pipe's declaration, the run's params and the failure, so a durable execution that replays
it decides the same. A failure is tolerated when all of these hold:

- the pipe's output is declared `??` and the run asks it for a single value: a list carries no marker, so a pipe asked for
  several items tolerates nothing in that run;
- the run is live: a dry run spends nothing and proves the method, so a failure there is a fault of the method to report;
- the registry declares the failure's code `tolerable`, the core registry for a core code and Pipelex's own for its codes. A
  code neither registry holds is not tolerable;
- the failure hides no refusal made for security, no cancellation and no end of the run, whatever wraps it;
- when several branches or items failed, every one of their failures is tolerable: the first stands for the others, and the
  outcome does not depend on which came first;
- the run had started: a request refused at its entry pipe's gate, such as one whose forced input is absent, is refused
  whatever the main pipe declares.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

from mthds.protocol.problem.tolerance import is_tolerable_code

from pipelex.base_exceptions import PipelexError
from pipelex.errors.registry.pipelex_codes import PIPELEX_ERROR_ENTRIES
from pipelex.pipe_run.exceptions import find_failure_location
from pipelex.pipe_run.located_failure import reported_failure_code
from pipelex.pipe_run.pipe_run_params import output_multiplicity_to_apply
from pipelex.tools.misc.async_utils import sibling_failures_of

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
    from pipelex.pipe_run.pipe_run_params import PipeRunParams

# The families of the codes that no wrapper may turn into a tolerated failure: a refusal made for security, and the end of the run.
_NEVER_TOLERATED_FAMILIES = ("security.", "pipelex.security.", "run.")

# Marks a failure that no output tolerates whatever its code. On the error itself, whatever its class: a builtin exception can
# be neither held weakly nor, for some, hashed.
_TOLERANCE_FORBIDDEN_ATTRIBUTE = "_is_tolerance_forbidden"


def forbid_tolerance(*, error: BaseException) -> None:
    """Record on `error` that no output tolerates it, whatever its code and whatever wraps it.

    For a failure whose code alone would let an output declared `??` tolerate it:

    - the refusal of a run's request at its entry pipe's gate, before any pipe started, which the gate marks itself;
    - a failure a host rebuilds on the near side of a process boundary, when the far side found that no output tolerates it. The
      mark is an attribute of the exception, which no transport carries: the far side sends its decision
      (`hides_untolerable_failure`) beside the problem, and the host marks the error it rebuilds.
    """
    setattr(error, _TOLERANCE_FORBIDDEN_ATTRIBUTE, True)


def declares_tolerance(*, output: StuffSpec, pipe_run_params: PipeRunParams) -> bool:
    """Whether a run giving this output tolerates failures at all: a live run asked for a single value, of an output declared `??`."""
    if not output.presence.is_tolerant or pipe_run_params.run_mode.is_dry:
        return False
    multiplicity_resolution = output_multiplicity_to_apply(
        base_multiplicity=output.multiplicity,
        override_multiplicity=pipe_run_params.output_multiplicity,
    )
    return not multiplicity_resolution.is_multiple_outputs_enabled


def is_tolerable_failure(*, error: BaseException) -> bool:
    """Whether an output declared `??` tolerates this failure, decided from the codes it holds.

    Args:
        error: The failure, the outermost error of its chain.

    Returns:
        Whether the code the failure reports is tolerable and nothing below it is a failure no output may tolerate.
    """
    if not isinstance(error, PipelexError):
        # A foreign exception is a fault of the runtime, `runtime.unexpected`, or its host's to convert first.
        return False
    if not is_tolerable_code(reported_failure_code(failure=error), PIPELEX_ERROR_ENTRIES):
        return False
    return not hides_untolerable_failure(error=error)


def hides_untolerable_failure(*, error: BaseException) -> bool:
    """Whether `error` or any failure it stands for is one no output tolerates, whatever code wraps it.

    That is a refusal made for security, a cancellation, the end of the run, a failure marked by `forbid_tolerance`, or the failure of a
    sibling branch or item whose own code is not tolerable.
    """
    return any(_forbids_tolerance(error=node) or _has_untolerable_sibling(error=node) for node in _iter_errors_below(error=error))


def _has_untolerable_sibling(*, error: BaseException) -> bool:
    """Whether `error` was raised in place of the failure of another branch or item whose code is not tolerable.

    A pipe's failure is located by the router that ran it, so siblings of which one is located are the branches of a controller.
    One of them with no location failed around the run of its pipe, and is judged like the others. When none is located, they are
    the calls one pipe makes together, whose errors that pipe turns into its own code: only what no wrapper may hide counts there.
    """
    siblings = sibling_failures_of(error=error)
    if all(find_failure_location(error=failure) is None for failure in (error, *siblings)):
        return False
    return any(
        not isinstance(sibling, PipelexError) or not is_tolerable_code(reported_failure_code(failure=sibling), PIPELEX_ERROR_ENTRIES)
        for sibling in siblings
    )


def _forbids_tolerance(*, error: BaseException) -> bool:
    if isinstance(error, asyncio.CancelledError) or getattr(error, _TOLERANCE_FORBIDDEN_ATTRIBUTE, False):
        return True
    if not isinstance(error, PipelexError):
        return False
    return any(code.startswith(_NEVER_TOLERATED_FAMILIES) for code in _codes_held_by(error=error))


def _codes_held_by(*, error: PipelexError) -> Iterator[str]:
    """The codes an error states by itself, those of the failure a problem it recovered across a boundary was built from included."""
    if error.own_error_code is not None:
        yield str(error.own_error_code)
    if error.implied_error_code is not None:
        yield str(error.implied_error_code)
    recovered = error.recovered_problem()
    if recovered is None:
        return
    yield recovered.code
    if recovered.diagnostics is not None:
        yield from (cause.code for cause in recovered.diagnostics.causes or [] if cause.code is not None)


def _iter_errors_below(*, error: BaseException) -> Iterator[BaseException]:
    """`error` and every failure it stands for, each once: what it was raised from, what was being handled when it was raised, the members
    of a group, and the failures of the sibling branches or items it was raised in place of.

    A limit on one call is written with a cancellation the event loop turns into a `TimeoutError`
    (`asyncio.timeout`, `asyncio.wait_for`), so a cancellation right below a `TimeoutError` is that limit's own and
    not one asked of the run: it is left out.
    """
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        pending.extend(sibling_failures_of(error=node))
        below = [linked for linked in (node.__cause__, node.__context__) if linked is not None]
        if isinstance(node, TimeoutError):
            below = [linked for linked in below if not isinstance(linked, asyncio.CancelledError)]
        if isinstance(node, BaseExceptionGroup):
            below.extend(cast("BaseExceptionGroup[BaseException]", node).exceptions)
        pending.extend(below)
