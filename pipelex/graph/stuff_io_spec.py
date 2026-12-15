"""The GraphSpec io item a pipe run writes for a stuff it holds.

Every site that records a stuff on a graph node (a pipe's declared inputs at its start, its main
output at its end, a lifted pipe's plural companion slots, a parallel's branch outputs) builds the
item here, so what the item says about the stuff, its multiplicity above all, cannot drift between
them. Both graph builders read these items as they were written: the in-process `GraphTracer`
directly, and the event-replay `GraphSpecAssembler` through the trace events that carry them whole.

A graph keeps each value once per stuff, in `GraphSpec.stuff_data`, but distinct stuffs may hold one part, such as the
outputs of several `PipeCompose` steps that each copy one input with `{ from = "x" }`: written out, the graph repeats
that part for each of them, as a dump of the run's values would. The values a run's graph records are therefore held
together to the run's repetition limits (`pipelex.core.stuffs.repeated_values`) as they are recorded, by the
`GraphValuesMeter` the run's tracer keeps, before each one is written out. That covers the values a run drops before
it ends, such as the intermediate values of a `PipeBatch` branch, which the check of the run's values at its end never
sees.
"""

from typing import TYPE_CHECKING, Any

from pipelex.core.stuffs.repeated_values import RepeatsMeter, ensure_measured_repeats_within_limits
from pipelex.graph.graphspec import IOSpec

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pipelex.core.stuffs.stuff import Stuff
    from pipelex.core.stuffs.stuff_content import StuffContent


GRAPH_VALUES_SLOT = "the values recorded in the run's graph"
"""The values a `GraphValuesMeter` refuses, as its error names them."""


class GraphValuesMeter:
    """The values one run's graph records, held together to the run's repetition limits as each one is recorded.

    The graph keeps one value per stuff digest, so a stuff recorded again, read by another node, adds nothing. Each new
    stuff's content is added to a `RepeatsMeter`, which measures, in time linear in the parts no earlier value held,
    what writing out every value recorded so far would repeat of the parts they share.

    The values the runtime itself writes out twice are not counted twice, since they repeat each value once at most
    rather than as often as a method copies it: a `PipeBatch` item, a copy of an item of the list the batch reads
    (`admit_copy`), and a batch's list, of its branches' results or of the items of the lists they gave, or a
    `PipeParallel`'s combination of its branches' results (`admit_gathering`). The controller admits them before its node
    records them, so the record finds their digest already admitted.
    """

    def __init__(self) -> None:
        self._digests: set[str] = set()
        self._meter = RepeatsMeter()

    def admit(self, *, stuff: "Stuff") -> None:
        """Count `stuff`'s content among the values the graph records, unless its digest is already recorded.

        Raises:
            RepeatedValuesOverLimitError: Writing out the graph's values, this one included, would repeat more than the
                run's repetition limits allow.
        """
        if stuff.stuff_code in self._digests:
            return
        self._digests.add(stuff.stuff_code)
        repeats = self._meter.add(value=stuff.content)
        ensure_measured_repeats_within_limits(repeats=repeats, slot=GRAPH_VALUES_SLOT)

    def admit_gathering(self, *, stuff: "Stuff", gathered: "Sequence[StuffContent]") -> None:
        """Count a gathering of recorded values, such as a batch's list of its branches' results, holding each once.

        Each gathered content already recorded, as a value or as a part of one, counts as written once already
        (`RepeatsMeter.add_gathering`); the rest of the gathering is counted as `admit` counts a value.

        Args:
            stuff: The gathering.
            gathered: The contents it holds itself, one entry for each place it holds one. A batch that joins its branches'
                lists gathers their items, never the lists: the gathering does not hold the lists, so naming them would take
                off the count sizes it never added.

        Raises:
            RepeatedValuesOverLimitError: Writing out the graph's values, this one included, would repeat more than the
                run's repetition limits allow.
        """
        if stuff.stuff_code in self._digests:
            return
        self._digests.add(stuff.stuff_code)
        repeats = self._meter.add_gathering(value=stuff.content, gathered=gathered)
        ensure_measured_repeats_within_limits(repeats=repeats, slot=GRAPH_VALUES_SLOT)

    def admit_copy(self, *, stuff: "Stuff") -> None:
        """Record `stuff` as admitted without counting it: a copy the runtime made of a value the graph records.

        A `PipeBatch` item is a copy of an item of the list the batch reads, which the graph records too, so the graph
        writes each item twice, never more. The copy keeps the item's texts, so a later value holding one of them still
        counts it as repeated.
        """
        self._digests.add(stuff.stuff_code)


def make_stuff_io_spec(
    *,
    name: str,
    stuff: "Stuff",
    include_data: bool,
    graph_values: GraphValuesMeter | None,
    extra: dict[str, Any] | None = None,
) -> IOSpec:
    """Build the io item for `stuff`, recorded on its node under `name`.

    Args:
        name: The variable name the node knows the stuff by.
        stuff: The stuff itself, as the run holds it.
        include_data: Whether to embed the stuff's full serialized content (full data capture).
        graph_values: The meter of the run's graph values, which admits the content before it is written out when
            `include_data` is set; None when the run keeps no graph.
        extra: Extra markers for the item, such as the optional-output marker.

    Raises:
        RepeatedValuesOverLimitError: The content is included, and writing out the graph's values with it would repeat
            more than the run's repetition limits allow.
    """
    if include_data and graph_values is not None:
        graph_values.admit(stuff=stuff)
    return IOSpec(
        name=name,
        concept=stuff.concept.code,
        content_type=stuff.content.content_type,
        digest=stuff.stuff_code,
        data=stuff.content.smart_dump() if include_data else None,
        multiplicity=stuff_io_multiplicity(stuff=stuff),
        extra=extra or {},
    )


def stuff_io_multiplicity(*, stuff: "Stuff") -> bool | None:
    """The multiplicity an io item records for `stuff`: `True` for a list, `None` for a single value.

    It is read off the value, not off any declaration: by the time a stuff exists the runtime has
    applied every rule that decides whether it is a list (a batch's item is single and its
    aggregate a list, a lifted plural output an empty list, a step run with `nb_output` a list), so
    the value is the one reading that the producer and every consumer of a stuff agree on.

    Never the item count. A variable-length list that produced one item would read as single, and
    an empty one would write `0`, which a GraphSpec reader refuses. `True` is truthful for every list.
    """
    return True if stuff.is_list else None
