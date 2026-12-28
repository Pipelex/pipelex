"""What becomes of the gaps of a list whose reader can no longer see that an item is missing.

A list keeps a gap in the place of each missing item, with the reason (`pipelex.core.stuffs.gap_content`). Where a list is given as
`X[]`, or feeds a field of the structure a `PipeParallel` assembles, whoever receives it sees the items that exist and nothing more
(spec: mthds-format.md, "Lists With Gaps"). An ordinary gap says that there was nothing to give, so it is left out. A gap due to a
failure is never left out: the pipe giving the list fails with the problem of the first one, whichever step tolerated it, and an output
declared `??` further up may tolerate it again.
"""

from typing import TYPE_CHECKING, Any, NoReturn

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.pipe_run.exceptions import MissingItemFailureError, PipeRouterError

if TYPE_CHECKING:
    from pipelex.core.memory.absence import AbsenceRecord
    from pipelex.core.stuffs.list_content import ListContent
    from pipelex.pipe_run.pipe_run_params import PipeRunParams


def raise_missing_item_failure(*, absence: "AbsenceRecord", preamble: str, giving_pipe_code: str, pipe_run_params: "PipeRunParams") -> NoReturn:
    """Fail with the problem of the failure an absence starts with.

    Args:
        absence: An absence whose chain starts with a tolerated failure.
        preamble: What went wrong, as the message begins, before the failure's own reason.
        giving_pipe_code: The pipe that the item came from, named when the failure names none.
        pipe_run_params: The run params of the pipe that fails, still running.

    Raises:
        PipeRouterError: The failure, located at the pipe that failed.
    """
    origin = absence.origin()
    if origin.problem is None:
        msg = f"The absence of '{absence.variable_name}' starts with no failure, so there is none to raise"
        raise PipelexUnexpectedError(msg)
    failure = MissingItemFailureError(f"{preamble}: {origin.reason}", problem=origin.problem)
    location = origin.problem.location
    failed_pipe_code = location.pipe if location is not None and location.pipe is not None else giving_pipe_code
    failed_pipe_path = location.path if location is not None and location.path else [*pipe_run_params.pipe_stack, failed_pipe_code]
    raise PipeRouterError.make_located(
        failure=failure,
        run_mode=pipe_run_params.run_mode,
        pipe_code=failed_pipe_code,
        output_name=None,
        pipe_stack=failed_pipe_path,
    ) from failure


def leave_gaps_out(*, content: "ListContent[Any]", list_label: str, giving_pipe_code: str, pipe_run_params: "PipeRunParams") -> "ListContent[Any]":
    """The list as a reader that cannot see its gaps is given it: without them, when none is due to a failure.

    Args:
        content: The list, which is left as it is.
        list_label: How a message names the list, e.g. "the output of pipe 'make_catalogue'".
        giving_pipe_code: The pipe giving the list.
        pipe_run_params: The run params of that pipe, still running.

    Raises:
        PipeRouterError: The problem of the first gap, in the order of the list, that is due to a failure.
    """
    for slot_index, gap in enumerate(content.items):
        if isinstance(gap, GapContent) and gap.is_due_to_failure:
            raise_missing_item_failure(
                absence=gap.record,
                preamble=f"Item {slot_index + 1} of {list_label} is missing because a pipe failed, and the list is given without its missing items",
                giving_pipe_code=giving_pipe_code,
                pipe_run_params=pipe_run_params,
            )
    return content.without_gaps()
