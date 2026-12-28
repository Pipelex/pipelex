"""How many values a value holds, which is what a deep copy of it costs.

`copy.deepcopy` visits each distinct object once and shares the texts, so a copy costs in proportion to the number of
values held, never to their characters. `count_held_values` counts them without copying anything, a stored value's
loaded text or JSON included, since a copy carries it.

A count costs about as much as the copy it measures, so a place counts only when the work policy will be asked
(`pipelex.system.work_policy.is_work_policy_askable`).
"""

from typing import NamedTuple, cast

from pydantic import BaseModel

_CONTAINER_TYPES = (BaseModel, dict, list, tuple, set, frozenset)


def _is_container(*, value: object) -> bool:
    return isinstance(value, _CONTAINER_TYPES)


def _parts_of(*, node: object, with_private: bool) -> list[object]:
    if isinstance(node, BaseModel):
        parts: list[object] = list(node.__dict__.values())
        if node.__pydantic_extra__:
            parts.extend(node.__pydantic_extra__.values())
        if with_private and node.__pydantic_private__:
            parts.extend(node.__pydantic_private__.values())
        return parts
    if isinstance(node, dict):
        mapping = cast("dict[object, object]", node)
        return [*mapping.keys(), *mapping.values()]
    return list(cast("list[object]", node))


def count_written_characters(*, value: object) -> int:
    """Count about how many characters a dump of `value` writes, again at each place that holds a part.

    A text, a mapping's key and the name of a field count their characters, and anything else, a number or a list alike, counts one, so a long
    list of numbers counts at least its length. Each part is walked once whatever number of places hold it, and a part
    that holds itself counts nothing more inside itself, so the walk ends on any value.
    """
    if not _is_container(value=value):
        return len(value) if isinstance(value, str) else 1
    # Every node is held by `value` for the length of the walk, so no identity is reused.
    characters_by_id: dict[int, int] = {}
    pending: list[tuple[object, bool]] = [(value, False)]
    while pending:
        node, are_parts_counted = pending.pop()
        if are_parts_counted:
            nb_characters = 1
            if isinstance(node, BaseModel):
                nb_characters += sum(len(name) for name in (*node.__dict__, *(node.__pydantic_extra__ or ())))
            for part in _parts_of(node=node, with_private=False):
                if isinstance(part, str):
                    nb_characters += len(part)
                else:
                    nb_characters += characters_by_id[id(part)] if _is_container(value=part) else 1
            characters_by_id[id(node)] = nb_characters
        elif id(node) not in characters_by_id:
            characters_by_id[id(node)] = 0
            pending.append((node, True))
            pending.extend((part, False) for part in _parts_of(node=node, with_private=False) if _is_container(value=part))
    return characters_by_id[id(value)]


class HeldAmounts(NamedTuple):
    """What a value holds in memory: its values, as `count_held_values` counts them, and the characters of its texts and keys."""

    values: int
    characters: int


def measure_held_amounts(*, value: object) -> HeldAmounts:
    """Measure what `value` holds in one walk, a stored value's loaded text or JSON included.

    A part held in several places is walked once, and a text counts its characters at each place that holds it.
    """
    if not _is_container(value=value):
        return HeldAmounts(values=1, characters=len(value) if isinstance(value, str) else 0)
    values = 1
    characters = 0
    walked_ids: set[int] = set()
    pending: list[object] = [value]
    while pending:
        node = pending.pop()
        # Every node is held by `value` for the length of the walk, so no identity is reused.
        if id(node) in walked_ids:
            continue
        walked_ids.add(id(node))
        for part in _parts_of(node=node, with_private=True):
            values += 1
            if isinstance(part, str):
                characters += len(part)
            elif _is_container(value=part):
                pending.append(part)
    return HeldAmounts(values=values, characters=characters)


def count_held_values(*, value: object) -> int:
    """Count the values `value` holds, itself included: each object, list, mapping, mapping key and scalar.

    A part held in several places is walked once, as a deep copy walks it, and counts as one value in each other place.
    The walk is iterative, so a deep value does not exhaust the interpreter's recursion.
    """
    count = 1
    walked_ids: set[int] = set()
    pending: list[object] = [value] if _is_container(value=value) else []
    while pending:
        node = pending.pop()
        # Every node is held by `value` for the length of the walk, so no identity is reused.
        if id(node) in walked_ids:
            continue
        walked_ids.add(id(node))
        parts = _parts_of(node=node, with_private=True)
        count += len(parts)
        pending.extend(part for part in parts if _is_container(value=part))
    return count
