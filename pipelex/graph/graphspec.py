"""GraphSpec Pydantic v2 models for representing pipeline execution graphs.

This module defines the canonical, versioned data model for Pipelex run graphs.
GraphSpec is renderer-agnostic and designed for JSON serialization.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Self, cast

from mthds.protocol.absence import is_absence_document
from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, computed_field, field_validator, model_serializer, model_validator

from pipelex.errors.problem import PipelexProblem
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of

# Redaction limits
MAX_PREVIEW_LENGTH = 200
MAX_STACK_LENGTH = 2000
# Where a stack trace capped at MAX_STACK_LENGTH dropped something: a traceback's outer frames, which the cap drops before
# its innermost ones; the end of an exception's message, too long to leave room for the frames; and the middle of a chain
# of exceptions, between its root cause and the exception that ended the pipe.
STACK_CUT_MARKER = "[outer frames cut]\n"
MESSAGE_CUT_MARKER = "... [message cut]\n"
CHAIN_CUT_MARKER = "\n[chained exceptions cut]\n"
# The lines Python's traceback module writes between two exceptions of a chain, the one above being the cause or the
# context of the one below.
_TRACEBACK_CHAIN_SEPARATOR = re.compile(
    r"\nThe above exception was the direct cause of the following exception:\n\n"
    r"|\nDuring handling of the above exception, another exception occurred:\n\n"
)
_TRACEBACK_HEADER = "Traceback (most recent call last):\n"
_TRACEBACK_FRAME_PREFIX = '  File "'

# Format tag stored in GraphSpec.meta so external tooling (e.g. the VS Code
# graph viewer) can recognize a JSON file as a Pipelex execution graph.
GRAPHSPEC_FORMAT = "mthds"


class GraphSpecMode(StrEnum):
    """Provenance mode for a GraphSpec."""

    DRY = "dry"
    LIVE = "live"
    STATIC = "static"

    @property
    def is_dry(self) -> bool:
        """Whether the graph records a dry run."""
        match self:
            case GraphSpecMode.DRY:
                return True
            case GraphSpecMode.LIVE | GraphSpecMode.STATIC:
                return False


def make_graphspec_meta(*, mode: GraphSpecMode, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build canonical GraphSpec metadata while preserving caller extras."""
    meta = dict(extra or {})
    meta["format"] = GRAPHSPEC_FORMAT
    meta["mode"] = mode
    return meta


class NodeKind(StrEnum):
    """Types of nodes in the execution graph."""

    PIPE_CALL = "pipe_call"
    CONTROLLER = "controller"
    OPERATOR = "operator"
    INPUT = "input"
    OUTPUT = "output"
    ARTIFACT = "artifact"
    ERROR = "error"
    # A PipeSequence binding step: it runs no pipe, and produces the stuff it binds from a path in working memory.
    BINDING = "binding"

    @property
    def is_invocation(self) -> bool:
        """Whether a node of this kind is the run of a pipe, which an invocation path names."""
        match self:
            case NodeKind.PIPE_CALL | NodeKind.CONTROLLER | NodeKind.OPERATOR:
                return True
            case NodeKind.INPUT | NodeKind.OUTPUT | NodeKind.ARTIFACT | NodeKind.ERROR | NodeKind.BINDING:
                return False


class NodeStatus(StrEnum):
    """Execution status of a node."""

    SCHEDULED = "scheduled"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELED = "canceled"


