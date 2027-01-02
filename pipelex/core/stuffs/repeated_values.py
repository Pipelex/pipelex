"""How much writing a value out repeats of the parts it shares, and the limits a run's values are held to.

A run holds its values as Python objects, and one object may sit in several places: a `PipeCompose` field written
`{ from = "x" }` holds the very value `x` names, so two fields reading one input share it, and pydantic keeps the shared
instance when it validates the composed output. A dump (`model_dump`, then JSON) writes a shared part again wherever it
is reached. A chain of steps each copying the previous value into two fields therefore holds a few objects per step
while its dump doubles at every step.

`measure_repeats` counts, in time linear in the distinct objects, what a dump of a value would write beyond the distinct
parts it holds: each object, list, mapping and scalar written counts as one value, and each text its characters, as do
the names of an object's fields and the digits of an integer. The expanded size of every object is memoised by its
identity, so a part shared a million times is measured once, and a text held in several places counts its characters as
distinct once. An empty list, mapping or tuple weighs as a scalar.
`ensure_repeats_within_limits` refuses a value past `[interpreter.method_limits]` `max_repeated_values` or
`max_repeated_characters` with `RepeatedValuesOverLimitError`. A value that shares nothing repeats nothing, so it is
never refused, however large: this bounds what sharing adds to a dump, not the size of a run's output.

`RepeatsMeter` measures several values together as they come, each one added once it is known, which is how a run's
graph is held to the same limits as it records the values its nodes read and write (`pipelex.graph.stuff_io_spec`). A
copy the runtime makes of a value, such as the one each `PipeBatch` branch reads or the one a `PipeCompose` field builds
as another class, is measured as that value again once the meter is told of it (`RepeatsMeter.note_copy`).

The limits are read without raising (`repeated_values_limits`), through a slot the boot points at the loaded config: a
process that dumps a working memory before, or without, booting is held to the defaults `pipelex/pipelex.toml` ships.
"""

import weakref
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Sequence, Sized
from typing import NamedTuple, cast

from pydantic import BaseModel

from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.gap_content import GapContent


class RepeatedValuesLimits(NamedTuple):
    """The most a dump may repeat of a value's shared parts: values, and characters of text."""

    max_values: int
    max_characters: int


REPEATED_VALUES_FALLBACK = RepeatedValuesLimits(max_values=1_000_000, max_characters=100_000_000)
"""The limits when no config is loaded: the defaults `pipelex/pipelex.toml` ships, which a test pins."""


class Repeats(NamedTuple):
    """What a dump of a value would write beyond the distinct parts the value holds."""

    values: int
    characters: int


class WrittenSize(NamedTuple):
    """What a dump of a value writes in all, its shared parts written at each place holding them."""

    values: int
    characters: int


def _shipped_limits() -> RepeatedValuesLimits:
    return REPEATED_VALUES_FALLBACK


class RepeatedValuesLimitsSlot:
    """Process-global slot holding how the limits are read, which the boot points at the loaded config.

    The check runs inside `WorkingMemory` and `PipeAbstract`, which neither hub can be imported from, so the config
    reaches it the way the library-scoped class registry does (`pipelex.system.registries.class_registry_access`): a
    defaulted callable that a higher layer replaces at boot (`Pipelex.__init__`), never an unset attribute, so a process
    that dumps a working memory without booting is held to the shipped defaults instead of raising.
    """

    def __init__(self) -> None:
        self._resolver: Callable[[], RepeatedValuesLimits] = _shipped_limits

    def install(self, *, resolver: Callable[[], RepeatedValuesLimits]) -> None:
        self._resolver = resolver

    def reset(self) -> None:
        self._resolver = _shipped_limits

    def resolve(self) -> RepeatedValuesLimits:
        return self._resolver()


repeated_values_limits_slot = RepeatedValuesLimitsSlot()


def repeated_values_limits() -> RepeatedValuesLimits:
    """The limits a dump is held to in this process (non-raising): the loaded config's, or the shipped defaults."""
    return repeated_values_limits_slot.resolve()


