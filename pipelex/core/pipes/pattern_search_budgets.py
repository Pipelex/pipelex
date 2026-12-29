"""The budgets that the pattern searches of one method load, one validation's dry runs, one run's inputs and one run's
memory share.

Every value a site's `pattern` fact is searched in is stopped at `PATTERN_SEARCH_TIMEOUT_SECONDS`
(`pipelex.language.contract_facts`), and the values of one input share `PATTERN_INPUT_SEARCH_BUDGET_SECONDS`. Neither
bounds how many values are searched, so a method whose pattern backtracks, with many examples, or a run with many
constrained slots or structured items, would spend the per-value limit once per value. More budgets bound the total:

- **One method load**: the examples and defaults its structure fields and input slots declare, judged when the load
  parses a bundle, builds its concepts and checks its sites, `[interpreter.method_limits]
  max_method_load_pattern_search_seconds`. A search made once it is spent counts as not checked, so the load refuses
  the pattern as malformed.
- **One validation's dry runs**: the mocks they build and the values they make of them, against a budget of the same time
  as the load's, apart from it. A validation that spends it is refused (`pipelex.pipeline.validation_deadline`).
- **One run's inputs**: the fields of its structured inputs while they are shaped, then the values of every slot at the
  entry pipe's input gate, each against `[interpreter.method_limits] max_run_input_pattern_search_seconds`. A value
  searched once it is spent is refused as not checked.
- **One run's memory**: its values typed again from their transport form, `PATTERN_INPUT_SEARCH_BUDGET_SECONDS` together,
  unless the typing is part of work that has a budget already, which it then spends.

Each budget is charged in the context (`charging_pattern_searches_to`), so a worker thread started with a copy of the
block's context, such as a method load's, charges the same one. A budget counts the time its searches take, never the
time between them, and keeps the searches it decided, so a value judged twice in one load is searched once.
"""

from collections.abc import Generator
from contextlib import contextmanager

from pipelex.config import get_config
from pipelex.language.contract_facts import (
    PatternSearchBudget,
    adding_up_pattern_compiles,
    charging_pattern_searches_to,
    is_charging_pattern_searches,
)


def get_max_method_load_pattern_search_seconds() -> float:
    """The most time the pattern searches of one method load take together, `max_method_load_pattern_search_seconds`."""
    return get_config().interpreter.method_limits.max_method_load_pattern_search_seconds


def get_max_run_input_pattern_search_seconds() -> float:
    """The most time the pattern searches of one run's inputs take together, `max_run_input_pattern_search_seconds`."""
    return get_config().interpreter.method_limits.max_run_input_pattern_search_seconds


@contextmanager
def method_load_pattern_searches() -> Generator[PatternSearchBudget, None, None]:
    """Charge the pattern searches made inside the block, a method load's, to one budget for the load, and state the patterns
    it compiles to the work policy as one total.

    A load opened inside another one's block is charged to both, so it never takes more than the outer load has left, and its
    patterns add to the outer load's total.
    """
    budget = PatternSearchBudget(seconds=get_max_method_load_pattern_search_seconds(), holder="one method load")
    with charging_pattern_searches_to(budget=budget), adding_up_pattern_compiles():
        yield budget


def validation_dry_run_pattern_search_budget() -> PatternSearchBudget:
    """A budget for the pattern searches of one validation's dry runs, `max_method_load_pattern_search_seconds`."""
    return PatternSearchBudget(seconds=get_max_method_load_pattern_search_seconds(), holder="one validation's dry runs")


def run_input_pattern_search_budget() -> PatternSearchBudget:
    """A budget for the pattern searches of one run's input values, `max_run_input_pattern_search_seconds`."""
    return PatternSearchBudget(seconds=get_max_run_input_pattern_search_seconds(), holder="one run's inputs")


@contextmanager
def run_input_pattern_searches() -> Generator[PatternSearchBudget, None, None]:
    """Charge the pattern searches made inside the block, the shaping of one run's input values, to one budget for them."""
    with charging_pattern_searches_to(budget=run_input_pattern_search_budget()) as budget:
        yield budget


@contextmanager
def run_memory_pattern_searches() -> Generator[None, None, None]:
    """Charge the pattern searches made inside the block, the typing of one run's memory, to one budget for the memory.

    Inside a block that charges its searches already, such as the reading of a function's output, the typing is part of
    that block's work: it spends that block's budget and opens none.
    """
    if is_charging_pattern_searches():
        yield
        return
    with charging_pattern_searches_to(budget=PatternSearchBudget.for_memory()):
        yield