class EdgeKind(StrEnum):
    """Types of edges in the execution graph."""

    CONTROL = "control"
    DATA = "data"
    CONTAINS = "contains"
    SELECTED_OUTCOME = "selected_outcome"
    BATCH_ITEM = "batch_item"  # list → item extraction during batch iteration
    BATCH_AGGREGATE = "batch_aggregate"  # items → output list aggregation
    PARALLEL_COMBINE = "parallel_combine"  # branch outputs → combined output in PipeParallel

    @property
    def is_data(self) -> bool:
        match self:
            case EdgeKind.DATA:
                return True
            case (
                EdgeKind.CONTROL
                | EdgeKind.CONTAINS
                | EdgeKind.SELECTED_OUTCOME
                | EdgeKind.BATCH_ITEM
                | EdgeKind.BATCH_AGGREGATE
                | EdgeKind.PARALLEL_COMBINE
            ):
                return False

    @property
    def is_contains(self) -> bool:
        match self:
            case EdgeKind.CONTAINS:
                return True
            case (
                EdgeKind.CONTROL
                | EdgeKind.DATA
                | EdgeKind.SELECTED_OUTCOME
                | EdgeKind.BATCH_ITEM
                | EdgeKind.BATCH_AGGREGATE
                | EdgeKind.PARALLEL_COMBINE
            ):
                return False

    @property
    def is_selected_outcome(self) -> bool:
        match self:
            case EdgeKind.SELECTED_OUTCOME:
                return True
            case EdgeKind.CONTROL | EdgeKind.DATA | EdgeKind.CONTAINS | EdgeKind.BATCH_ITEM | EdgeKind.BATCH_AGGREGATE | EdgeKind.PARALLEL_COMBINE:
                return False

    @property
    def is_batch_item(self) -> bool:
        match self:
            case EdgeKind.BATCH_ITEM:
                return True
            case (
                EdgeKind.CONTROL
                | EdgeKind.DATA
                | EdgeKind.CONTAINS
                | EdgeKind.SELECTED_OUTCOME
                | EdgeKind.BATCH_AGGREGATE
                | EdgeKind.PARALLEL_COMBINE
            ):
                return False

    @property
    def is_batch_aggregate(self) -> bool:
        match self:
            case EdgeKind.BATCH_AGGREGATE:
                return True
            case EdgeKind.CONTROL | EdgeKind.DATA | EdgeKind.CONTAINS | EdgeKind.SELECTED_OUTCOME | EdgeKind.BATCH_ITEM | EdgeKind.PARALLEL_COMBINE:
                return False

    @property
    def is_parallel_combine(self) -> bool:
        match self:
            case EdgeKind.PARALLEL_COMBINE:
                return True
            case EdgeKind.CONTROL | EdgeKind.DATA | EdgeKind.CONTAINS | EdgeKind.SELECTED_OUTCOME | EdgeKind.BATCH_ITEM | EdgeKind.BATCH_AGGREGATE:
                return False


def _truncate_string(value: str | None, *, max_length: int) -> str | None:
    """Truncate a string to max_length with ellipsis if needed."""
    if value is None:
        return None
    if len(value) <= max_length:
        return value
    return value[: max_length - 3] + "..."


def cap_error_stack(*, stack: str | None) -> str | None:
    """A failed pipe's stack trace, capped at MAX_STACK_LENGTH, as every record of it carries it: the node and its event.

    A Python traceback runs from the outermost frame to the innermost and ends on the exception line, and a chain of
    exceptions (`raise ... from`, or an exception raised while handling another) prints its root cause first and the
    exception that ended the pipe last. So the cap keeps, in that order of priority, the root cause's innermost frames and
    exception line and the last exception's: it drops the chain's middle exceptions, behind CHAIN_CUT_MARKER, before it
    shares what is left between those two, and each one it cuts keeps its innermost frames behind STACK_CUT_MARKER and the
    start of its exception's message, ending on MESSAGE_CUT_MARKER where the message alone would crowd the frames out; an
    exception that was never raised, such as a cause rebuilt from a remote failure, has no frame and keeps the start of
    its message. A stack within the cap, a capped one included, is kept as it is, so capping twice changes nothing.

    The chain and its frames are read off the formatted text, as a stack reaches the node and its event: a message that
    quotes a traceback stays in the message, but one that quotes the line Python prints between two exceptions of a chain
    is read as such a link.
    """
    if stack is None or len(stack) <= MAX_STACK_LENGTH:
        return stack
    sections = _split_traceback_chain(stack=stack)
    if len(sections) == 1:
        return _cap_traceback_section(section=stack, budget=MAX_STACK_LENGTH)
    (_, root_cause), middle, (last_separator, last) = sections[0], sections[1:-1], sections[-1]
    budget = MAX_STACK_LENGTH - len(last_separator) - (len(CHAIN_CUT_MARKER) if middle else 0)
    if len(root_cause) + len(last) <= budget:
        # Both ends fit whole, so the chain has middle exceptions, the stack being over the cap: keep as many of them as
        # fit, the ones nearest the last first.
        kept_middle: list[tuple[str, str]] = []
        room = budget - len(root_cause) - len(last)
        for separator, section in reversed(middle):
            if len(separator) + len(section) > room:
                break
            kept_middle.insert(0, (separator, section))
            room -= len(separator) + len(section)
        middle_text = "".join(separator + section for separator, section in kept_middle)
        return root_cause + CHAIN_CUT_MARKER + middle_text + last_separator + last
    half = budget // 2
    if len(root_cause) <= half:
        root_budget = len(root_cause)
    elif len(last) <= half:
        root_budget = budget - len(last)
    else:
        root_budget = half
    capped_root_cause = _cap_traceback_section(section=root_cause, budget=root_budget)
    capped_last = _cap_traceback_section(section=last, budget=budget - root_budget)
    return capped_root_cause + (CHAIN_CUT_MARKER if middle else "") + last_separator + capped_last


