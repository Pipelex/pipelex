"""What a batch makes of the items that end with no result: a gap in their slot, a failure of the batch, or its early stop.

A batch whose pipe gives one value keeps one slot per item. An item that ends with an absence leaves a gap in its slot, and the batch
finds out whether the item failed by comparing that absence with those its run was given, which is all it has to know (spec:
mthds-format.md, "Items That Fail"):

- the item failed when its chain of absences starts with a tolerated failure that its run was not given;
- it is an ordinary gap of its own when its chain starts with any other absence that its run was not given;
- it counts neither way when its run was given the absence, as the absence of its item or of another value its pipe reads.

A batch in which an item failed and none succeeded fails, with the first failure in the order of the list. A failure whose code says
that what the items draw on is spent stops the batch: no other item starts, the running ones finish, and each item never started leaves
a gap of its own kind.

The rules read the results in the order of the list and never the order in which the items ended, except that which items had started
when a batch stops depends, by nature, on it.
"""

from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from mthds.protocol.problem.tolerance import is_batch_stopping_code

from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.errors.registry.pipelex_codes import PIPELEX_ERROR_ENTRIES
from pipelex.pipe_run.missing_item_failure import raise_missing_item_failure

if TYPE_CHECKING:
    from pipelex.pipe_run.pipe_run_params import PipeRunParams


class ItemEnd(StrEnum):
    """How one item of a batch ended, for the rule on a batch whose every item failed."""

    SUCCEEDED = "succeeded"
    """It gave a value, or had nothing to give for a reason of its own."""

    FAILED = "failed"
    """A pipe of its run failed, and an output declared `??` tolerated the failure."""

    GIVEN_ABSENCE = "given_absence"
    """It has no result because its item, or another value its pipe reads, was absent already."""

    NOT_STARTED = "not_started"
    """The batch stopped before it."""


def given_absence_documents(*, absences: Iterable[AbsenceRecord]) -> list[dict[str, Any]]:
    """The absences an item's run is given, as documents, so that they compare by value with those of a run whose memory was written
    out and read back.
    """
    return [absence.as_document() for absence in absences]


def item_end_of_absence(*, absence: AbsenceRecord, given_absences: Sequence[dict[str, Any]]) -> ItemEnd:
    """How an item that gave no result ended.

    Args:
        absence: The absence the item's run ended with.
        given_absences: The absences the run was given (`given_absence_documents`).
    """
    chain = absence.provenance_chain()
    if given_absences and any(record.as_document() in given_absences for record in chain):
        return ItemEnd.GIVEN_ABSENCE
    return ItemEnd.SUCCEEDED if chain[-1].problem is None else ItemEnd.FAILED


def is_failure_stopping_batch(*, absence: AbsenceRecord) -> bool:
    """Whether the failure an item ended with says that what the items draw on is spent, so that no other item should start."""
    problem = absence.origin().problem
    return problem is not None and is_batch_stopping_code(problem.code, PIPELEX_ERROR_ENTRIES)


def fail_batch_without_success(
    *,
    results: Sequence[Stuff | AbsenceRecord | None],
    ends: Sequence[ItemEnd],
    batched_pipe_code: str,
    list_label: str,
    pipe_run_params: "PipeRunParams",
) -> None:
    """Fail the batch when at least one item failed and none succeeded.

    Args:
        results: What each item ended with, in the order of the list, `None` for one never started.
        ends: How each item ended, in the same order.
        batched_pipe_code: The pipe the batch runs on each item.
        list_label: The list, named as its author wrote it.
        pipe_run_params: The run params of the batch, still running.

    Raises:
        PipeRouterError: The problem of the first item that failed, in the order of the list, located at the pipe that failed.
    """
    if ItemEnd.SUCCEEDED in ends or ItemEnd.FAILED not in ends:
        return
    first_failed_index = ends.index(ItemEnd.FAILED)
    first_failure = results[first_failed_index]
    if isinstance(first_failure, AbsenceRecord):
        raise_missing_item_failure(
            absence=first_failure,
            preamble=f"No item of '{list_label}' gave a result, and item {first_failed_index + 1} is the first whose run failed",
            giving_pipe_code=batched_pipe_code,
            pipe_run_params=pipe_run_params,
        )


def make_gaps(
    *, results: Sequence[Stuff | AbsenceRecord | None], ends: Sequence[ItemEnd], list_name: str, batched_pipe_code: str
) -> dict[int, GapContent]:
    """The gap of each slot whose item gave no result, by the slot's index.

    Args:
        results: What each item ended with, in the order of the list, `None` for one never started.
        ends: How each item ended, in the same order.
        list_name: The name the batch stores its list under, which each gap names as its variable.
        batched_pipe_code: The pipe the batch runs on each item, which each gap names as its producer.
    """
    gaps: dict[int, GapContent] = {}
    not_attempted: GapContent | None = None
    for slot_index, result in enumerate(results):
        if isinstance(result, AbsenceRecord):
            gaps[slot_index] = GapContent(record=result.model_copy(update={"variable_name": list_name, "producing_pipe": batched_pipe_code}))
        elif result is None:
            if not_attempted is None:
                not_attempted = GapContent(
                    record=AbsenceRecord(
                        variable_name=list_name,
                        kind=AbsenceKind.NOT_ATTEMPTED,
                        reason=_not_attempted_reason(results=results, ends=ends),
                        producing_pipe=batched_pipe_code,
                    )
                )
            gaps[slot_index] = not_attempted
    return gaps


def _not_attempted_reason(*, results: Sequence[Stuff | AbsenceRecord | None], ends: Sequence[ItemEnd]) -> str:
    """Why the items left were never started: the first failure, in the order of the list, that stops the batch."""
    for slot_index, (result, end) in enumerate(zip(results, ends, strict=True)):
        if end is ItemEnd.FAILED and isinstance(result, AbsenceRecord) and is_failure_stopping_batch(absence=result):
            return f"This item was not started, because item {slot_index + 1} of the list failed: {result.origin().reason}"
    return "This item was not started, because the batch stopped before it."
