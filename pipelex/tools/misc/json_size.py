"""How large a JSON value is written out, measured without writing it."""

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple


class JsonSize(NamedTuple):
    """The size of a JSON value: how many values it holds, itself included, and how many characters its texts and keys hold."""

    values: int
    characters: int

    def plus(self, *, other: "JsonSize") -> "JsonSize":
        return JsonSize(values=self.values + other.values, characters=self.characters + other.characters)


NO_JSON = JsonSize(values=0, characters=0)


def json_size_of(*, value: Any) -> JsonSize:
    """The size of a value made of the types JSON writes, a part it shares counted at each place holding it, as JSON writes it."""
    values = 0
    characters = 0
    pending: list[Any] = [value]
    while pending:
        current = pending.pop()
        values += 1
        if isinstance(current, str):
            characters += len(current)
        elif isinstance(current, Mapping):
            for key, member in current.items():  # pyright: ignore[reportUnknownVariableType]
                characters += len(str(key))  # pyright: ignore[reportUnknownArgumentType]
                pending.append(member)
        elif isinstance(current, Sequence):
            pending.extend(current)  # pyright: ignore[reportUnknownArgumentType]
    return JsonSize(values=values, characters=characters)