def _split_traceback_chain(*, stack: str) -> list[tuple[str, str]]:
    """The exceptions of a formatted traceback's chain, root cause first, each with the separator line printed above it."""
    sections: list[tuple[str, str]] = []
    separator = ""
    section_start = 0
    for link in _TRACEBACK_CHAIN_SEPARATOR.finditer(stack):
        sections.append((separator, stack[section_start : link.start()]))
        separator = link.group()
        section_start = link.end()
    sections.append((separator, stack[section_start:]))
    return sections


def _cap_traceback_section(*, section: str, budget: int) -> str:
    """One exception's traceback, within budget: its innermost frames behind STACK_CUT_MARKER, starting at a whole frame
    when the cut leaves one to start at, and its exception's text, cut short behind MESSAGE_CUT_MARKER only when it would
    take more than half the budget and crowd the frames out.
    """
    if len(section) <= budget:
        return section
    frames, exception_text = _split_exception_text(section=section)
    if len(exception_text) > budget // 2 and len(frames) + len(exception_text) > budget:
        kept_length = max(budget // 2, budget - len(frames)) - len(MESSAGE_CUT_MARKER)
        exception_text = exception_text[: max(kept_length, 0)] + MESSAGE_CUT_MARKER
    room = budget - len(exception_text)
    if len(frames) > room:
        cut = len(frames) - max(room - len(STACK_CUT_MARKER), 0)
        if not (frames[cut - 1] == "\n" and frames.startswith(_TRACEBACK_FRAME_PREFIX, cut)):
            # The cut falls inside a frame: start at the next frame whole, when one is left to start at.
            next_frame = frames.find("\n" + _TRACEBACK_FRAME_PREFIX, cut)
            if next_frame >= 0:
                cut = next_frame + 1
        frames = STACK_CUT_MARKER + frames[cut:]
    return frames + exception_text


def _split_exception_text(*, section: str) -> tuple[str, str]:
    """One exception's traceback split into its frames and the text naming the exception.

    Python prints a traceback's header, then its frames, every line of which is indented, then the exception's text from
    its first unindented line on, so a traceback quoted in the exception's message stays in its text. An exception that
    was never raised, such as a cause rebuilt from a remote failure, prints no header and no frame: it is all text.
    """
    if not section.startswith(_TRACEBACK_HEADER):
        return "", section
    lines = section.splitlines(keepends=True)
    first_exception_line = 1
    while first_exception_line < len(lines) and lines[first_exception_line].startswith(" "):
        first_exception_line += 1
    split_at = sum(len(line) for line in lines[:first_exception_line])
    return section[:split_at], section[split_at:]


class PipelineRef(BaseModel):
    """Reference to the pipeline that was executed."""

    model_config = ConfigDict(extra="forbid", strict=True)

    domain: str | None = None
    main_pipe: str | None = None
    entrypoint: str | None = None


class TimingSpec(BaseModel):
    """Timing information for a node execution."""

    model_config = ConfigDict(extra="forbid", strict=True)

    started_at: datetime = Field(strict=False)
    ended_at: datetime = Field(strict=False)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def duration(self) -> float:
        """Duration in seconds, included in JSON serialization."""
        return (self.ended_at - self.started_at).total_seconds()

    # filter out the duration field (computed, not stored)
    @model_validator(mode="before")
    @classmethod
    def validate_duration(cls, data: dict[str, Any] | Self) -> dict[str, Any] | Self:
        """Filter out the duration field from dict input without mutating the original."""
        if isinstance(data, dict) and "duration" in data:
            return {key: value for key, value in data.items() if key != "duration"}
        return data


# The serialized content of one stuff, as an io item carries it on a trace event and as GraphSpec.stuff_data keeps it.
IOData = str | dict[str, Any] | list[str] | list[dict[str, Any]]

# How many values a stuff holds on a GraphSpec io item: `True` for a variable-length list, a
# positive integer for a fixed count, `False` for a single value (as is `None` where it is optional).
IOMultiplicity = bool | Annotated[int, Field(gt=0)]


class IOSpec(BaseModel):
    """Specification for an input or output variable.

    Previews are automatically truncated to MAX_PREVIEW_LENGTH to prevent
    accidental storage of large payloads or sensitive data.

    The optional `data` field holds the stuff's full serialized content when full data capture is
    enabled (`stuff_json_content`, the `--graph-full-data` CLI option), on the first io item of
    the trace events to record the stuff; the later ones name it by `digest`. A GraphSpec records
    each distinct value once, in `GraphSpec.stuff_data` under the item's `digest`, and its nodes'
    items never carry `data`: both graph builders move it there with `lift_io_data`.

    `concept` is always the bare concept code; whether the stuff is a list is `multiplicity`,
    in the encoding the pipe registry uses for a stuff spec's multiplicity: `True` for a
    variable-length list, a positive integer for a fixed count, `None` (or `False`) for a single
    value, a count of one reading as single. A reader takes absence as single.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    name: str
    concept: str | None = None
    content_type: str | None = None
    preview: str | None = None
    size: int | None = None
    digest: str | None = None
    data: IOData | None = None
    multiplicity: IOMultiplicity | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("preview", mode="after")
    @classmethod
    def truncate_preview(cls, value: str | None) -> str | None:
        """Truncate preview to MAX_PREVIEW_LENGTH."""
        return _truncate_string(value, max_length=MAX_PREVIEW_LENGTH)

    @property
    def concept_label(self) -> str | None:
        """The concept as a renderer labels this stuff, with its multiplicity marker (`Record[]`)."""
        return make_io_concept_label(concept=self.concept, multiplicity=self.multiplicity)


def make_io_concept_label(*, concept: str | None, multiplicity: IOMultiplicity | None) -> str | None:
    """A concept with the marker an author would write for the multiplicity: `[]`, `[N]` or nothing.

    A count of one, `False` and `None` all read as single and get no marker. `None` when there is no concept.
    """
    if concept is None:
        return None
    if multiplicity is True:
        return f"{concept}[]"
    if isinstance(multiplicity, int) and not isinstance(multiplicity, bool) and multiplicity > 1:
        return f"{concept}[{multiplicity}]"
    return concept


def output_digest_is_optional(*, output_specs: Sequence[IOSpec], digest: str) -> bool:
    """Whether a producer registered ``digest`` as a declared-optional (`?`) output.

    The optional marker rides the output IOSpec's ``extra`` dict (set at the pipe-run
    epilogue from the pipe's declared output presence). One helper for both graph builders
    (in-process GraphTracer and the event-replay assembler) so the optional-edge computation
    cannot drift between them.
    """
    for output_spec in output_specs:
        if output_spec.digest == digest:
            return bool(output_spec.extra.get("optional"))
    return False


def index_reader_node_ids(*, input_specs_by_node: Iterable[tuple[str, Sequence[IOSpec]]]) -> dict[str, list[str]]:
    """The nodes reading each stuff, by the stuff's digest: each node once, in the order the nodes are given.

    Made once per graph, so finding who reads each item of a batch costs one lookup rather than a pass over every node.
    One helper for both graph builders (the in-process GraphTracer and the event-replay assembler), so the batch edges
    they draw cannot drift apart.

    Args:
        input_specs_by_node: Each node of the graph, by its ID, with the io items it reads.
    """
    reader_node_ids: dict[str, list[str]] = {}
    for node_id, input_specs in input_specs_by_node:
        read_digests = dict.fromkeys(input_spec.digest for input_spec in input_specs if input_spec.digest is not None)
        for digest in read_digests:
            reader_node_ids.setdefault(digest, []).append(node_id)
    return reader_node_ids


def _items_of(*, data: IOData | None) -> list[Any] | None:
    """The items of a recorded list, ``None`` for any other value."""
    items = data.get("items") if isinstance(data, dict) else data
    return cast("list[Any]", items) if isinstance(items, list) else None


def is_list_with_gaps(*, data: IOData) -> bool:
    """Whether a recorded value is a list that keeps the gaps of its missing items."""
    return any(is_absence_document(item) for item in _items_of(data=data) or [])


def _is_list_without_gaps_of(*, data: IOData, held_data: IOData | None) -> bool:
    """Whether a recorded value is a list as a pipe reading or giving it as ``X[]`` has it, without the gaps the held one keeps."""
    held_items = _items_of(data=held_data) or []
    existing_items = [item for item in held_items if not is_absence_document(item)]
    return len(existing_items) < len(held_items) and existing_items == _items_of(data=data)


def keep_stuff_data(*, digest: str, data: IOData, stuff_data: dict[str, IOData]) -> None:
    """Record a value in ``stuff_data`` under its digest: the last one written is kept, as `lift_io_data` says, save that a
    list never loses its gaps to its copy without them.
    """
    if not _is_list_without_gaps_of(data=data, held_data=stuff_data.get(digest)):
        stuff_data[digest] = data


def lift_io_data(*, io_spec: IOSpec, stuff_data: dict[str, IOData]) -> IOSpec:
    """The io item as a graph node keeps it: its data recorded once in ``stuff_data``, under its digest.

    A run reads and writes one stuff on many nodes, a value consumed by every step of a sequence
    included. The first of those io items carries the content and the others name it by their
    digest, and events written before this was so carry it on each of them. The graph keeps one
    value per digest, so a value is recorded once per run however many nodes refer to it, and
    every node's item reaches it through its ``digest``. The value kept is the last one written: a
    live run's stuff keeps one content, but a dry run writes a condition's one stuff from each of
    its outcomes in turn, and the last to run is the one the condition returns. One pair of copies
    differs in a live run: a list that keeps the gaps of its missing items is handed without them
    to a pipe reading or giving it as ``X[]``. The list with its gaps is the one kept, whichever
    was written last, since it alone says which items are missing and why. An item with data but
    no digest names no entry to keep it under, which no recording site writes; its data is
    dropped.

    One helper for both graph builders (the in-process GraphTracer and the event-replay assembler),
    so what a graph keeps of a value cannot drift between them.

    Args:
        io_spec: The io item as the run recorded it, its data included.
        stuff_data: The graph's values by digest, which this sets the item's digest in.

    Returns:
        The item without its data, or the item itself when it carries none.
    """
    if io_spec.data is None:
        return io_spec
    if io_spec.digest is not None:
        keep_stuff_data(digest=io_spec.digest, data=io_spec.data, stuff_data=stuff_data)
    return io_spec.model_copy(update={"data": None})


class NodeIOSpec(BaseModel):
    """Input/output specification for a node."""

    model_config = ConfigDict(extra="forbid", strict=True)

    inputs: list[IOSpec] = Field(default_factory=empty_list_factory_of(IOSpec))
    outputs: list[IOSpec] = Field(default_factory=empty_list_factory_of(IOSpec))


class ModelUsageSpec(BaseModel):
    """What one inference model actually did for a node.

    This is the only place the graph records the model that **ran**. Everything else
    in a GraphSpec that names a model records what was *asked for*:
    ``execution_data.resolved_model`` holds the handle the pipe resolved to — which may
    still be an alias (``@default-premium``) — and the pipe blueprint holds the authored
    choice (``$writing-factual``). Those are three rungs of one ladder, and only this
    rung is the outcome: it survives alias resolution, deck defaults, and any fallback
    or retry that landed somewhere other than what was requested.

    A node genuinely uses more than one model in ordinary cases — a ``PipeLLM``'s text
    pass and its object-structuring pass resolve separately — so a node's models are a
    LIST. Collapsing them to "the model" would be wrong in exactly the way a single
    ``cost`` for mixed rated/unrated calls is wrong.

    ``cost`` follows ``NodeUsageSpec`` invariant 2: ``None`` iff no call to this model
    carried a rate table.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    inference_model_name: str
    inference_model_id: str
    # Kind of inference: "llm", "img_gen", "extract", "search", "judgment", "transcription",
    # "speech_gen". It does not tell a consumer whether the token counts are tokens: most calls of
    # every kind report the real tokens the provider read and wrote, while a call billed by the
    # request, the page, the second or the character, a Linkup search or fetch, an extraction
    # priced by its pages, a transcription priced by the seconds of audio it heard or a speech
    # generation priced by the characters it spoke, records each unit as 1_000_000 in each token
    # category so the per-million rates price one unit. Its usage says
    # so in `pricing_unit` (`pipelex.cogt.usage.pricing_unit`), which this spec does not carry
    # yet, so the token totals here still add those scaled counts.
    model_type: str
    inference_calls: int = 0
    rated_inference_calls: int = 0
    cost: float | None = None


class NodeUsageSpec(BaseModel):
    """Inference usage attributed to one graph node.

    Field names mirror the already-shipped client-facing ``TokensUsageRecord``
    (``reporting/usage_records.py``) so the graph does not introduce a fifth vocabulary
    for numbers this codebase already names four ways (``TokenCategory``,
    ``LLMTokenCostReportField``, ``GenAISpanAttr``, ``PostHogAttr``).

    INVARIANTS — the UI and every other consumer branch on these, not on guesses about
    why a number is missing:

      1. ``NodeSpec.usage is None`` <=> no usage was reported anywhere in the run —
         either usage collection was off, or the run made zero inference calls. As soon
         as ONE usage event was seen, EVERY node carries a spec, zeroed where nothing
         ran. A controller, a lifted pipe, and a PipeFunc all get ``inference_calls=0``,
         never ``usage=None``. So the field is all-or-nothing across a graph: it never
         distinguishes "this node was not measured" from "that node was".

      2. ``cost is None`` <=> ``rated_inference_calls == 0``. Nothing else. "Made no
         call" and "made only unrated calls" both land here and are told apart by
         ``inference_calls``.

      3. ``inference_calls > rated_inference_calls > 0`` => ``cost`` is a LOWER BOUND,
         not a total: some of this node's calls carried no rate table. The UI must mark
         it (a leading "≥").

      4. ``total_tokens`` is input_joined + output — the same definition as
         ``AggregatedCosts.total_nb_tokens``. It is NOT the sum of
         ``nb_tokens_by_category``: ``input_cached`` is a SUBSET of ``input``, not
         additive (see ``usage_records.py``), so summing double-counts. Never sum the
         dict; read this field.

      5. ``cost_input`` + ``cost_output`` == ``cost`` (to float precision). They are
         the same number split by direction, not extra charges, and they are None on
         exactly the same condition.

      6. ``by_model`` names the models that actually RAN, and its ``inference_calls``
         sum to this spec's own. It is a list because one node routinely uses more
         than one model (a PipeLLM's text pass and its object pass resolve
         separately). Ordered by descending calls, then by name, so a consumer can
         take the first entry as the dominant model without sorting.

    The same invariants hold for the ``subtree_*`` half, which covers this node plus
    every descendant (rolled up in the assembler, once, so no consumer re-derives it
    and disagrees).
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    # This node's own inference.
    inference_calls: int = 0
    rated_inference_calls: int = 0
    nb_tokens_by_category: dict[str, int] = Field(default_factory=dict)
    total_tokens: int = 0
    cost: float | None = None
    # Components of ``cost``: input is the joined input cost (non-cached + cached).
    # Both follow invariant 2 alongside ``cost`` — None iff nothing was priced.
    cost_input: float | None = None
    cost_output: float | None = None
    by_model: list[ModelUsageSpec] = Field(default_factory=empty_list_factory_of(ModelUsageSpec))

    # This node plus every descendant.
    subtree_inference_calls: int = 0
    subtree_rated_inference_calls: int = 0
    subtree_nb_tokens_by_category: dict[str, int] = Field(default_factory=dict)
    subtree_total_tokens: int = 0
    subtree_cost: float | None = None
    subtree_cost_input: float | None = None
    subtree_cost_output: float | None = None
    subtree_by_model: list[ModelUsageSpec] = Field(default_factory=empty_list_factory_of(ModelUsageSpec))


class GraphUsageSpec(BaseModel):
    """Run-level inference usage for a whole GraphSpec.

    ``total`` covers every usage the run reported, attributed or not — it is the graph's
    comparand for the cost report's own total. ``unattributed`` is the part that named no
    live node (the ``UNATTRIBUTED_NODE_ID`` fallback, or a node that never emitted a
    start event): surfaced as its own bucket rather than dropped, so the graph's total
    can never silently disagree with the cost report's.

    Both reuse ``NodeUsageSpec`` — one usage shape in the contract, not two. Neither has
    a subtree distinct from itself, so their ``subtree_*`` fields repeat their own.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    total: NodeUsageSpec
    unattributed: NodeUsageSpec


class NodeSpec(BaseModel):
    """Specification for a node in the execution graph.

    Each node represents a pipe invocation during execution.
    """

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    node_id: str = Field(validation_alias="id", serialization_alias="id")
    # The invocation path naming the pipe run this node is, the same in every run of the method and on every engine
    # (`pipelex.system.invocation_path`), beside the run-scoped `node_id`; None for a node that runs no pipe, such as a
    # binding step.
    path: str | None = None
    kind: NodeKind = Field(strict=False)
    pipe_code: str | None = None
    pipe_type: str | None = None
    description: str | None = None
    # The pipe's `activity`: the present-tense words a person watching the run reads for this step, shown in place of
    # `description` (spec: mthds-format.md, "What a Run Shows"); None when the pipe states none.
    activity: str | None = None
    # The pipe's `action`: its task in the imperative, which a drawing of the method titles the step with (spec:
    # mthds-format.md, "What a Step Does"); absent from the serialized node when the pipe states none, so a method stating
    # no action keeps the node it had before the member existed.
    action: str | None = None
    domain_code: str | None = None
    status: NodeStatus = Field(strict=False)
    # Why a `skipped` node was lifted (names the absent input); None for every other status.
    skip_reason: str | None = None
    timing: TimingSpec | None = None
    node_io: NodeIOSpec = Field(
        default_factory=NodeIOSpec,
        validation_alias="io",
        serialization_alias="io",
    )
    # The problem that ended a failed node, in the caller's view, located at the node's own pipe; None for every other
    # status.
    error: PipelexProblem | None = None
    # The stack trace of the error that ended a failed node, when the graph's data inclusion asks for it, capped at
    # MAX_STACK_LENGTH by cap_error_stack, which keeps its innermost frames. None on every node of the graph a completed
    # run returns, whose failures were all tolerated (GraphSpec.without_error_stacks).
    error_stack: str | None = None
    tags: dict[str, str] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    # Inference usage attributed to this node; None under NodeUsageSpec invariant 1.
    usage: NodeUsageSpec | None = None
    execution_data: dict[str, Any] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def serialize_without_absent_action(self, handler: SerializerFunctionWrapHandler):
        """An absent `action` is an absent member, never `null`. The return is deliberately unannotated: an annotation here
        would become the model's serialization JSON Schema and erase its shape.
        """
        dumped: dict[str, Any] = handler(self)
        if dumped.get("action") is None:
            dumped.pop("action", None)
        return dumped

    @field_validator("error_stack", mode="after")
    @classmethod
    def truncate_error_stack(cls, value: str | None) -> str | None:
        """Cap the stack trace at MAX_STACK_LENGTH, keeping its innermost frames."""
        return cap_error_stack(stack=value)


class EdgeSpec(BaseModel):
    """Specification for an edge in the execution graph."""

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    edge_id: str = Field(validation_alias="id", serialization_alias="id")
    source: str
    target: str
    kind: EdgeKind = Field(strict=False)
    # A data edge fed by a declared-optional (`?`) output: the value may be absent in other runs.
    optional: bool = False
    label: str | None = None
    # For batch edges, specify the stuff digests for renderers to connect stuff nodes directly
    source_stuff_digest: str | None = None
    target_stuff_digest: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class GraphSpec(BaseModel):
    """The canonical specification for a pipeline execution graph.

    This is the top-level model representing a complete run graph.
    It is versioned and designed for JSON serialization.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    graph_id: str
    created_at: datetime
    pipeline_ref: PipelineRef = Field(default_factory=PipelineRef)
    nodes: list[NodeSpec] = Field(default_factory=empty_list_factory_of(NodeSpec))
    edges: list[EdgeSpec] = Field(default_factory=empty_list_factory_of(EdgeSpec))
    # Run-level usage rollup; None under NodeUsageSpec invariant 1, alongside every node's.
    usage: GraphUsageSpec | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    pipe_registry: dict[str, dict[str, Any]] = Field(default_factory=dict)
    concept_registry: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Each distinct value the run recorded, once, keyed by the digest of the stuff holding it: a node's io item refers to
    # its value through its own `digest`, and carries no `data` of its own. Empty when the graph's data inclusion leaves
    # the values out (`stuff_json_content`).
    stuff_data: dict[str, IOData] = Field(default_factory=dict)

    @model_validator(mode="after")
    def ensure_values_recorded_once(self) -> Self:
        """Refuse a node io item carrying its own data: the graph keeps every value once, in `stuff_data`."""
        for node in self.nodes:
            for direction, items in (("inputs", node.node_io.inputs), ("outputs", node.node_io.outputs)):
                for item in items:
                    if item.data is not None:
                        msg = (
                            f"GraphSpec node '{node.node_id}' carries data on its {direction} item '{item.name}': "
                            "a graph records each value once, in 'stuff_data' under the item's digest"
                        )
                        raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def ensure_meta_contract(self) -> Self:
        existing_format = self.meta.get("format")
        if existing_format is None:
            self.meta["format"] = GRAPHSPEC_FORMAT
        elif existing_format != GRAPHSPEC_FORMAT:
            msg = f"GraphSpec.meta['format'] must be '{GRAPHSPEC_FORMAT}', got '{existing_format}'"
            raise ValueError(msg)
        if "mode" in self.meta:
            existing_mode = self.meta["mode"]
            try:
                self.meta["mode"] = GraphSpecMode(existing_mode)
            except ValueError as exc:
                allowed_modes = ", ".join(mode for mode in GraphSpecMode)
                msg = f"GraphSpec.meta['mode'] must be one of: {allowed_modes}; got '{existing_mode}'"
                raise ValueError(msg) from exc
        return self

    def without_error_stacks(self) -> Self:
        """The same graph with no stack trace on any node: what a completed run returns.

        Every failed node of a completed run is the failure an output declared `??` tolerated, or a pipe between it and the one
        that tolerated it. A stack trace quotes the exception's own text, which may hold the run's data, and whoever reads the
        result of a completed run is given the caller's view of the failure alone: the node's `error`, which stays.
        """
        nodes = [node if node.error_stack is None else node.model_copy(update={"error_stack": None}) for node in self.nodes]
        return self.model_copy(update={"nodes": nodes})

    def to_json(self) -> str:
        return self.model_dump_json(serialize_as_any=True, by_alias=True, indent=2)
