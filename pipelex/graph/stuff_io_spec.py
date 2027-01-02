"""The GraphSpec io item a pipe run writes for a stuff it holds.

Every site that records a stuff on a graph node (a pipe's declared inputs at its start, its main
output at its end, a lifted pipe's plural companion slots, a parallel's branch outputs) builds the
item here, so what the item says about the stuff, its multiplicity above all, cannot drift between
them. Both graph builders read these items as they were written: the in-process `GraphTracer`
directly, and the event-replay `GraphSpecAssembler` through the trace events that carry them.

An item carries its stuff's value the first time a node of the graph records the stuff, and names it by its digest alone
afterwards (`GraphValuesMeter.is_written`), so a value is written out once however many nodes read it. The tracer that
writes a digest alone wrote its value earlier itself, in an event of the same attempt: a workflow of its own, such as a
batch item's on a distributed engine, or a new attempt has a tracer of its own, which writes each value it records once.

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
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.telemetry.workflow_execution import get_workflow_execution

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from pipelex.core.memory.working_memory import WorkingMemory, WorkingMemorySnapshot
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

    The branches of a `PipeBatch` or a `PipeParallel`, among others, work on deep copies of the values their run holds. Each
    place that makes such a copy says so (`note_copies`, `note_memory_copy`, `note_snapshot`), so that a value built from a copy counts what
    it holds of it as repeated, as it would had it been built from the value itself. A `PipeCompose` field whose target is
    of another class than the value it reads builds that value again, which its step says too (`note_rebuilt`).

    The meter also knows which values the graph has already written out (`is_written`), so that each is written once. A
    live run's stuff keeps one content, so its digest tells. A dry run gives one digest several contents when it runs
    every outcome of a condition whose result has a digest its caller fixed, and the graph keeps the last one, so there
    an output is written again when its content is not the one last written under its digest.

    A list has two copies under its digest: a pipe reading or giving it as ``X[]`` holds it without the gaps of its missing
    items. The list with its gaps counts as written only once a copy with them was, which stands for the shorter one too.

    An orchestrator that replays its workflow code records the run's first nodes again on a replay, in events the store
    keeps from the execution before, where a value the workflow code made has another digest. What is recorded during a
    replay therefore counts as written only until the replay ends: the first node to record the value after it writes it.
    """

    def __init__(self, *, run_mode: PipeRunMode = PipeRunMode.LIVE) -> None:
        self._run_mode = run_mode
        self._digests: set[str] = set()
        self._meter = RepeatsMeter()
        # The digests whose value a node of the graph has recorded, each with whether the value is a list with its gaps.
        self._written_digests: set[tuple[str, bool]] = set()
        # The same of the values a node recorded while the workflow code was replaying.
        self._replayed_digests: set[tuple[str, bool]] = set()
        # In a dry run, the content last written out as an output under each digest, and the one of the item built since,
        # which takes its place once a node records that item.
        self._output_contents: dict[str, StuffContent] = {}
        self._offered_contents: dict[str, StuffContent] = {}

    def is_written(self, *, stuff: "Stuff", is_output: bool) -> bool:
        """Whether the graph already holds the value of `stuff`, so that an item names it by its digest alone.

        Args:
            stuff: The stuff about to be recorded.
            is_output: Whether a node records it as an output it made. An input was some node's output before, or is an
                input of the run, so the graph holds its value once it holds one under its digest, with its gaps if it
                has any.
        """
        written_key = (stuff.stuff_code, stuff.has_gaps)
        is_known = written_key in self._written_digests or (written_key in self._replayed_digests and _is_replaying())
        if not is_known:
            return False
        if self._run_mode.is_live or not is_output:
            return True
        return self._output_contents.get(stuff.stuff_code) is stuff.content

    def offer_output(self, *, stuff: "Stuff") -> None:
        """Note that an item writes out the content of `stuff` as a node's output, which only a dry run needs to know."""
        if not self._run_mode.is_live:
            self._offered_contents[stuff.stuff_code] = stuff.content

    def confirm_written(self, *, digest: str, has_gaps: bool) -> None:
        """Record that a node of the graph keeps the value written under `digest`.

        The tracer says so as it records the item, not the site that builds it: an item built for a node that is then
        never recorded, such as one a later input of the same node stops, leaves the value to be written again.

        Args:
            digest: The digest of the value.
            has_gaps: Whether the value written is a list with the gaps of its missing items.
        """
        written_digests = self._replayed_digests if _is_replaying() else self._written_digests
        written_digests.update({(digest, False), (digest, has_gaps)})
        offered_content = self._offered_contents.pop(digest, None)
        if offered_content is not None:
            self._output_contents[digest] = offered_content

    def note_copies(self, *, copies: "Iterable[tuple[object, object]]", owner: object) -> None:
        """Say which deep copies the runtime made of the run's values (`RepeatsMeter.note_copy`).

        Args:
            copies: Each value copied, with its copy.
            owner: The object the copies were made for, which the notes are dropped with.
        """
        for origin, copied in copies:
            self._meter.note_copy(origin=origin, copied=copied, owner=owner)

    def note_rebuilt(self, *, copies: "Iterable[tuple[object, object]]", owner: object) -> None:
        """Say which of the run's values a construct built again, as another class or as a plain list or mapping.

        Args:
            copies: Each value read, with what was built of it. A value kept as it is needs no note, and is left out.
            owner: The object the values were built for, which the notes are dropped with.
        """
        for origin, copied in copies:
            self._meter.note_copy(origin=origin, copied=copied, owner=owner, is_rebuilt=True)

    def note_list_without_gaps(self, *, with_gaps: object, without_gaps: object, owner: object) -> None:
        """Say that a list was just made of the items of another that exist, for a pipe that reads it as `X[]`.

        Args:
            with_gaps: The list holding a gap in the place of each missing item.
            without_gaps: The list made of its other items.
            owner: The stuff holding the shorter list, which the note is dropped with.
        """
        self._meter.note_copy(origin=with_gaps, copied=without_gaps, owner=owner)

    def note_memory_copy(self, *, memory: "WorkingMemory", copied_memory: "WorkingMemory") -> None:
        """Say that `copied_memory` was just made as a deep copy of `memory`, or of a part of it."""
        for name, copied_stuff in copied_memory.root.items():
            if name in memory.root:
                self._meter.note_copy(origin=memory.root[name].content, copied=copied_stuff.content, owner=copied_memory)

    def note_snapshot(self, *, memory: "WorkingMemory", snapshot: "WorkingMemorySnapshot") -> None:
        """Say that `snapshot` was just taken of `memory`, before the pipe it is kept for can change what the memory holds.

        Each stuff of the snapshot owns the notes of its content: put back in the memory, it keeps them until it is replaced,
        so that one failure after another leaves no more copies held than the memory holds.
        """
        for name, copied_stuff in snapshot.root.items():
            self._meter.note_copy(origin=memory.root[name].content, copied=copied_stuff.content, owner=copied_stuff)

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


