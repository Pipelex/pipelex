"""A path-scoped memo reuses a walk's result only for a path that agrees with what the walk checked."""

from collections.abc import Mapping

from pipelex.tools.misc.path_scoped_memo import PathScopedMemo


class _CountingWalk:
    """Describes a node of a graph as the nested tuple of its children, cutting a child already on the path as `"cut"`."""

    def __init__(self, *, graph: Mapping[str, list[str]]) -> None:
        self.graph = graph
        self.memo: PathScopedMemo[str, object] = PathScopedMemo()
        self.nb_computed = 0

    def describe(self, *, node: str, path: frozenset[str]) -> object:
        self.memo.touch(node=node)
        if node in path:
            return "cut"
        return self.memo.recall_or_compute(key=node, path=path, compute=lambda: self._compute(node=node, path=path | {node}))

    def _compute(self, *, node: str, path: frozenset[str]) -> object:
        self.nb_computed += 1
        return (node, tuple(self.describe(node=child, path=path) for child in self.graph[node]))


def test_a_node_shared_by_several_parents_is_computed_once() -> None:
    graph = {f"level_{index}": [f"level_{index + 1}"] * 4 for index in range(12)}
    graph["level_12"] = []
    walk = _CountingWalk(graph=graph)

    walk.describe(node="level_0", path=frozenset())

    assert walk.nb_computed == 13


def test_a_result_that_cut_a_cycle_is_not_reused_under_a_path_that_would_not_cut_it() -> None:
    graph = {"root": ["left", "right"], "left": ["right"], "right": ["left"]}
    walk = _CountingWalk(graph=graph)

    description = walk.describe(node="root", path=frozenset())

    assert description == ("root", (("left", (("right", ("cut",)),)), ("right", (("left", ("cut",)),))))
