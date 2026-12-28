"""One output stuff for a dry-run condition: the record a condition leaves, and the rewrite applying it.

A dry run of a `PipeCondition` runs every outcome, since it cannot know which one a live run would
take, and each outcome writes its own stuff into the condition's one slot. The step after the
condition reads the last outcome's stuff, which is the condition's own output. To draw the
condition's result as one stuff that every outcome produces, the condition records which digests
its outcomes minted, and the graph builders move them onto its output digest once the graph is
built. When the outcomes disagree on what they write, the condition also records the typing that
covers them all, and every item carrying the shared stuff outside the outcomes takes it: the
condition's own item, the controllers enclosing the condition whose output it is, and the steps
reading it. One function for both builders (the in-process `GraphTracer` and the event-replay
`GraphSpecAssembler`) so the two cannot drift.
"""

from collections.abc import Iterator, Sequence
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from pipelex.graph.graphspec import EdgeKind, EdgeSpec, GraphSpec, IOData, IOSpec, NodeSpec


class ConditionOutputTyping(BaseModel):
    """The typing of a condition's shared output stuff, when its outcomes do not agree on one.

    Its multiplicity is `True` for a list and never an item count, as every io item records it
    (`stuff_io_multiplicity`), so the shared stuff reads the same on the condition and on the
    steps that read it.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    concept: str
    multiplicity: bool | None = None


class ConditionOutputMerge(BaseModel):
    """The outcome digests a dry-run condition merges onto its own output digest.

    Attributes:
        condition_node_id: The condition's graph node.
        shared_digest: The condition's output digest, which is the last outcome's stuff.
        merged_digests: The digests the other outcomes minted for the same slot.
        shared_typing: The typing of every item carrying the shared stuff outside the condition's
            outcomes, set when the outcomes write or declare different concepts or multiplicities,
            so that the shared stuff carries the declaration that covers every outcome rather than
            whichever outcome ran last.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    condition_node_id: str
    shared_digest: str
    merged_digests: list[str] = Field(default_factory=list)
    shared_typing: ConditionOutputTyping | None = None


def apply_condition_output_merges(*, graph: GraphSpec, merges: Sequence[ConditionOutputMerge]) -> GraphSpec:
    """Move every merged digest onto its condition's output digest, across every io item and edge.

    A merged digest is resolved transitively, so a condition run as another condition's outcome
    lands on the outer condition's digest. Each io item keeps its own concept and multiplicity,
    except the items a typed condition covers, which take its typing: on the stuff the
    condition's output resolves to, its own item and every item on a node outside every condition
    merged onto that stuff (the controllers enclosing it, the steps reading it), and, inside
    another condition's outcomes, the items on the nodes enclosing it. An item several typed
    conditions cover takes the outermost one's typing, the earlier in node order at equal depth.
    Applied once the graph is built, the rewrite does not depend on the order the merges were
    recorded in. The graph's values follow their digests: the shared digest keeps the value it
    holds, which is the last outcome's, and a merged digest's value is kept under it only when it
    holds none, so every item still refers to a value the graph records once.
    """
    if not merges:
        return graph

    renames: dict[str, str] = {}
    for merge in merges:
        for merged_digest in merge.merged_digests:
            if merged_digest != merge.shared_digest:
                renames[merged_digest] = merge.shared_digest

    shared_typings = _SharedTypings.build(graph=graph, merges=merges, renames=renames)

    return graph.model_copy(
        update={
            "nodes": [_rewrite_node(node=node, renames=renames, shared_typings=shared_typings) for node in graph.nodes],
            "edges": [_rewrite_edge(edge=edge, renames=renames) for edge in graph.edges],
            "stuff_data": _rekey_stuff_data(stuff_data=graph.stuff_data, renames=renames),
        }
    )


def _rekey_stuff_data(*, stuff_data: dict[str, IOData], renames: dict[str, str]) -> dict[str, IOData]:
    """The graph's values under the digests their items carry once the merged digests are renamed.

    A digest no merge renames keeps its value; a renamed one's value lands on the digest it resolves to only when that
    digest holds none, so the condition's own output keeps the value it holds.
    """
    rekeyed = {digest: value for digest, value in stuff_data.items() if digest not in renames}
    for digest, value in stuff_data.items():
        if digest in renames:
            resolved = _resolve_digest(digest=digest, renames=renames)
            if resolved is not None and resolved not in rekeyed:
                rekeyed[resolved] = value
    return rekeyed


class _TypingScope(NamedTuple):
    """A typed condition's place in the containment tree, and the typing it gives. The lowest rank is the outermost condition."""

    rank: tuple[int, int]
    condition_node_id: str
    typing: ConditionOutputTyping


