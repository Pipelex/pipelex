"""NDJSON file-based event log implementation.

One JSON event per line, one file per attempt of each execution and per writer, organized by pipeline run:
    {traces_dir}/{pipeline_run_id}/wf_{workflow_id}__c_{chain_digest}.ndjson
    {traces_dir}/{pipeline_run_id}/wf_{workflow_id}__c_{chain_digest}__w_{writer_id}.ndjson

The chain digest is the SHA-256 of the events' chain key, their lineage followed by their own workflow and attempt
(`TraceEvent.chain_key`), as the DynamoDB backend's sort key writes it. The reader reads every file of the run's
directory.
"""

import re
import shutil
import threading
from pathlib import Path
from typing import IO

from pydantic import TypeAdapter, ValidationError
from typing_extensions import override

from pipelex import log
from pipelex.system.execution_chain import execution_chain_digest
from pipelex.system.telemetry.otel_constants import OTelLogAttr
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, has_work_policy
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input
from pipelex.tracing.event_log_protocol import EventLogProtocol, deduplicate_and_order_events
from pipelex.tracing.exceptions import EventLogSchemaMismatchError
from pipelex.tracing.trace_events import AnyTraceEvent, TraceEvent, json_invalid_message

_any_trace_event_adapter: TypeAdapter[TraceEvent] = TypeAdapter(AnyTraceEvent)

# The end of a file name `_file_name_for` writes: the chain digest, then the writer for any writer but `primary`.
_FILE_NAME_WRITER_PATTERN = re.compile(r"__c_[0-9a-f]+(?:__w_(?P<writer>.+))?\.ndjson$")


