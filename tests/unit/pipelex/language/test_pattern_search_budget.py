import time

from pytest_mock import MockerFixture

from pipelex.language import contract_facts
from pipelex.language.contract_facts import (
    ContractFactKey,
    ContractFactReason,
    FactSiteType,
    PatternSearchBudget,
    charging_pattern_searches_to,
    constraint_break_message,
    search_pattern,
    value_findings,
)

# A pattern whose first branch backtracks over the leading letters before the second branch matches: each value is decided,
# but only after a search of some milliseconds, under the per-value limit.
_SLOW_PATTERN = "^(?:(a|aa)+$|.*x)"


def _slow_codes(*, count: int) -> list[str]:
    """Distinct codes the slow pattern matches, each after a search of a few milliseconds."""
    return ["a" * 24 + "b" + "c" * index_code + "x" for index_code in range(count)]


class TestPatternSearchBudget:
    def test_an_example_is_searched_once_when_its_site_is_judged(self, mocker: MockerFixture) -> None:
        """Judging a site searches each example and the default once for its pattern."""
        search_spy = mocker.spy(contract_facts, "search_pattern")
        findings = value_findings(facts={"pattern": "^[a-z]+$", "examples": ["abc", "def"]}, site_type=FactSiteType.TEXT, default_value="ghi")
        assert findings == []
        assert [call.kwargs["text"] for call in search_spy.call_args_list] == ["abc", "def", "ghi"]

    def test_a_budget_answers_a_search_it_decided_without_searching_again(self, mocker: MockerFixture) -> None:
        """A text searched again for the same pattern under the same budget is answered from the kept outcome."""
        budget = PatternSearchBudget(seconds=1.0, holder="one method load")
        assert search_pattern(text="abc", pattern="^[a-z]+$", budget=budget) is True
        compile_spy = mocker.spy(contract_facts, "_compiled_pattern")
        assert search_pattern(text="abc", pattern="^[a-z]+$", budget=budget) is True
        compile_spy.assert_not_called()

    def test_a_budget_counts_the_time_spent_searching_not_the_time_between_searches(self) -> None:
        """Work between two searches spends none of the budget."""
        budget = PatternSearchBudget(seconds=0.05, holder="one method load")
        time.sleep(0.1)
        assert search_pattern(text="abc", pattern="^[a-z]+$", budget=budget) is True
        assert not budget.is_spent

    def test_a_search_inside_a_block_is_charged_to_the_block_budget(self) -> None:
        """Values searched inside a block share its budget: once it is spent, the next one is refused as not checked."""
        facts = {"pattern": _SLOW_PATTERN}
        with charging_pattern_searches_to(budget=PatternSearchBudget(seconds=0.05, holder="one run's inputs")):
            messages = [constraint_break_message(value=code, facts=facts) for code in _slow_codes(count=40)]
        refused = [message for message in messages if message is not None]
        assert refused
        assert "the 0.05 s of pattern searching one run's inputs share were spent" in refused[0]

    def test_an_inner_budget_never_takes_more_than_the_outer_block_has_left(self) -> None:
        """A fresh budget for one input still stops searching once the block around it is spent."""
        outer = PatternSearchBudget(seconds=0.0, holder="one run's inputs")
        with charging_pattern_searches_to(budget=outer):
            message = constraint_break_message(value="abc", facts={"pattern": "^[a-z]+$"}, pattern_budget=PatternSearchBudget.for_input())
        assert message is not None
        assert "one run's inputs" in message

    def test_many_slow_examples_refuse_the_pattern_once_the_load_budget_is_spent(self) -> None:
        """A site's examples share the load's budget: past it, the pattern is refused as malformed, quickly."""
        facts = {"pattern": _SLOW_PATTERN, "examples": _slow_codes(count=200)}
        started = time.perf_counter()
        with charging_pattern_searches_to(budget=PatternSearchBudget(seconds=0.1, holder="one method load")):
            findings = value_findings(facts=facts, site_type=FactSiteType.TEXT)
        elapsed = time.perf_counter() - started
        assert [(finding.fact, finding.reason) for finding in findings] == [(ContractFactKey.PATTERN, ContractFactReason.MALFORMED)]
        assert "one method load" in findings[0].message
        assert elapsed < 0.1 + 3 * contract_facts.PATTERN_SEARCH_TIMEOUT_SECONDS

    def test_a_search_the_engine_stops_before_its_time_limit_is_made_again(self, mocker: MockerFixture) -> None:
        """Work elsewhere in the process can stop the engine's search early; it is made again for the time left."""
        engine = _EngineStoppingEarly(stops=1)
        mocker.patch.object(contract_facts, "_compiled_pattern", return_value=engine)
        assert search_pattern(text="abc", pattern="^[a-z]+$") is True
        assert len(engine.timeouts) == 2
        assert engine.timeouts[1] <= engine.timeouts[0] == contract_facts.PATTERN_SEARCH_TIMEOUT_SECONDS

    def test_a_budget_that_caps_a_search_is_spent_when_the_search_is_stopped(self, mocker: MockerFixture) -> None:
        """A search capped at what a budget has left, stopped however early by the engine, spends that budget and names it."""
        mocker.patch.object(contract_facts, "_compiled_pattern", return_value=_EngineStoppingEarly(stops=None))
        budget = PatternSearchBudget(seconds=0.03, holder="one run's inputs")
        with charging_pattern_searches_to(budget=budget):
            message = constraint_break_message(value="abc", facts={"pattern": "^[a-z]+$"})
        assert budget.is_spent
        assert message is not None
        assert "the 0.03 s of pattern searching one run's inputs share were spent" in message


class _EngineStoppingEarly:
    """A compiled pattern whose searches the engine stops at once, as a busy process can, `stops` times or every time."""

    def __init__(self, *, stops: int | None) -> None:
        self.stops = stops
        self.timeouts: list[float] = []

    def search(self, text: str, *, timeout: float) -> str | None:
        self.timeouts.append(timeout)
        if self.stops is None or len(self.timeouts) <= self.stops:
            raise TimeoutError
        return text