class _SharedTypings:
    """Which typed condition, if any, covers an io item, read off the finished graph's containment tree.

    Every item of the graph is asked about, so what each answer needs of the typed conditions of a stuff is worked out once
    for the stuff: the outermost of them, and the outermost of those each enclosing node holds.
    """

    def __init__(
        self,
        *,
        parents: dict[str, str],
        conditions_by_digest: dict[str, set[str]],
        outermost_typings: dict[str, ConditionOutputTyping],
        enclosing_typings: dict[str, dict[str, ConditionOutputTyping]],
    ):
        self._parents = parents
        # Every condition merged onto a stuff, typed or not, bounds the outcomes its typing does not reach into.
        self._conditions_by_digest = conditions_by_digest
        # By stuff, the typing of the outermost typed condition merged onto it.
        self._outermost_typings = outermost_typings
        # By stuff, then by node, the typing of the outermost typed condition that is the node or that the node encloses.
        self._enclosing_typings = enclosing_typings

    @classmethod
    def build(cls, *, graph: GraphSpec, merges: Sequence[ConditionOutputMerge], renames: dict[str, str]) -> "_SharedTypings":
        parents = {edge.target: edge.source for edge in graph.edges if edge.kind == EdgeKind.CONTAINS}
        node_order = {node.node_id: index for index, node in enumerate(graph.nodes)}
        conditions_by_digest: dict[str, set[str]] = {}
        scopes_by_digest: dict[str, list[_TypingScope]] = {}
        for merge in merges:
            digest = _resolve_digest(digest=merge.shared_digest, renames=renames)
            if digest is None:
                continue
            conditions_by_digest.setdefault(digest, set()).add(merge.condition_node_id)
            if merge.shared_typing is None:
                continue
            nb_ancestors = sum(1 for _ in _iter_ancestors(node_id=merge.condition_node_id, parents=parents))
            scopes_by_digest.setdefault(digest, []).append(
                _TypingScope(
                    rank=(nb_ancestors, node_order.get(merge.condition_node_id, len(node_order))),
                    condition_node_id=merge.condition_node_id,
                    typing=merge.shared_typing,
                )
            )
        outermost_typings: dict[str, ConditionOutputTyping] = {}
        enclosing_typings: dict[str, dict[str, ConditionOutputTyping]] = {}
        for digest, scopes in scopes_by_digest.items():
            # The outermost first, and the earlier recorded of two at the same place, as the sort keeps their order.
            ranked_scopes = sorted(scopes, key=lambda scope: scope.rank)
            outermost_typings[digest] = ranked_scopes[0].typing
            typings_by_node: dict[str, ConditionOutputTyping] = {}
            for scope in ranked_scopes:
                for node_id in (scope.condition_node_id, *_iter_ancestors(node_id=scope.condition_node_id, parents=parents)):
                    if node_id in typings_by_node:
                        # An outer condition gave this node its typing, and every node enclosing it too.
                        break
                    typings_by_node[node_id] = scope.typing
            enclosing_typings[digest] = typings_by_node
        return cls(
            parents=parents, conditions_by_digest=conditions_by_digest, outermost_typings=outermost_typings, enclosing_typings=enclosing_typings
        )

    def typing_for(self, *, node_id: str, digest: str | None) -> ConditionOutputTyping | None:
        """The typing of the outermost typed condition covering `node_id`'s item on `digest`, if any.

        A typed condition covers an item on the stuff its output resolves to when the item's node is
        not inside its outcomes. A node inside another condition's outcomes on that stuff is covered
        only when it is the typed condition or encloses it, as an outcome sequence ending on a nested
        condition does: a sibling outcome writes its own value, which no typing describes better.
        """
        if digest is None or digest not in self._outermost_typings:
            return None
        conditions = self._conditions_by_digest[digest]
        if any(ancestor in conditions for ancestor in _iter_ancestors(node_id=node_id, parents=self._parents)):
            return self._enclosing_typings[digest].get(node_id)
        return self._outermost_typings[digest]


def _iter_ancestors(*, node_id: str, parents: dict[str, str]) -> Iterator[str]:
    """The controllers containing `node_id`, innermost first, stopping on a cycle."""
    seen = {node_id}
    current = parents.get(node_id)
    while current is not None and current not in seen:
        seen.add(current)
        yield current
        current = parents.get(current)


def _resolve_digest(*, digest: str | None, renames: dict[str, str]) -> str | None:
    """Follow the renames from `digest` to the digest it finally lands on."""
    visited: set[str] = set()
    current = digest
    while current is not None and current in renames and current not in visited:
        visited.add(current)
        current = renames[current]
    return current


def _rewrite_item(*, item: IOSpec, node_id: str, renames: dict[str, str], shared_typings: _SharedTypings) -> IOSpec:
    digest = _resolve_digest(digest=item.digest, renames=renames)
    update: dict[str, object] = {"digest": digest}
    typing = shared_typings.typing_for(node_id=node_id, digest=digest)
    if typing is not None:
        update["concept"] = typing.concept
        update["multiplicity"] = typing.multiplicity
    return item.model_copy(update=update)


def _rewrite_node(*, node: NodeSpec, renames: dict[str, str], shared_typings: _SharedTypings) -> NodeSpec:
    inputs = [_rewrite_item(item=item, node_id=node.node_id, renames=renames, shared_typings=shared_typings) for item in node.node_io.inputs]
    outputs = [_rewrite_item(item=item, node_id=node.node_id, renames=renames, shared_typings=shared_typings) for item in node.node_io.outputs]
    return node.model_copy(update={"node_io": node.node_io.model_copy(update={"inputs": inputs, "outputs": outputs})})


def _rewrite_edge(*, edge: EdgeSpec, renames: dict[str, str]) -> EdgeSpec:
    return edge.model_copy(
        update={
            "source_stuff_digest": _resolve_digest(digest=edge.source_stuff_digest, renames=renames),
            "target_stuff_digest": _resolve_digest(digest=edge.target_stuff_digest, renames=renames),
        }
    )