def _is_replaying() -> bool:
    """Whether the call runs in workflow code that its orchestrator is replaying."""
    workflow_execution = get_workflow_execution()
    return workflow_execution is not None and workflow_execution.is_replaying()


def make_stuff_io_spec(
    *,
    name: str,
    stuff: "Stuff",
    include_data: bool,
    is_output: bool,
    graph_values: GraphValuesMeter | None,
    extra: dict[str, Any] | None = None,
) -> IOSpec:
    """Build the io item for `stuff`, recorded on its node under `name`.

    Args:
        name: The variable name the node knows the stuff by.
        stuff: The stuff itself, as the run holds it.
        include_data: Whether the graph records the stuff's full serialized content (full data capture). The item then
            carries it, unless the graph holds it already.
        is_output: Whether the node made the stuff, rather than read it as an input or handed one back.
        graph_values: The meter of the run's graph values, which admits the content before it is written out when
            `include_data` is set and tells whether it was written already; None when the run keeps no graph.
        extra: Extra markers for the item, such as the optional-output marker.

    Raises:
        RepeatedValuesOverLimitError: The content is included, and writing out the graph's values with it would repeat
            more than the run's repetition limits allow.
    """
    is_written_here = include_data
    if include_data and graph_values is not None:
        graph_values.admit(stuff=stuff)
        is_written_here = not graph_values.is_written(stuff=stuff, is_output=is_output)
        if is_written_here and is_output:
            graph_values.offer_output(stuff=stuff)
    return IOSpec(
        name=name,
        concept=stuff.concept.code,
        content_type=stuff.content.content_type,
        digest=stuff.stuff_code,
        data=stuff.content.smart_dump() if is_written_here else None,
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
