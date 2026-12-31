"""DynamoDB-backed event log implementation.

Stores trace events in a DynamoDB table with the schema:
    PK: PIPELINE_RUN#{pipeline_run_id}
    SK: EVENT#{chain_digest}#{writer_id}#{sequence:010d}
    payload: the full event as JSON, its lineage, workflow and attempt included
    ttl: epoch seconds at which DynamoDB may delete the item, the write time plus the configured retention

Every item fits DynamoDB's item limit, 400 KB counted over its attribute names
and values together. An event whose item would pass the budget set under that
limit (`EVENTS_TABLE_ITEM_BUDGET_BYTES`) is written as a copy with its bulky
values left out, largest first, until it fits (`TraceEvent.reduced_to_fit`):
an io item's `data`, an execution-data value such as a rendered prompt, a
condition's rendered value, then the pipe and concept registry entries. Each
data value left out is marked with its size, so a reader says it was too large
to record rather than showing nothing, and the event keeps its kind, ids, chain,
sequence and timing, so its row and every raw reader of the row are unchanged.
The `data` left out of the io items is then written in rows of its own, as many
values to a row as fit it (`StuffDataEvent`), whose sort key is the event's
followed by `#stuff_data#{rank}`: no later event carries a value again, since a
run's graph writes each once. Only a value too large for a row is in none.
An event is never refused or dropped for its size. The other event logs have no
such limit and keep every event whole.

The chain digest is the SHA-256 of the event's chain key, the event's lineage
followed by its own workflow and attempt (`TraceEvent.chain_key`), so a
workflow's new attempt, whose sequence starts again, never overwrites the rows
of its earlier one, while the sort key keeps one length however deep the
lineage and however long its workflow ids: DynamoDB refuses a sort key over
1,024 bytes. The row's chain itself is read back from its payload.

The schema is this backend's own, and no other writer's is promised to match
it. A row written by a version whose sort key named the workflow and no chain
holds an event without `attempt`, `lineage` or `path`, which the read refuses
with `EventLogSchemaMismatchError` rather than deduplicating it against a
current row.

Requires: pip install "pipelex[dynamodb]"
"""

import threading
import time
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError
from typing_extensions import override

from pipelex import log
from pipelex.system.exceptions import MissingDependencyError
from pipelex.system.execution_chain import execution_chain_digest
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, has_work_policy
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input
from pipelex.tracing.event_log_protocol import EventLogProtocol, deduplicate_and_order_events
from pipelex.tracing.exceptions import EventLogReadError, EventLogSchemaMismatchError, EventLogSetupError, TraceEventTooLargeError
from pipelex.tracing.trace_events import AnyTraceEvent, LeftOutValue, StuffDataEvent, TraceEvent, json_invalid_message

if TYPE_CHECKING:
    from pipelex.graph.graphspec import IOData

try:
    import boto3
    from boto3.dynamodb.conditions import Key as DynamoKey
except ImportError:
    boto3 = None  # type: ignore[assignment]
    DynamoKey = None  # type: ignore[assignment, misc]

_any_trace_event_adapter: TypeAdapter[TraceEvent] = TypeAdapter(AnyTraceEvent)

_SECONDS_PER_DAY = 86_400

# DynamoDB refuses an item over 400 KB, 409,600 bytes, counted over its attribute names and values together.
# The budget stays 29,600 bytes, about 7%, under that limit: the size below is computed over the whole item, but a
# number is counted at its upper bound rather than at DynamoDB's exact encoding, and the margin also absorbs any
# per-item overhead DynamoDB does not document. It is no setting: the limit is DynamoDB's, not a preference.
EVENTS_TABLE_ITEM_BUDGET_BYTES = 380_000

# The rank an item of values left out of an event is sized with, longer than any it takes.
_MAX_STUFF_DATA_RANK = 999_999

# DynamoDB stores a number in at most 21 bytes: up to 38 significant digits, two to a byte, plus one.
_DYNAMODB_MAX_NUMBER_BYTES = 21


