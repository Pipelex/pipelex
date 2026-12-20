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
from tests.helpers.pattern_search_clock import SEARCH_SECONDS, SearchClock, codes_ending_in_x

_CODE_PATTERN = "^(?:(a|aa)+$|.*x)"


class TestPatternSearchBudget:
    def test_an_example_is_searched_once_when_its_site_is_judged(self, mocker: MockerFixture) -> None:
        """Judging a site searches each example and the default once for its pattern."""
        clock = SearchClock.install(mocker=mocker)
        findings = value_findings(facts={"pattern": "^[a-z]+$", "examples": ["abc", "def"]}, site_type=FactSiteType.TEXT, default_value="ghi")
        assert findings == []
        assert clock.searched_texts == ["abc", "def", "ghi"]

    def test_a_budget_answers_a_search_it_decided_without_searching_again(self, mocker: MockerFixture) -> None:
        """A text searched again for the same pattern under the same budget is answered from the kept outcome."""
        clock = SearchClock.install(mocker=mocker)
        budget = PatternSearchBudget(seconds=1.0, holder="one method load")
        assert search_pattern(text="abc", pattern="^[a-z]+$", budget=budget) is True
        assert search_pattern(text="abc", pattern="^[a-z]+$", budget=budget) is True
        assert clock.searched_texts == ["abc"]

    def test_a_budget_counts_the_time_spent_searching_not_the_time_between_searches(self, mocker: MockerFixture) -> None:
        """Work between two searches, however long, spends none of the budget."""
        clock = SearchClock.install(mocker=mocker)
        budget = PatternSearchBudget(seconds=4 * SEARCH_SECONDS, holder="one method load")
        for text in ("abc", "def"):
            clock.now += 10
            assert search_pattern(text=text, pattern="^[a-z]+$", budget=budget) is True
        assert budget.remaining == 2 * SEARCH_SECONDS

    def test_a_search_inside_a_block_is_charged_to_the_block_budget(self, mocker: MockerFixture) -> None:
        """Values searched inside a block share its budget: once it is spent, each one after is refused as not checked."""
        clock = SearchClock.install(mocker=mocker)
        facts = {"pattern": _CODE_PATTERN}
        codes = codes_ending_in_x(count=40)
        with charging_pattern_searches_to(budget=PatternSearchBudget(seconds=4 * SEARCH_SECONDS, holder="one run's inputs")):
            messages = [constraint_break_message(value=code, facts=facts) for code in codes]
        assert clock.searched_texts == codes[:4]
        assert messages[:4] == [None] * 4
        assert all(message is not None and "the 0.25 s of pattern searching one run's inputs share were spent" in message for message in messages[4:])

    def test_an_inner_budget_never_takes_more_than_the_outer_block_has_left(self) -> None:
        """A fresh budget for one input still stops searching once the block around it is spent."""
        outer = PatternSearchBudget(seconds=0.0, holder="one run's inputs")
        with charging_pattern_searches_to(budget=outer):
            message = constraint_break_message(value="abc", facts={"pattern": "^[a-z]+$"}, pattern_budget=PatternSearchBudget.for_input())
        assert message is not None
        assert "one run's inputs" in message

    def test_many_slow_examples_refuse_the_pattern_once_the_load_budget_is_spent(self, mocker: MockerFixture) -> None:
        """A site's examples share the load's budget: past it, the pattern is refused as malformed, with no example after
        searched.
        """
        clock = SearchClock.install(mocker=mocker)
        codes = codes_ending_in_x(count=200)
        facts = {"pattern": _CODE_PATTERN, "examples": codes}
        with charging_pattern_searches_to(budget=PatternSearchBudget(seconds=4 * SEARCH_SECONDS, holder="one method load")):
            findings = value_findings(facts=facts, site_type=FactSiteType.TEXT)
        assert [(finding.fact, finding.reason) for finding in findings] == [(ContractFactKey.PATTERN, ContractFactReason.MALFORMED)]
        assert "one method load" in findings[0].message
        assert clock.searched_texts == codes[:4]

    def test_a_search_the_engine_stops_before_its_time_limit_is_made_again(self, mocker: MockerFixture) -> None:
        """Work elsewhere in the process can stop the engine's search early; it is made again for the time left."""
        engine = _EngineStoppingEarly(clock=SearchClock.install(mocker=mocker), stops=1)
        mocker.patch.object(contract_facts, "_compiled_pattern", return_value=engine)
        assert search_pattern(text="abc", pattern="^[a-z]+$") is True
        limit = contract_facts.PATTERN_SEARCH_TIMEOUT_SECONDS
        assert engine.timeouts == [limit, limit - _EARLY_STOP_SECONDS]

    def test_a_budget_that_caps_a_search_is_spent_when_the_search_is_stopped(self, mocker: MockerFixture) -> None:
        """A search capped at what a budget has left, stopped however early by the engine, spends that budget and names it."""
        engine = _EngineStoppingEarly(clock=SearchClock.install(mocker=mocker), stops=None)
        mocker.patch.object(contract_facts, "_compiled_pattern", return_value=engine)
        budget = PatternSearchBudget(seconds=2 * _EARLY_STOP_SECONDS, holder="one run's inputs")
        with charging_pattern_searches_to(budget=budget):
            message = constraint_break_message(value="abc", facts={"pattern": "^[a-z]+$"})
        assert engine.timeouts == [2 * _EARLY_STOP_SECONDS, _EARLY_STOP_SECONDS]
        assert budget.is_spent
        assert message is not None
        assert "the 0.03125 s of pattern searching one run's inputs share were spent" in message


_EARLY_STOP_SECONDS = 0.015625
"""How long a search runs before `_EngineStoppingEarly` stops it: a power of two, so that sums of it are exact."""


class _EngineStoppingEarly:
    """A compiled pattern whose searches the engine stops after `_EARLY_STOP_SECONDS` of a `SearchClock`, as a busy process
    can, `stops` times or every time.
    """

    def __init__(self, *, clock: SearchClock, stops: int | None) -> None:
        self.clock = clock
        self.stops = stops
        self.timeouts: list[float] = []

    def search(self, text: str, *, timeout: float) -> str | None:
        self.timeouts.append(timeout)
        if self.stops is None or len(self.timeouts) <= self.stops:
            self.clock.now += _EARLY_STOP_SECONDS
            raise TimeoutError
        return text