def _is_composite(*, value: object) -> bool:
    """Whether a dump writes parts inside `value`. An empty container writes none, so it weighs as a scalar.

    The interpreter keeps one empty tuple and one empty frozenset, so many values each holding `()` hold the same object:
    counted as a shared part, it would make a large value that shares nothing meaningful look repeated.
    """
    if isinstance(value, BaseModel):
        return True
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        container = cast("Sized", value)
        return len(container) > 0
    return False


def _parts_of(*, value: object) -> list[object]:
    """The parts a dump writes inside a composite value: a model's fields and extra fields, a mapping's keys and values, a sequence's items."""
    if isinstance(value, BaseModel):
        parts: list[object] = list(value.__dict__.values())
        extra = value.__pydantic_extra__
        if extra:
            parts.extend(extra.values())
        return parts
    if isinstance(value, dict):
        mapping = cast("dict[object, object]", value)
        return [*mapping.keys(), *mapping.values()]
    if isinstance(value, (list, tuple, set, frozenset)):
        items = cast("Iterable[object]", value)
        return list(items)
    return []


def _named_parts_of(*, value: object) -> dict[object, object] | None:
    """The parts of a model or a mapping by the name a dump writes each under, or None for any other value."""
    if isinstance(value, BaseModel):
        named_parts = {**value.__dict__, **value.__pydantic_extra__} if value.__pydantic_extra__ else value.__dict__
        return cast("dict[object, object]", named_parts)
    if isinstance(value, dict):
        return cast("dict[object, object]", value)
    return None


def _matching_items(*, origin_items: Sequence[object], copied_items: Sequence[object]) -> list[tuple[object, object]]:
    """Each item of a copied list with the one it was copied from, the gaps of the origin left out when the copy has none of them."""
    items_matched = origin_items
    if len(origin_items) != len(copied_items):
        items_matched = [item for item in origin_items if not isinstance(item, GapContent)]
    return list(zip(items_matched, copied_items, strict=True)) if len(items_matched) == len(copied_items) else []


def _matching_parts(*, origin: object, copied: object) -> list[tuple[object, object]] | None:
    """Each part of `copied` with the part of `origin` it was copied from, or None when the one is no copy of the other.

    A copy of another class, or a mapping standing for a model, holds its parts under the names its origin does. A list
    may also be copied without the gaps of its missing items.
    """
    if type(origin) in {list, tuple} and type(copied) in {list, tuple}:
        return _matching_items(origin_items=cast("Sequence[object]", origin), copied_items=cast("Sequence[object]", copied))
    if type(origin) is type(copied):
        if isinstance(copied, (set, frozenset)):
            # Two equal sets may list their items in different orders.
            return []
        origin_parts = _parts_of(value=origin)
        copied_parts = _parts_of(value=copied)
        if len(origin_parts) == len(copied_parts):
            return list(zip(origin_parts, copied_parts, strict=True))
        return []
    origin_named = _named_parts_of(value=origin)
    copied_named = _named_parts_of(value=copied)
    if origin_named is not None and copied_named is not None:
        return [(origin_named[name], part) for name, part in copied_named.items() if name in origin_named]
    return None


def _scalar_weight(*, value: object) -> tuple[int, int]:
    """What a dump writes for a scalar: one value, and its characters when it is a text or an integer, whose digits have no limit of their own."""
    if isinstance(value, (str, bytes, bytearray)):
        return 1, len(value)
    if isinstance(value, int):
        return 1, _max_digits_of(number=value)
    return 1, 0


def _max_digits_of(*, number: int) -> int:
    """The digits an integer is written with, or slightly more, read off its size in bits without writing it."""
    # A decimal digit holds a little over 3.32 bits: 0.30103 is log10(2), rounded up.
    return number.bit_length() * 30_103 // 100_000 + 1


def _field_name_characters(*, value: object) -> int:
    """The characters of the names a dump writes a model's fields under, a mapping's keys being counted among its parts."""
    if not isinstance(value, BaseModel):
        return 0
    extra = value.__pydantic_extra__
    return sum(map(len, value.__dict__)) + (sum(map(len, extra)) if extra else 0)


def _is_text(*, value: object) -> bool:
    return isinstance(value, (str, bytes, bytearray))


