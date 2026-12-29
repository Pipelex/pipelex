"""The time one in-process validation's dry runs may take.

A validation dry-runs the pipes of the method on mock inputs, drawing its graph from the main pipe's own dry run. A dry run calls no
model, so an ordinary method validates in seconds, but a method whose every level runs the level below several times
makes its dry runs start many pipe runs, on the event loop of the process that validates it. The in-process validation
(`validate_bundles_in_process`) opens a budget of `[interpreter.method_limits] max_validation_dry_run_seconds` when it
starts, and each stretch of its dry runs, the sweep of its pipes and the dry run of its graph, spends from it: only the
dry runs count, never the method's loads or the work between the stretches. Once the budget is spent the dry run under
way is cancelled at its next pipe run, every pipe run handing the event loop back before it starts, and the validation
is refused with `ValidationDeadlineError`. A dry run outside such a validation, and every run, has no deadline.

The searches of authored `pattern` facts in the mocks have a budget of their own, shorter, since a mock is built in a
worker thread that the deadline cannot stop: once it is spent no other search is made, so the dry runs under way end soon,
and the validation is refused the same way.
"""

import asyncio
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

from pydantic import ConfigDict
from pydantic.dataclasses import dataclass

from pipelex.config import get_config
from pipelex.core.pipes.pattern_search_budgets import validation_dry_run_pattern_search_budget
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.pipeline.exceptions import ValidationDeadlineError


@dataclass(config=ConfigDict(arbitrary_types_allowed=True))
class _ValidationDryRunBudget:
    """The seconds the dry runs of the validation in scope may still take, the limit they started from, and the budget their
    pattern searches share.
    """

    remaining_seconds: float
    limit_seconds: float
    pattern_searches: PatternSearchBudget


_validation_dry_run_budget: ContextVar[_ValidationDryRunBudget | None] = ContextVar("validation_dry_run_budget", default=None)


@contextmanager
def scoped_validation_deadline() -> Generator[None]:
    """Open the budget of one validation's dry runs, `max_validation_dry_run_seconds`, unless one is open.

    A budget already in scope is kept, so a validation nested in another spends the outer one.
    """
    if _validation_dry_run_budget.get() is not None:
        yield
        return
    limit_seconds = get_config().interpreter.method_limits.max_validation_dry_run_seconds
    token = _validation_dry_run_budget.set(
        _ValidationDryRunBudget(
            remaining_seconds=limit_seconds, limit_seconds=limit_seconds, pattern_searches=validation_dry_run_pattern_search_budget()
        )
    )
    try:
        yield
    finally:
        _validation_dry_run_budget.reset(token)


@asynccontextmanager
async def within_validation_deadline() -> AsyncGenerator[None]:
    """Run the dry runs inside on the budget in scope, spending the time they take, and refuse the validation once it is spent.

    With no budget in scope, such as a dry run outside an in-process validation, nothing is bounded.

    Raises:
        ValidationDeadlineError: The budget ran out before the dry runs inside ended, or their pattern searches spent theirs.
    """
    budget = _validation_dry_run_budget.get()
    if budget is None:
        yield
        return
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    timeout = asyncio.timeout_at(started_at + budget.remaining_seconds)
    try:
        async with timeout:
            with charging_pattern_searches_to(budget=budget.pattern_searches):
                yield
    except TimeoutError as timeout_error:
        # Only this budget's expiry refuses the validation: a timeout of the dry runs' own propagates as it is.
        if not timeout.expired():
            raise
        msg = f"The validation's dry runs ran past {budget.limit_seconds} seconds and were stopped."
        raise ValidationDeadlineError(msg, limit_seconds=budget.limit_seconds) from timeout_error
    finally:
        budget.remaining_seconds -= loop.time() - started_at
    # Whatever the dry runs made of the values left unchecked, a mock that breaks its pattern included, is no verdict.
    if budget.pattern_searches.is_spent:
        limit_seconds = budget.pattern_searches.seconds
        msg = f"The pattern searches of the validation's dry runs took {limit_seconds:g} seconds, the most they may take together."
        raise ValidationDeadlineError(msg, limit_seconds=limit_seconds)
