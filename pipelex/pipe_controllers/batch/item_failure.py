"""What a batch makes of an item whose result is absent because of a failure tolerated further down.

A list has no way to say that one of its items failed, so a batch refuses a pipe declared `??` before any run
(`batch_contract.tolerant_result_refusal`). A batched pipe declared `X?` may still contain a step declared `X??`: when that step
fails, the item's own result may be absent, and the chain of absences behind it starts with the failure. The batch then fails with
that failure's problem rather than give a shorter list that hides it.

Only a failure of the item counts. A value every item reads may be absent because of a failure tolerated before the batch started,
which the run already went past: the items skipped for it are left out as for any other absence.
"""

from typing import TYPE_CHECKING, Any

from pipelex.core.memory.absence import AbsenceRecord
from pipelex.pipe_controllers.exceptions import BatchedItemFailureError
from pipelex.pipe_run.exceptions import PipeRouterError

if TYPE_CHECKING:
    from pipelex.core.memory.working_memory import WorkingMemory
    from pipelex.pipe_run.pipe_run_params import PipeRunParams


def tolerated_failures_in(*, working_memory: "WorkingMemory") -> list[dict[str, Any]]:
    """The tolerated failures that the absences of a working memory start with, each as its absence document.

    As documents, so that they compare by value with those of a branch, whose memory may have been written out and read back.
    """
    origins = [record.origin() for record in working_memory.absences.values()]
    return [origin.as_document() for origin in origins if origin.problem is not None]


def refuse_tolerated_item_failure(
    *,
    absence: AbsenceRecord,
    failures_before_batch: list[dict[str, Any]],
    batched_pipe_code: str,
    item_number: int,
    list_label: str,
    pipe_run_params: "PipeRunParams",
) -> None:
    """Fail the batch when an item's absent result starts with a failure that happened while the item ran.

    Args:
        absence: The recorded absence of the item's result.
        failures_before_batch: The failures tolerated before the batch started (`tolerated_failures_in`).
        batched_pipe_code: The pipe the batch runs on each item.
        item_number: The item's place in the list, from 1.
        list_label: The list, named as its author wrote it.
        pipe_run_params: The run params of the batch, still running.

    Raises:
        PipeRouterError: The item's failure, located at the pipe that failed.
    """
    origin = absence.origin()
    if origin.problem is None or origin.as_document() in failures_before_batch:
        return
    failure = BatchedItemFailureError(
        f"Item {item_number} of '{list_label}' gave no result because a pipe it ran failed: {origin.reason}",
        problem=origin.problem,
    )
    location = origin.problem.location
    failed_pipe_code = location.pipe if location is not None and location.pipe is not None else batched_pipe_code
    failed_pipe_path = location.path if location is not None and location.path else [*pipe_run_params.pipe_stack, failed_pipe_code]
    raise PipeRouterError.make_located(
        failure=failure,
        run_mode=pipe_run_params.run_mode,
        pipe_code=failed_pipe_code,
        output_name=None,
        pipe_stack=failed_pipe_path,
    ) from failure