def _scalar_key(*, value: object) -> object:
    """What tells two scalars apart, whether or not a copy kept the very object: their type, and their value when it can be hashed."""
    return (type(value), value) if isinstance(value, Hashable) else type(value)


def _size_not_held_by(*, origin: object, copied: object) -> WrittenSize:
    """What a changed copy holds itself that its origin does not: its other scalars and field names, a text counting no characters here."""
    origin_scalars = Counter(_scalar_key(value=part) for part in _parts_of(value=origin) if not _is_composite(value=part))
    other_values = 0
    other_characters = max(0, _field_name_characters(value=copied) - _field_name_characters(value=origin))
    for part in _parts_of(value=copied):
        if _is_composite(value=part):
            continue
        key = _scalar_key(value=part)
        if origin_scalars[key] > 0:
            origin_scalars[key] -= 1
            continue
        part_values, part_characters = _scalar_weight(value=part)
        other_values += part_values
        if not _is_text(value=part):
            other_characters += part_characters
    return WrittenSize(values=other_values, characters=other_characters)


def _size_not_held_by_source(*, source: object, rebuilt: object) -> WrittenSize:
    """What a value built as another class holds itself beyond its source: the scalars past as many as its source has parts.

    A scalar may have changed type on the way, a whole number read as a decimal one or a wrapped number as a bare one,
    so scalars are told apart by how many there are, never by what they are. A text counts no characters here.
    """
    scalars = [part for part in _parts_of(value=rebuilt) if not _is_composite(value=part)]
    source_parts = _parts_of(value=source)
    source_characters = _field_name_characters(value=source) + _digits_written(parts=source_parts)
    for source_part, rebuilt_part in _matching_parts(origin=source, copied=rebuilt) or []:
        if _is_composite(value=source_part) and not _is_composite(value=rebuilt_part):
            # A number taken out of the content that wraps it: the source holds its digits one level down.
            source_characters += _digits_written(parts=_parts_of(value=source_part))
    rebuilt_characters = _field_name_characters(value=rebuilt) + _digits_written(parts=scalars)
    return WrittenSize(values=max(0, len(scalars) - len(source_parts)), characters=max(0, rebuilt_characters - source_characters))


def _digits_written(*, parts: Iterable[object]) -> int:
    """The characters a dump writes for those of the parts that are integers."""
    return sum(_scalar_weight(value=part)[1] for part in parts if isinstance(part, int))


def measure_own_size(*, value: object) -> WrittenSize:
    """What writing out a value writes itself: its own scalars and names, each object, list or mapping it holds counting as one value."""
    own_values = 1
    own_characters = _field_name_characters(value=value)
    for part in _parts_of(value=value):
        part_values, part_characters = (1, 0) if _is_composite(value=part) else _scalar_weight(value=part)
        own_values += part_values
        own_characters += part_characters
    return WrittenSize(values=own_values, characters=own_characters)


class _NotedCopy(NamedTuple):
    """An object of a copy the runtime made, held so that its identity stays its own, and the object it was copied from."""

    copied: object
    origin: object
    rebuilt: object | None
    """The object built from a dump of the origin that this one is, or was copied from as it is, or None when there is none."""