def dynamodb_item_size(*, item: Mapping[str, Any]) -> int:
    """The size of an item as DynamoDB counts it against its item limit.

    Each attribute counts the UTF-8 length of its name plus its value's: a string's UTF-8 length, a boolean's single
    byte, and a number's upper bound, 21 bytes.

    Args:
        item: The item's attributes, as `put_item` receives them.

    Returns:
        The item's size in bytes, never under what DynamoDB counts.
    """
    total = 0
    for name, value in item.items():
        total += len(name.encode("utf-8"))
        if isinstance(value, str):
            total += len(value.encode("utf-8"))
        elif isinstance(value, bool):
            total += 1
        elif isinstance(value, int | float):
            total += _DYNAMODB_MAX_NUMBER_BYTES
        else:
            msg = f"An events-table item holds a {type(value).__name__} under '{name}', which the item size does not count"
            raise TypeError(msg)
    return total


class DynamoDBEventLog(EventLogProtocol):
    """Event log backed by AWS DynamoDB.

    Write path: PutItem per event, synchronous. DynamoDB's PK+SK uniqueness
    provides natural deduplication for Temporal replay re-emissions, since a
    replayed event has the same chain, writer and sequence, and so the same SK.
    Read path: Query on PK, then the events ordered as every event log returns
    them (`deduplicate_and_order_events`): the SK's chain digest orders the
    rows by no chain. The rule's deduplication finds nothing to drop here,
    the key having already kept one row per event.
    Retention: every item carries a `ttl` in epoch seconds, `retention_days`
    past its write, which is the attribute the events table expires items on,
    so a run's events are deleted by DynamoDB instead of being kept forever.
    Size: an event whose item would pass `EVENTS_TABLE_ITEM_BUDGET_BYTES` is
    written with its bulky values left out and marked, never refused or dropped,
    so every executed pipe keeps its node in the graph assembled from the table.

    WARNING: Do not call emit() from inside a Temporal workflow body — the
    synchronous boto3 HTTP call will block the workflow thread and trigger
    the deadlock detector. Use BufferingEventLog + act_flush_trace_events instead.
    """

    def __init__(self, *, table_name: str, region: str, retention_days: int, writer_id: str = "primary") -> None:
        if boto3 is None:
            lib_name = "boto3"
            lib_extra_name = "dynamodb"
            msg = "boto3 is required for the DynamoDB event log backend."
            raise MissingDependencyError(lib_name, lib_extra_name, msg)
        # The config refuses a retention under one day too, but a direct construction bypasses it,
        # and such a retention would expire every event as it is written.
        if retention_days < 1:
            msg = f"The DynamoDB event log needs a retention of at least one day, got retention_days={retention_days}."
            raise EventLogSetupError(msg)

        self._table_name = table_name
        self._region = region
        self._writer_id = writer_id
        self._retention_seconds = retention_days * _SECONDS_PER_DAY
        self._sequence: int = 0
        self._sequence_lock = threading.Lock()
        # Translate construction-time botocore failures (e.g. a misconfigured region) into our
        # domain EventLogSetupError, mirroring the read_events boundary. Best-effort callers
        # (tracing assembly) catch the EventLogError base and degrade rather than aborting the run.
        from botocore.exceptions import (  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            BotoCoreError,
            ClientError,
        )

        try:
            dynamodb: Any = boto3.resource("dynamodb", region_name=self._region)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            self._table: Any = dynamodb.Table(self._table_name)  # pyright: ignore[reportUnknownMemberType]
        except (ClientError, BotoCoreError) as exc:
            msg = f"Failed to construct the DynamoDB event-log client for table={self._table_name} region={self._region}: {exc}"
            raise EventLogSetupError(msg) from exc

    @property
    @override
    def writer_id(self) -> str:
        return self._writer_id

    @override
    def next_sequence(self) -> int:
        """Return the next sequence number. Shared by all emitters.

        Guarded by a per-instance lock so concurrent activity threads
        sharing this backend cannot collide on the dedup key.
        """
        with self._sequence_lock:
            seq = self._sequence
            self._sequence += 1
            return seq

    @staticmethod
    def _make_pk(pipeline_run_id: str) -> str:
        return f"PIPELINE_RUN#{pipeline_run_id}"

    @staticmethod
    def _make_sk(*, chain_key: str, writer_id: str, sequence: int) -> str:
        """The sort key of one event: its chain, its writer and its sequence, which tell it apart from every other event
        of its run.

        The chain is written as the SHA-256 hex digest of its key, so the sort key's length does not grow with the
        lineage, and the same chain always gives the same digest, so a replayed write still overwrites its own row.
        """
        return f"EVENT#{execution_chain_digest(chain_key=chain_key)}#{writer_id}#{sequence:010d}"

    def _key_condition(self, pipeline_run_id: str) -> Any:
        """Build a KeyConditionExpression for querying by pipeline_run_id."""
        return DynamoKey("PK").eq(self._make_pk(pipeline_run_id))  # pyright: ignore[reportOptionalCall]

    def _make_item(self, *, event: TraceEvent, ttl: int, sort_key_suffix: str = "") -> dict[str, Any]:
        """The item one event is written as."""
        return {
            "PK": self._make_pk(event.pipeline_run_id),
            "SK": self._make_sk(chain_key=event.chain_key, writer_id=event.writer_id, sequence=event.sequence) + sort_key_suffix,
            "pipeline_run_id": event.pipeline_run_id,
            "workflow_id": event.workflow_id,
            "attempt": event.attempt,
            "writer_id": event.writer_id,
            "sequence": event.sequence,
            "payload": event.model_dump_json(),
            "ttl": ttl,
        }

    @override
    def emit(self, event: TraceEvent) -> None:
        """Write a single event to DynamoDB. Synchronous and idempotent.

        An event whose item would pass `EVENTS_TABLE_ITEM_BUDGET_BYTES` is written as a copy with its bulky values
        left out and marked (`TraceEvent.reduced_to_fit`), followed by the rows holding the io items' values left out
        that fit one, with one warning when a value is in neither. The copy keeps the event's key, and the rows
        of its values are keyed on it, so a replay still overwrites its own rows.

        Raises:
            TraceEventTooLargeError: The event does not fit even with every bulky value left out, which the event
                models make unreachable for a real event.
        """
        # The retention counts from the write rather than from the event's own timestamp, which is for display only.
        # A replay's re-emission overwrites the item under the same key and only pushes its expiry a little later.
        ttl = int(time.time()) + self._retention_seconds
        item = self._make_item(event=event, ttl=ttl)
        original_bytes = dynamodb_item_size(item=item)
        items = [item]
        if original_bytes > EVENTS_TABLE_ITEM_BUDGET_BYTES:
            items = self._make_fitting_items(event=event, ttl=ttl, original_bytes=original_bytes)
        for fitting_item in items:
            self._table.put_item(Item=fitting_item)

    def _make_fitting_items(self, *, event: TraceEvent, ttl: int, original_bytes: int) -> list[dict[str, Any]]:
        """The items of an event too large for its row: the event with its bulky values left out until it fits, then those
        holding the io items' values left out that fit one.
        """
        # The item's other attributes keep their size, the event's keys never changing, so the payload loses the excess.
        reduction = event.reduced_to_fit(excess_bytes=original_bytes - EVENTS_TABLE_ITEM_BUDGET_BYTES)
        item = self._make_item(event=reduction.event, ttl=ttl)
        written_bytes = dynamodb_item_size(item=item)
        # The event's kind and node name it without quoting any traced value.
        event_fields: dict[str, Any] = event.model_dump(mode="json", include={"event_kind", "node_id"})
        if written_bytes > EVENTS_TABLE_ITEM_BUDGET_BYTES:
            msg = (
                f"The trace event event_kind={event_fields.get('event_kind')} node_id={event_fields.get('node_id')} of "
                f"pipeline_run_id={event.pipeline_run_id} is {written_bytes} bytes with every bulky value left out "
                f"({', '.join(reduction.left_out) or 'none'}), over the events table's budget of {EVENTS_TABLE_ITEM_BUDGET_BYTES} bytes"
            )
            raise TraceEventTooLargeError(msg)
        stuff_data_items, written_apart = self._make_stuff_data_items(event=event, values=reduction.left_out_values, ttl=ttl)
        left_out = [field_path for field_path in reduction.left_out if field_path not in written_apart]
        if left_out:
            log.warning(
                "A trace event too large for its row was written with values left out",
                fields={
                    **event_fields,
                    "pipeline_run_id": event.pipeline_run_id,
                    "original_bytes": original_bytes,
                    "written_bytes": written_bytes,
                    "left_out": left_out,
                },
            )
        return [item, *stuff_data_items]

    def _make_stuff_data_items(self, *, event: TraceEvent, values: list[LeftOutValue], ttl: int) -> tuple[list[dict[str, Any]], set[str]]:
        """The items holding the values left out of `event`, each value once and as many to an item as fit it, and the
        paths of those values in the event. A value too large for an item of its own is in none.
        """
        if not values:
            return [], set()
        # Sized with the longest rank, and holding no value: what is left is the room for the entries of the values.
        empty_item = self._make_stuff_data_item(event=event, rank=_MAX_STUFF_DATA_RANK, stuff_data={}, ttl=ttl)
        room_bytes = EVENTS_TABLE_ITEM_BUDGET_BYTES - dynamodb_item_size(item=empty_item)
        written_apart: set[str] = set()
        written_digests: set[str] = set()
        stuff_data_by_rank: list[dict[str, IOData]] = []
        used_bytes = 0
        for value in values:
            if value.digest not in written_digests:
                entry_bytes = value.entry_bytes
                if entry_bytes > room_bytes:
                    continue
                if not stuff_data_by_rank or used_bytes + entry_bytes > room_bytes:
                    stuff_data_by_rank.append({})
                    used_bytes = 0
                stuff_data_by_rank[-1][value.digest] = value.data
                used_bytes += entry_bytes
                written_digests.add(value.digest)
            written_apart.add(value.field_path)
        items = [
            self._make_stuff_data_item(event=event, rank=rank, stuff_data=stuff_data, ttl=ttl) for rank, stuff_data in enumerate(stuff_data_by_rank)
        ]
        return items, written_apart

    def _make_stuff_data_item(self, *, event: TraceEvent, rank: int, stuff_data: dict[str, "IOData"], ttl: int) -> dict[str, Any]:
        """The item of one `StuffDataEvent`, keyed after the event its values were left out of."""
        stuff_data_event = StuffDataEvent.make_beside(event=event, rank=rank, stuff_data=stuff_data)
        return self._make_item(event=stuff_data_event, ttl=ttl, sort_key_suffix=f"#stuff_data#{rank}")

    def _iter_items(self, *, pipeline_run_id: str) -> Iterator[dict[str, Any]]:
        """The rows of a run, read one page at a time as they are consumed, the work policy being asked about each page.

        Raises:
            EventLogReadError: DynamoDB could not be read.
            WorkRefusedError: The work policy refuses to read as much.
        """
        from botocore.exceptions import (  # ruff: ignore[import-outside-top-level] - optional dependency, lazy import
            BotoCoreError,
            ClientError,
        )

        nb_events = 0
        nb_bytes = 0
        page_start: dict[str, Any] = {}
        while True:
            try:
                response = self._table.query(KeyConditionExpression=self._key_condition(pipeline_run_id), ScanIndexForward=True, **page_start)
            except (ClientError, BotoCoreError) as exc:
                msg = f"Failed to read trace events from DynamoDB for pipeline_run_id={pipeline_run_id}: {type(exc).__name__}"
                raise EventLogReadError(msg) from exc
            items: list[dict[str, Any]] = response.get("Items", [])
            if has_work_policy():
                nb_events += len(items)
                nb_bytes += sum(len(str(item.get("payload", "")).encode("utf-8")) for item in items)
                check_work(place=WorkPlace.TRACE_EVENTS_READ, amounts={WorkMeasure.BYTES: nb_bytes, WorkMeasure.ITEMS: nb_events})
            yield from items
            if "LastEvaluatedKey" not in response:
                return
            page_start = {"ExclusiveStartKey": response["LastEvaluatedKey"]}

    @override
    def read_events(self, pipeline_run_id: str, *, writer_id: str | None = None) -> list[TraceEvent]:
        """Read all events for a pipeline run from DynamoDB, or only those one writer wrote.

        With ``writer_id``, a row another writer wrote is passed over by its `writer_id` attribute before its payload is
        decoded.

        The events are ordered by (chain, sequence, writer_id), as every event
        log returns them, whatever order the sort keys give the rows. A row in
        the shape an earlier version wrote, without `attempt`, `lineage` or
        `path`, is refused with ``EventLogSchemaMismatchError``, never read as
        the direct mode's first attempt.

        Store-level failures (throttling, auth, network) are translated into
        ``EventLogReadError`` so best-effort callers (graph assembly) can degrade
        gracefully without catching raw botocore exceptions. Individual
        unparseable items are skipped with a warning rather than failing the read.

        The rows are decoded page by page, so the read holds the events and one
        page of rows. The work policy is asked about each page before it is
        decoded and the next one read, and ``WorkRefusedError`` is raised when it
        refuses.
        """
        events: list[TraceEvent] = []
        refused_count = 0
        first_refusal: str | None = None
        for item in self._iter_items(pipeline_run_id=pipeline_run_id):
            if writer_id is not None and item.get("writer_id") != writer_id:
                continue
            payload = item.get("payload")
            if payload is None:
                log.warning(
                    "A trace event item in DynamoDB has no payload, and was skipped",
                    fields={"pipeline_run_id": pipeline_run_id, "sort_key": item.get("SK")},
                )
                continue
            try:
                event = _any_trace_event_adapter.validate_json(payload)
            except ValidationError as exc:
                # `validate_json` reports unparseable input as a `json_invalid` entry rather than raising
                # `JSONDecodeError`, so the two cases are told apart by the error type. A payload the event
                # models refuse was stored whole, by a version whose event shape this one no longer accepts
                # — so it is counted and raised rather than skipped, which would have handed the caller a
                # silently truncated record of the run. This is the shape that persists across a rolling
                # deploy, where one image writes what another reads back.
                if (json_error := json_invalid_message(validation_error=exc)) is not None:
                    log.warning(
                        "A trace event item in DynamoDB is not valid JSON, and was skipped",
                        fields={"pipeline_run_id": pipeline_run_id, "sort_key": item.get("SK"), **error_fields(exc=exc, text=json_error)},
                    )
                    continue
                refused_count += 1
                if first_refusal is None:
                    # The refusal is written by its reasons, located by the event models' schema, never the traced
                    # values it quotes, which are the run's data.
                    refusal = format_validation_error_without_input(validation_error=exc, validated_type=_any_trace_event_adapter)
                    first_refusal = f"PK={item.get('PK')} SK={item.get('SK')}: {refusal}"
                continue
            events.append(event)

        if refused_count:
            msg = (
                f"{refused_count} trace event(s) for pipeline_run_id={pipeline_run_id} are in a shape this version "
                f"does not accept, most likely written by an earlier one; run the pipeline again to get a log in the "
                f"current shape. First refusal: {first_refusal}"
            )
            raise EventLogSchemaMismatchError(msg)

        return deduplicate_and_order_events(events=events)

    @override
    def close(self) -> None:
        """No-op: boto3 resources are reusable across calls."""

    @override
    def cleanup(self, pipeline_run_id: str) -> None:
        """Delete all events for a pipeline run, ahead of the expiry their `ttl` sets."""
        response = self._table.query(
            KeyConditionExpression=self._key_condition(pipeline_run_id),
            ProjectionExpression="PK, SK",
        )
        items: list[dict[str, Any]] = response.get("Items", [])
        while "LastEvaluatedKey" in response:
            response = self._table.query(
                KeyConditionExpression=self._key_condition(pipeline_run_id),
                ProjectionExpression="PK, SK",
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))

        if not items:
            return

        with self._table.batch_writer() as writer:
            for item in items:
                writer.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
