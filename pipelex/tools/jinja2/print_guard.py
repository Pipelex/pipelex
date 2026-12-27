"""What a render refuses to print, asked of every value a template prints.

A value reaches the text of a render through a plain `{{ value }}`, which the render's `finalize` sees, or through the
`format` and `tag` filters that `$value` and `@value` are written with, which turn it into text before `finalize` sees
it. A guard is asked at both, so a value is refused only where the template really prints it: a condition, a field read
from the value or a branch that does not run never asks.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any


class PrintGuard(ABC):
    """Refuses, by raising, a value the text of a render must not hold. It rides in the render's context for the filters."""

    @abstractmethod
    def check(self, *, value: Any) -> None:
        """Raise when ``value`` must not be printed."""

    def make_finalize(self, *, next_finalize: Callable[[Any], Any] | None) -> Callable[[Any], Any]:
        """A Jinja2 `finalize` checking each value that `next_finalize` leaves as it is: one it replaces, by a token, is not printed itself."""

        def finalize(value: Any) -> Any:
            finalized = next_finalize(value) if next_finalize is not None else value
            if finalized is value:
                self.check(value=value)
            return finalized

        return finalize
