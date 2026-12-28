"""A process-wide cache held to the bytes its entries weigh, not to their number alone.

What a process keeps for the texts its callers send, such as the templates of the methods it serves, outlives the
request that brought them, and one such text may be large. `ByteBudgetCache` keeps the most recently used entries whose
weights fit a budget together, and never one entry that would take a large part of it.
"""

import threading
from collections import OrderedDict
from collections.abc import Hashable
from typing import Generic, TypeVar

KeyT = TypeVar("KeyT", bound=Hashable)
ValueT = TypeVar("ValueT")


class ByteBudgetCache(Generic[KeyT, ValueT]):
    """Values kept by key, the least recently used released first, within a budget of bytes and, when given, a number of entries.

    Each value is stored with its weight, which its caller estimates. A value heavier than `entry_bytes` is never
    stored, so its reader computes it again each time. Readers on several threads share the cache, under a lock.
    """

    def __init__(self, *, budget_bytes: int, entry_bytes: int, max_entries: int | None = None) -> None:
        self.budget_bytes = budget_bytes
        self.entry_bytes = entry_bytes
        self.max_entries = max_entries
        self.held_bytes = 0
        self._entries: OrderedDict[KeyT, tuple[ValueT, int]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, *, key: KeyT) -> ValueT | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry[0]

    def keep(self, *, key: KeyT, value: ValueT, weight: int) -> None:
        if weight > self.entry_bytes or weight > self.budget_bytes:
            return
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self.held_bytes -= previous[1]
            self._entries[key] = (value, weight)
            self.held_bytes += weight
            while self.held_bytes > self.budget_bytes or (self.max_entries is not None and len(self._entries) > self.max_entries):
                _released_key, (_released_value, released_weight) = self._entries.popitem(last=False)
                self.held_bytes -= released_weight

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self.held_bytes = 0

    def __len__(self) -> int:
        return len(self._entries)