class RepeatsMeter:
    """What writing out several values one after another repeats of the parts they share, measured as each is added.

    Writing out values one after another writes a part they share once for each value that reaches it, as writing out a
    list of them would. The meter keeps the expanded size of every composite it has measured, memoised by its identity,
    so adding a value visits only the parts no earlier value held: a part shared by every value is measured once, and
    adding values one by one costs, in all, what measuring them together once would. The meter holds every part it
    measured, so that no identity it remembers is reused by another object while it is in use.

    A copy has identities of its own, so it would count as a new value although writing it out repeats the value it
    was copied from. The runtime says which copies it makes (`note_copy`), and what a copy holds of its origin then
    counts as distinct once, whichever of the two is added first. A copy changed in place since is measured as it is:
    what it holds that its origin does not counts as distinct.
    """

    def __init__(self) -> None:
        self._expanded_sizes: dict[int, tuple[int, int]] = {}
        self._texts_seen: set[int] = set()
        self._parts_held: list[object] = []
        self._expanded_values = 0
        self._expanded_characters = 0
        self._distinct_values = 0
        self._distinct_characters = 0
        # By the identity of each object of a noted copy, for as long as the owner of the copy lives.
        self._noted_copies: dict[int, _NotedCopy] = {}
        self._copy_owners: dict[int, weakref.ref[object]] = {}
        # The origins counted as distinct through a copy of theirs, whether or not they were measured themselves.
        self._origins_counted: set[int] = set()

    @property
    def written(self) -> WrittenSize:
        """What writing out every value added so far writes in all, a shared part once for each place holding it."""
        return WrittenSize(values=self._expanded_values, characters=self._expanded_characters)

    @property
    def repeats(self) -> Repeats:
        """What writing out every value added so far would repeat beyond the distinct parts they hold."""
        return Repeats(
            values=self._expanded_values - self._distinct_values,
            characters=self._expanded_characters - self._distinct_characters,
        )

    def note_copy(self, *, origin: object, copied: object, owner: object, is_rebuilt: bool = False) -> None:
        """Say that `copied` is a copy of `origin`, so that writing both out counts as writing one value twice.

        Nothing is measured here. The two are walked side by side, each object of the copy once. A copy of a copy is
        noted as a copy of the first origin. A copy may be of another class than its origin, each of its parts being then
        the copy of the part its origin holds under the same name. The note holds the copy, and is dropped with `owner`:
        what a run never records of a copy is not kept past the memory it was made for.

        Args:
            origin: The value copied.
            copied: Its copy, noted before anything changes it. A part the two share needs no note.
            owner: The object the copy was made for, such as a branch's working memory, which nothing in the copy may hold
                and which must allow weak references.
            is_rebuilt: Whether the copy was built from a dump of its origin, which may change the type of its scalars.
        """
        noted_ids: list[int] = []
        stack: list[tuple[object, object]] = [(origin, copied)]
        while stack:
            origin_node, copied_node = stack.pop()
            if origin_node is copied_node or not _is_composite(value=copied_node):
                continue
            copied_id = id(copied_node)
            if copied_id in self._noted_copies:
                continue
            matching_parts = _matching_parts(origin=origin_node, copied=copied_node)
            if matching_parts is None:
                continue
            origin_note = self._noted_copies.get(id(origin_node))
            rebuilt_node = copied_node if is_rebuilt else None
            if origin_note is None:
                self._noted_copies[copied_id] = _NotedCopy(copied=copied_node, origin=origin_node, rebuilt=rebuilt_node)
            else:
                self._noted_copies[copied_id] = _NotedCopy(
                    copied=copied_node, origin=origin_note.origin, rebuilt=origin_note.rebuilt if rebuilt_node is None else rebuilt_node
                )
            noted_ids.append(copied_id)
            stack.extend(matching_parts)
        if noted_ids:
            self._drop_notes_with_owner(owner=owner, noted_ids=noted_ids)

    def _drop_notes_with_owner(self, *, owner: object, noted_ids: list[int]) -> None:
        noted_copies = self._noted_copies
        copy_owners = self._copy_owners
        # The first object noted names the group: its note holds the object, so no other group takes its identity.
        group_id = noted_ids[0]

        def _drop_notes() -> None:
            dropped = [noted_copies.pop(noted_id, None) for noted_id in noted_ids]
            copy_owners.pop(group_id, None)
            dropped.clear()

        copy_owners[group_id] = weakref.ref(owner, lambda _: _drop_notes())

    def add(self, *, value: object) -> Repeats:
        """Add `value` to the values measured together, and return what writing them all out would repeat.

        The walk is iterative, so a deep value does not exhaust the interpreter's recursion, and it visits every
        composite no earlier value held once. A composite met again inside itself, which a dump could not write, counts
        as one value.

        Args:
            value: Any value a run holds, such as a stuff's content or a list of contents.

        Returns:
            The values and characters writing out every value added so far would repeat.
        """
        if not _is_composite(value=value):
            scalar_values, scalar_characters = _scalar_weight(value=value)
            self._expanded_values += scalar_values
            self._expanded_characters += scalar_characters
            self._count_distinct_scalar(value=value)
            return self.repeats

        in_progress: set[int] = set()
        stack: list[tuple[object, bool]] = [(value, False)]
        while stack:
            node, parts_measured = stack.pop()
            node_id = id(node)
            if not parts_measured:
                if node_id in self._expanded_sizes or node_id in in_progress:
                    continue
                in_progress.add(node_id)
                stack.append((node, True))
                for part in _parts_of(value=node):
                    if _is_composite(value=part):
                        part_id = id(part)
                        if part_id not in self._expanded_sizes and part_id not in in_progress:
                            stack.append((part, False))
                continue

            expanded_values = own_values = 1
            expanded_characters = own_characters = _field_name_characters(value=node)
            for part in _parts_of(value=node):
                if _is_composite(value=part):
                    part_values, part_characters = self._expanded_sizes.get(id(part), (1, 0))
                else:
                    part_values, part_characters = _scalar_weight(value=part)
                    own_values += part_values
                    if _is_text(value=part):
                        self._count_distinct_text(text=part)
                    else:
                        own_characters += part_characters
                expanded_values += part_values
                expanded_characters += part_characters
            self._count_distinct_composite(node=node, own_size=WrittenSize(values=own_values, characters=own_characters))
            self._expanded_sizes[node_id] = (expanded_values, expanded_characters)
            self._parts_held.append(node)
            in_progress.discard(node_id)

        root_values, root_characters = self._expanded_sizes[id(value)]
        self._expanded_values += root_values
        self._expanded_characters += root_characters
        return self.repeats

    def add_gathering(self, *, value: object, gathered: Iterable[object]) -> Repeats:
        """Add `value`, a gathering of values added before, counting each gathered value it holds as one value.

        A gathering is a value the runtime builds by holding values already written out, each once, such as a batch's
        list of its branches' results or a parallel's combination of its branches' results. Writing it out writes them
        again, but no more than once each, so they are counted as written once already: each gathered value that was
        added before weighs one value here, while the rest of the gathering, and any gathered value never added, is
        measured as `add` measures it, a gathered value held in several places being counted wherever it is held
        beyond the places `gathered` lists. The expanded sizes kept for later values stay whole, so a later value holding the
        gathering itself counts everything the gathering writes. A gathered value added before is not counted at all
        here, its place in the gathering included, so a gathering of values that share nothing repeats nothing.

        Args:
            value: The gathering, which holds each of `gathered` once.
            gathered: The values the gathering holds, one entry for each place it holds one.

        Returns:
            The values and characters writing out every value added so far would repeat.
        """
        known_sizes = [self._expanded_sizes.get(id(part)) for part in gathered]
        self.add(value=value)
        for known_size in known_sizes:
            if known_size is None:
                continue
            gathered_values, gathered_characters = known_size
            self._expanded_values -= gathered_values
            self._expanded_characters -= gathered_characters
        return self.repeats

    def _count_distinct_scalar(self, *, value: object) -> None:
        """Count a scalar a dump writes as distinct: one value, and its characters unless that very text was counted.

        A text held in several places, such as one input copied into several text fields, is written once for each, so
        its characters count as distinct once.
        """
        scalar_values, scalar_characters = _scalar_weight(value=value)
        self._distinct_values += scalar_values
        if _is_text(value=value):
            self._count_distinct_text(text=value)
        else:
            self._distinct_characters += scalar_characters

    def _count_distinct_text(self, *, text: object) -> None:
        """Count the characters of a text as distinct, unless that very text was counted."""
        if id(text) in self._texts_seen:
            return
        self._texts_seen.add(id(text))
        self._parts_held.append(text)
        self._distinct_characters += _scalar_weight(value=text)[1]

    def _count_distinct_composite(self, *, node: object, own_size: WrittenSize) -> None:
        """Count what a composite measured for the first time holds itself as distinct, less what its origin counted already."""
        noted_copy = self._noted_copies.get(id(node))
        if noted_copy is None:
            distinct_size = _size_not_held_by(origin=node, copied=node) if id(node) in self._origins_counted else own_size
        else:
            origin = noted_copy.origin
            rebuilt = noted_copy.rebuilt
            is_copy_of_rebuilt = rebuilt is not None and rebuilt is not node
            if is_copy_of_rebuilt and self._is_counted(part=rebuilt):
                # Compared with what it was copied from as it is, so that what was changed in place since counts as distinct.
                distinct_size = _size_not_held_by(origin=rebuilt, copied=node)
            elif not self._is_counted(part=origin):
                distinct_size = own_size
            elif rebuilt is not None:
                distinct_size = _size_not_held_by_source(source=origin, rebuilt=rebuilt)
                if is_copy_of_rebuilt:
                    changed_size = _size_not_held_by(origin=rebuilt, copied=node)
                    distinct_size = WrittenSize(
                        values=distinct_size.values + changed_size.values, characters=distinct_size.characters + changed_size.characters
                    )
            else:
                distinct_size = _size_not_held_by(origin=origin, copied=node)
            self._count_origin(origin=origin)
            if is_copy_of_rebuilt:
                self._count_origin(origin=rebuilt)
        self._distinct_values += distinct_size.values
        self._distinct_characters += distinct_size.characters

    def _is_counted(self, *, part: object) -> bool:
        """Whether what a composite holds itself was counted as distinct, through itself or through a copy of it."""
        return id(part) in self._origins_counted or id(part) in self._expanded_sizes

    def _count_origin(self, *, origin: object) -> None:
        """Remember that what `origin` holds itself was counted as distinct, through a copy of it."""
        if not self._is_counted(part=origin):
            self._origins_counted.add(id(origin))
            self._parts_held.append(origin)


