"""A memo for a depth-first walk that stops on what is already on its current path.

Several walks over a method's graphs, its concepts or its pipes, guard against a cycle by carrying the set of nodes on
the path from the root and stopping on a node already in it. Such a walk reaches a node shared by several parents once
per path to it, so a few nodes that each reach the next one several times make it do work that multiplies at every
level. Remembering what a node yielded fixes that, but what a node yields can depend on the path it was reached by: a
node below it that is on the path is cut there, and is followed when it is not.

`PathScopedMemo` remembers a result together with what it depended on. While a node is computed, every path membership
the walk checks is recorded with `touch`. The result depends on the path only through those checks, so it is reused for
a later path that answers each of them the same way: the later path holds the same recorded nodes as the first one did.
In an acyclic graph no recorded node is ever on the path of a node it lies below, so each node is computed once, whatever
the number of paths to it.
"""

from collections.abc import Callable, Hashable
from typing import Generic, NamedTuple, TypeVar

_KeyT = TypeVar("_KeyT", bound=Hashable)
_ValueT = TypeVar("_ValueT")


class _MemoEntry(NamedTuple, Generic[_ValueT]):
    touched: frozenset[Hashable]
    """Every node whose presence on the path the computation checked."""

    on_path: frozenset[Hashable]
    """Which of them were on the path when the result was computed."""

    value: _ValueT


class PathScopedMemo(Generic[_KeyT, _ValueT]):
    """Remembers what a path-guarded walk yielded for a key, valid for every path that agrees on what the walk checked.

    One memo serves one walk: a result is only reused within the state the walk reads, such as one library, so the memo
    lives as long as the walk does.
    """

    def __init__(self) -> None:
        self._entries: dict[_KeyT, list[_MemoEntry[_ValueT]]] = {}
        self._touched_stack: list[set[Hashable]] = []

    def touch(self, *, node: Hashable) -> None:
        """Record that the walk checks whether `node` is on its path, inside the computation now running."""
        if self._touched_stack:
            self._touched_stack[-1].add(node)

    def recall_or_compute(self, *, key: _KeyT, path: frozenset[Hashable], compute: Callable[[], _ValueT]) -> _ValueT:
        """The result for `key` reached by `path`: a remembered one when `path` agrees with it, else `compute()`, remembered.

        Args:
            key: What is being computed, such as a node, or a node with the state it is reached in.
            path: The nodes on the path from the root when the walk reaches `key`, as the walk's own guard holds them.
            compute: Computes the result. It must call `touch` for every path membership it checks, and its result must
                depend on the path through those checks alone.
        """
        for entry in self._entries.get(key, ()):
            if path & entry.touched == entry.on_path:
                # Reusing the result stands for the checks that produced it, which the computation enclosing this one
                # depends on too.
                self._touch_all(nodes=entry.touched)
                return entry.value
        self._touched_stack.append(set())
        try:
            value = compute()
        finally:
            touched = frozenset(self._touched_stack.pop())
        self._entries.setdefault(key, []).append(_MemoEntry(touched=touched, on_path=path & touched, value=value))
        self._touch_all(nodes=touched)
        return value

    def _touch_all(self, *, nodes: frozenset[Hashable]) -> None:
        if self._touched_stack:
            self._touched_stack[-1].update(nodes)
