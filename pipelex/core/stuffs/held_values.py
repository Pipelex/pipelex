"""How many values a value holds, which is what a deep copy of it costs.

`copy.deepcopy` visits each distinct object once and shares the texts, so a copy costs in proportion to the number of
values held, never to their characters. `count_held_values` counts them without copying anything, a stored value's
loaded text or JSON included, since a copy carries it.

A count costs about as much as the copy it measures, so a place counts only when the work policy will be asked
(`pipelex.system.work_policy.is_work_policy_askable`).
"""

from typing import cast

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


def count_text_characters(*, value: object) -> int:
    """Count the characters of the texts a dump of `value` writes: its texts and the keys of its mappings, again at each place that holds one."""
    nb_characters = 0
    pending: list[object] = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, str):
            nb_characters += len(node)
        elif _is_container(value=node):
            pending.extend(_parts_of(node=node, with_private=False))
    return nb_characters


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