def measure_repeats(*, value: object) -> Repeats:
    """Count what a dump of `value` would write beyond the distinct parts it holds.

    The expanded size of every composite is memoised by its identity (`RepeatsMeter`), so a part shared a million times
    is measured once.

    Args:
        value: Any value a run holds, such as a stuff's content or a list of contents.

    Returns:
        The values and characters the dump would repeat.
    """
    return RepeatsMeter().add(value=value)


def ensure_repeats_within_limits(*, value: object, slot: str, limits: RepeatedValuesLimits | None = None) -> None:
    """Refuse `value` when a dump of it would repeat more of its shared parts than this runtime writes out.

    Args:
        value: The value about to be kept or written out, such as a pipe's output content or a run's contents.
        slot: The value as a caller reads it, such as "the output of the pipe 'combine'".
        limits: The limits to hold it to, `repeated_values_limits()` when None.

    Raises:
        RepeatedValuesOverLimitError: A dump would repeat more values, or more characters, than the limits allow.
    """
    ensure_measured_repeats_within_limits(repeats=measure_repeats(value=value), slot=slot, limits=limits)


def ensure_measured_repeats_within_limits(*, repeats: Repeats, slot: str, limits: RepeatedValuesLimits | None = None) -> None:
    """Refuse values whose writing out was measured to repeat more of their shared parts than this runtime writes out.

    Args:
        repeats: What writing the values out would repeat, as `measure_repeats` or a `RepeatsMeter` measured it.
        slot: The values as a caller reads them, such as "the values recorded in the run's graph".
        limits: The limits to hold them to, `repeated_values_limits()` when None.

    Raises:
        RepeatedValuesOverLimitError: Writing them out would repeat more values, or more characters, than the limits allow.
    """
    effective_limits = limits or repeated_values_limits()
    if repeats.values > effective_limits.max_values:
        msg = (
            f"Writing out {slot} would repeat more than {effective_limits.max_values} values of the parts it shares "
            f"({repeats.values}): `max_repeated_values` under `[interpreter.method_limits]`."
        )
        raise RepeatedValuesOverLimitError(msg, slot=slot, unit="values", limit=effective_limits.max_values)
    if repeats.characters > effective_limits.max_characters:
        msg = (
            f"Writing out {slot} would repeat more than {effective_limits.max_characters} characters of the parts it "
            f"shares ({repeats.characters}): `max_repeated_characters` under `[interpreter.method_limits]`."
        )
        raise RepeatedValuesOverLimitError(msg, slot=slot, unit="characters", limit=effective_limits.max_characters)
