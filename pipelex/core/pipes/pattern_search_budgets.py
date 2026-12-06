"""The budgets that the pattern searches of one method load, and of one run's inputs, share.

Every value a site's `pattern` fact is searched in is stopped at `PATTERN_SEARCH_TIMEOUT_SECONDS`
(`pipelex.language.contract_facts`), and the values of one input share `PATTERN_INPUT_SEARCH_BUDGET_SECONDS`. Neither
bounds how many values are searched, so a method whose pattern backtracks, with many examples, or a run with many
constrained slots or structured items, would spend the per-value limit once per value. Two more budgets bound the total:

- **One method load**: the examples and defaults its structure fields and input slots declare, judged when the load
  parses a bundle, builds its concepts and checks its sites, `[interpreter.method_limits]
  max_method_load_pattern_search_seconds`. A search made once it is spent counts as not checked, so the load refuses
  the pattern as malformed.
- **One run's inputs**: the fields of its structured inputs while they are shaped, then the values of every slot at the
  entry pipe's input gate, each against `[interpreter.method_limits] max_run_input_pattern_search_seconds`. A value
  searched once it is spent is refused as not checked.

Each budget is charged in the context (`charging_pattern_searches_to`), so a worker thread started with a copy of the
block's context, such as a method load's, charges the same one. A budget counts the time its searches take, never the
time between them, and keeps the searches it decided, so a value judged twice in one load is searched once.
"""

from collections.abc import Generator
from contextlib import contextmanager

from pipelex.config import get_config
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to


def get_max_method_load_pattern_search_seconds() -> float:
    """The most time the pattern searches of one method load take together, `max_method_load_pattern_search_seconds`."""
    return get_config().interpreter.method_limits.max_method_load_pattern_search_seconds


def get_max_run_input_pattern_search_seconds() -> float:
    """The most time the pattern searches of one run's inputs take together, `max_run_input_pattern_search_seconds`."""
    return get_config().interpreter.method_limits.max_run_input_pattern_search_seconds


@contextmanager
def method_load_pattern_searches() -> Generator[PatternSearchBudget, None, None]:
    """Charge the pattern searches made inside the block, a method load's, to one budget for the load.

    A load opened inside another one's block is charged to both, so it never takes more than the outer load has left.
    """
    budget = PatternSearchBudget(seconds=get_max_method_load_pattern_search_seconds(), holder="one method load")
    with charging_pattern_searches_to(budget=budget):
        yield budget


def run_input_pattern_search_budget() -> PatternSearchBudget:
    """A budget for the pattern searches of one run's input values, `max_run_input_pattern_search_seconds`."""
    return PatternSearchBudget(seconds=get_max_run_input_pattern_search_seconds(), holder="one run's inputs")


@contextmanager
def run_input_pattern_searches() -> Generator[PatternSearchBudget, None, None]:
    """Charge the pattern searches made inside the block, the shaping of one run's input values, to one budget for them."""
    with charging_pattern_searches_to(budget=run_input_pattern_search_budget()) as budget:
        yield budget