class NdjsonEventLog(EventLogProtocol):
    """Event log backed by NDJSON files on the local filesystem.

    Write path: appends one JSON line per event, flushed immediately.
    Read path: globs all .ndjson files in the run directory, parses,
    deduplicates by `TraceEvent.store_key` (chain, writer_id, type, sequence),
    and sorts by (chain, sequence, writer_id) — sequence before writer so a
    runner-side writer's events do not sort before earlier router events.

    File naming: each attempt of each execution writes its own file, named by
    its chain, so two attempts of one workflow, or a workflow that a new
    attempt dispatched again under the same name while its predecessor still
    drains, never append to one file through two handles, whose writes could
    interleave partial lines and leave the run's whole log unreadable. Events
    from writer_id="primary" land in `wf_{workflow_id}__c_{chain_digest}.ndjson`;
    events from any other writer land in
    `wf_{workflow_id}__c_{chain_digest}__w_{writer_id}.ndjson`. The file-handle
    cache key is `(pipeline_run_id, chain_key, writer_id)` so two writers
    emitting concurrently never share a stale handle.

    For multi-process / multi-host deployments, traces_dir must be a
    filesystem visible to all writer processes (NFS/EFS); use the
    DynamoDB backend for fully separated hosts.
    """

    def __init__(self, traces_dir: str | Path, writer_id: str = "primary") -> None:
        self._traces_dir = Path(traces_dir)
        self._file_handles: dict[tuple[str, str, str], IO[str]] = {}
        self._sequence: int = 0
        self._sequence_lock = threading.Lock()
        self._handles_lock = threading.Lock()
        self._writer_id = writer_id

    @property
    @override
    def writer_id(self) -> str:
        return self._writer_id

    @override
    def next_sequence(self) -> int:
        """Return the next sequence number. Shared by all emitters.

        The increment is guarded by a per-instance lock so concurrent activity
        threads sharing this backend (via ``get_or_create_activity_event_log``)
        cannot read the same value before either increments — duplicate
        sequence numbers would collide on the
        ``(chain, writer_id, type, sequence)`` dedup key and silently
        drop one event.
        """
        with self._sequence_lock:
            seq = self._sequence
            self._sequence += 1
            return seq

    @staticmethod
    def _file_name_for(*, workflow_id: str, chain_key: str, writer_id: str) -> str:
        """File name for the events one writer writes for one attempt of one execution.

        The chain is written as its digest (`execution_chain_digest`), as the
        DynamoDB sort key writes it, so the name does not grow with the
        lineage, and the same chain always names the same file, so a replayed
        attempt appends to its own. The workflow id leads the name so that a
        person reading the run directory sees whose file it is.

        Workflow ids use ``_`` as their separator and so should not contain
        ``/`` (e.g. ``ut-{uuid}_step_two-9a262f1f``). The ``replace`` below is a
        defensive guard that keeps the derived file name flat inside the run
        directory even if a ``/`` ever slips into an id.
        """
        safe_id = workflow_id.replace("/", "__")
        chain_digest = execution_chain_digest(chain_key=chain_key)
        if writer_id == "primary":
            return f"wf_{safe_id}__c_{chain_digest}.ndjson"
        return f"wf_{safe_id}__c_{chain_digest}__w_{writer_id}.ndjson"

    @staticmethod
    def _file_names_writer(*, file_name: str, writer_id: str) -> bool:
        """Whether a file of the run directory, named by `_file_name_for`, holds the events of ``writer_id``.

        The writer is read off the end of the name, after the chain digest, which is hexadecimal, so a workflow id
        holding `__w_` cannot be mistaken for it: `primary` writes the names that end with the digest.
        """
        name_match = _FILE_NAME_WRITER_PATTERN.search(file_name)
        if name_match is None:
            return False
        named_writer = name_match.group("writer")
        if named_writer is None:
            return writer_id == "primary"
        return named_writer == writer_id

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    @override
    def emit(self, event: TraceEvent) -> None:
        """Append event as a JSON line, flush immediately.

        Creates the run directory on first write. Caches file handles
        keyed by (pipeline_run_id, chain_key, writer_id) to avoid
        repeated open() calls for high-frequency events.
        """
        cache_key = (event.pipeline_run_id, event.chain_key, event.writer_id)
        handle = self._file_handles.get(cache_key)

        if handle is None:
            with self._handles_lock:
                handle = self._file_handles.get(cache_key)
                if handle is None:
                    run_dir = self._traces_dir / event.pipeline_run_id
                    run_dir.mkdir(parents=True, exist_ok=True)
                    file_name = self._file_name_for(workflow_id=event.workflow_id, chain_key=event.chain_key, writer_id=event.writer_id)
                    file_path = run_dir / file_name
                    handle = open(file_path, "a", encoding="utf-8")  # ruff: ignore[open-file-with-context-handler]
                    self._file_handles[cache_key] = handle

        handle.write(event.model_dump_json() + "\n")
        handle.flush()

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    @override
    def read_events(self, pipeline_run_id: str, *, writer_id: str | None = None) -> list[TraceEvent]:
        """Read all events for a pipeline run from NDJSON files, or only those one writer wrote.

        With ``writer_id``, only that writer's files are opened (`_file_names_writer`), so another writer's lines are
        never decoded.

        Deduplicates by `TraceEvent.store_key` (chain, writer_id, type,
        sequence) to handle Temporal replay re-emission, while keeping the
        events of every attempt. Sorts by (chain, sequence, writer_id) for
        deterministic ordering.
        Corrupt lines (truncated JSON from crash-mid-write) are skipped with
        a warning log.

        A line that parses as JSON but is refused by the event models is not corrupt — it was written
        whole, by a version whose event shape this one no longer accepts — so it raises
        :class:`EventLogSchemaMismatchError` rather than being skipped. Skipping those returned an old
        run's log as an empty list, which every caller read as a run that simply recorded nothing.
        """
        run_dir = self._traces_dir / pipeline_run_id
        if not run_dir.is_dir():
            return []

        ndjson_files = sorted(run_dir.glob("*.ndjson"))
        if writer_id is not None:
            ndjson_files = [ndjson_path for ndjson_path in ndjson_files if self._file_names_writer(file_name=ndjson_path.name, writer_id=writer_id)]

        if has_work_policy():
            nb_bytes = sum(ndjson_path.stat().st_size for ndjson_path in ndjson_files)
            check_work(place=WorkPlace.TRACE_EVENTS_READ, amounts={WorkMeasure.BYTES: nb_bytes})

        events: list[TraceEvent] = []
        refused_count = 0
        first_refusal: str | None = None

        for ndjson_path in ndjson_files:
            with open(ndjson_path, encoding="utf-8") as fhandle:
                for line_number, raw_line in enumerate(fhandle, start=1):
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    try:
                        event = _any_trace_event_adapter.validate_json(stripped)
                    except ValidationError as validation_error:
                        # `validate_json` reports unparseable input as a `json_invalid` entry rather than
                        # raising `JSONDecodeError`, so the two cases are told apart by the error type and
                        # not by the exception class: a line that is not JSON is the half-written record of
                        # a crash mid-write and is skipped, while one that parses and is then refused was
                        # written whole by a version whose event shape this one no longer accepts. The refusal
                        # names fields rather than quoting them: it travels into the run's assembly errors, and
                        # the pydantic error's own text quotes the traced values it refused.
                        if (json_error := json_invalid_message(validation_error=validation_error)) is not None:
                            # The parse error's own message, never the exception's text, which quotes the line.
                            log.warning(
                                "A corrupt line of a trace event log, not valid JSON, was skipped",
                                fields={
                                    OTelLogAttr.FILE_PATH: str(ndjson_path),
                                    "line_number": line_number,
                                    **error_fields(exc=validation_error, text=json_error),
                                },
                            )
                            continue
                        refused_count += 1
                        if first_refusal is None:
                            first_refusal = (
                                f"{ndjson_path}:{line_number} — "
                                f"{format_validation_error_without_input(validation_error=validation_error, validated_type=_any_trace_event_adapter)}"
                            )
                        continue

                    events.append(event)

        if refused_count:
            msg = (
                f"{refused_count} trace event(s) for pipeline_run_id={pipeline_run_id} are in a shape this version "
                f"does not accept, most likely written by an earlier one; run the pipeline again to get a log in the "
                f"current shape. First refusal: {first_refusal}"
            )
            raise EventLogSchemaMismatchError(msg)

        # TODO: causal ordering — sorting by (chain, sequence) puts a dispatching attempt's events
        # before those of the workflows it dispatched, whose chains continue its own, but orders
        # sibling workflows by their names, not by execution order. In parent/child workflow
        # topologies this can cause incorrect producer map overwrites in GraphSpecAssembler.
        # Consider timestamp-based or topology-aware ordering.
        return deduplicate_and_order_events(events=events)

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    @override
    def cleanup(self, pipeline_run_id: str) -> None:
        """Close cached file handles and remove the run directory."""
        keys_to_remove = [key for key in self._file_handles if key[0] == pipeline_run_id]
        for cache_key in keys_to_remove:
            self._file_handles[cache_key].close()
            del self._file_handles[cache_key]

        run_dir = self._traces_dir / pipeline_run_id
        if run_dir.is_dir():
            shutil.rmtree(run_dir)

    @override
    def close(self) -> None:
        """Close all cached file handles."""
        for handle in self._file_handles.values():
            handle.close()
        self._file_handles.clear()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # ruff: ignore[blind-except, try-except-pass]
            # Safety net during interpreter shutdown — logging may not be available
            pass
