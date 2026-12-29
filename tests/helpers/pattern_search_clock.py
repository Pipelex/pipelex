"""A clock only pattern searches move, for the tests of the budgets those searches share.

A search of an authored `pattern` is stopped by the machine's clock and by the engine's own time limit, which counts the
processor time of the whole process, so a test that runs real searches against a budget depends on how fast and how
loaded the machine is. On a `SearchClock` every search takes the same time, and how many searches a budget pays for is
exact.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pipelex.language import contract_facts

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

SEARCH_SECONDS = 0.0625
"""How long each search takes on a `SearchClock`: under the per-value limit, and a power of two, so that the sums a budget
keeps of it are exact."""


class SearchClock:
    """A clock only pattern searches move, each by `SEARCH_SECONDS`, which keeps the texts searched, in order.

    A text is kept only when it is really searched: one refused because a budget is spent, or answered from a search the
    budget decided, is not. A test moves the clock itself, through `now`, to stand for work done between two searches.
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.searched_texts: list[str] = []

    @classmethod
    def install(cls, *, mocker: MockerFixture) -> SearchClock:
        """Run every pattern search from here on, in this test, on a new clock.

        Validating a method searches the mock values its dry run draws, so a test that validates one first installs the
        clock afterwards, with the small budget it sets.
        """
        clock = cls()
        mocker.patch.object(contract_facts, "monotonic", side_effect=lambda: clock.now)
        mocker.patch.object(contract_facts, "thread_time", side_effect=lambda: clock.now)
        mocker.patch.object(contract_facts, "_compiled_pattern", side_effect=clock.compiled_pattern)
        return clock

    def compiled_pattern(self, *, pattern: str) -> _ClockedPattern:
        """The pattern compiled so that its searches run on this clock."""
        return _ClockedPattern(clock=self, compiled=re.compile(pattern))


class _ClockedPattern:
    """A compiled pattern whose searches take `SEARCH_SECONDS` of a `SearchClock`, stopped at their time limit as the
    engine's are.
    """

    def __init__(self, *, clock: SearchClock, compiled: re.Pattern[str]) -> None:
        self.clock = clock
        self.compiled = compiled

    def search(self, text: str, *, timeout: float) -> re.Match[str] | None:
        self.clock.searched_texts.append(text)
        self.clock.now += min(timeout, SEARCH_SECONDS)
        if timeout < SEARCH_SECONDS:
            raise TimeoutError
        return self.compiled.search(text)


def codes_ending_in_x(*, count: int) -> list[str]:
    """Distinct codes a pattern asking for a final `x` matches: a value repeated is searched once, its outcome kept by the
    budget.
    """
    return [f"ab{index_code}x" for index_code in range(count)]
