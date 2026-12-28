"""How many values a JSON text holds, counted without parsing it, and the question asked before a text is parsed.

A parsed JSON text takes far more memory than the text when it holds many small values, so the bytes of the text do not
bound its tree: the number of values does. The count costs as much time as the parsing, so it runs only for a limit a
caller states or for the work policy (`pipelex.system.work_policy`), and in a thread for the latter.
"""

import asyncio
import re
from collections.abc import Iterator
from typing import Final

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, has_work_policy
from pipelex.tools.uri.url_text_budget import RunUrlTextTally

# One token of a JSON text that is a value or an object's key: a string, a key when a colon follows it (the group), the
# opening of an object or a list, or a number, `true`, `false` or `null`. Its repeats are possessive and a string never
# closed runs to the end of the text, so a text is read once whatever it holds.
_JSON_VALUE_OR_KEY: Final[re.Pattern[str]] = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+(?:"(\s*+:)?+|\\?\Z)|[\[{]|[^\s\[\]{},:"]++', re.DOTALL)

# How many values are counted between two questions, so a text holding far too many is refused before it is read to its end.
_VALUES_BETWEEN_QUESTIONS: Final[int] = 100_000


def count_json_values(*, text: str, limit: int) -> int:
    """How many values a JSON text holds, read without parsing it: exact up to `limit`, and more than `limit` past it.

    An object, a list, a string, a number, a boolean and a null count as one each, and an object's keys do not count. A
    text that is not valid JSON gets a count too, and its parsing refuses it.
    """
    nb_values = 0
    nb_keys = 0
    for token in _JSON_VALUE_OR_KEY.finditer(text):
        if token.group(1) is None:
            nb_values += 1
        else:
            nb_keys += 1
        # Every key of a valid text is followed by its value, so more keys than the limit are more values than it too.
        if nb_values > limit or nb_keys > limit:
            return limit + 1
    return nb_values


def count_json_tree_parts(*, text: str) -> int:
    """How many values and keys the tree of a JSON text holds, which is what it takes in memory, read without parsing it."""
    return sum(1 for _ in _JSON_VALUE_OR_KEY.finditer(text))


async def ask_to_parse_json(*, text: str, tree_count: int, tally: RunUrlTextTally | None) -> None:
    """Ask the work policy before a stored JSON text is parsed, stating the values of every tree the run parsed, these included.

    Nothing is counted when no plugin answers. Never called from workflow code, which loads no stored value.

    Args:
        text: The text about to be parsed.
        tree_count: How many values of the run parse the text, each into a tree of its own.
        tally: The run's tally, which holds what the run parsed before, `None` outside any run's scope.

    Raises:
        WorkRefusedError: The policy refuses the parsing.
    """
    if tree_count == 0 or not has_work_policy():
        return
    parsed_before = tally.parsed_json_values if tally is not None else 0
    nb_values = tree_count * await asyncio.to_thread(_count_values_asking, text=text, tree_count=tree_count, parsed_before=parsed_before)
    if tally is None:
        return
    # Texts counted at once in several threads each started from the same total: asked again on the total they add up to.
    tally.parsed_json_values += nb_values
    _ask(parsed_values=tally.parsed_json_values)


def _count_values_asking(*, text: str, tree_count: int, parsed_before: int) -> int:
    nb_values = 0
    for nb_values in _counted_values(text=text):
        if nb_values % _VALUES_BETWEEN_QUESTIONS == 0:
            _ask(parsed_values=parsed_before + tree_count * nb_values)
    _ask(parsed_values=parsed_before + tree_count * nb_values)
    return nb_values


def _counted_values(*, text: str) -> Iterator[int]:
    nb_values = 0
    for token in _JSON_VALUE_OR_KEY.finditer(text):
        if token.group(1) is None:
            nb_values += 1
            yield nb_values


def _ask(*, parsed_values: int) -> None:
    check_work(place=WorkPlace.STORED_JSON_PARSE, amounts={WorkMeasure.VALUES: parsed_values})
