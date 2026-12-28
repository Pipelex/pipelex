from typing import Any, ClassVar

from mthds.protocol.problem.models import ProblemLocation
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration
from pipelex.errors.problem import PipelexProblem, make_location
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode


class PipeControllerError(PipelexError):
    """Base of the errors of the pipe controllers."""

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class PipeBatchTooWideError(PipeControllerError):
    """A ``PipeBatch`` whose items would write more into its run's durable history than the history has room for.

    A durable runtime keeps a history per run, which its engine bounds in bytes and in events, and every branch of a
    batch writes into its parent's history. A durable router raises this error from
    ``PipeRouterProtocol.check_batch_fits``, before the batch's first branch starts, when its estimate of what the whole
    batch would write passes the room left; or from its own dispatch, during the fan-out, when the branches already
    started turn out larger than the first one promised and the history comes too close to its limit to start another.
    The two shapes differ only by ``started_item_count``: ``None`` for a batch refused before any item started, the
    number of items started for a batch stopped on its way, whose message then says how many started and speaks of
    the items left.

    The error builds its own message from the figures it is given, so a refusal reads the same whichever backend
    raises it, and its problem is ``input.too_large``: the batched list is the step's input, and the remedy is a
    shorter list. The problem names the list as its ``input``, the item count as its ``size`` and the largest item count
    that fits as its ``limit``; the bytes and the events are the operator's, in the message. A count of items is none of
    the units the code's ``unit`` takes, ``bytes``, ``cells`` and ``seconds``, so the problem withholds ``unit``, and its
    sentences name the counts without one (``pipelex.errors.problem``). When not even one item fits, no shorter list
    would run: the problem withholds ``limit`` too, and the message and the advice ask for smaller items.
    """

    error_code = CoreCode.INPUT_TOO_LARGE

    def __init__(
        self,
        *,
        pipe_code: str,
        input_list_label: str,
        item_count: int,
        estimated_bytes: int,
        estimated_events: int,
        bytes_left: int,
        events_left: int,
        max_fitting_item_count: int,
        started_item_count: int | None = None,
    ):
        """Build the refusal from the backend's figures; every argument is keyword-only.

        Args:
            pipe_code: The code of the ``PipeBatch`` refused or stopped.
            input_list_label: The list the batch runs over, named as its author wrote it (``BatchParams.input_list_label``).
            item_count: How many items the list holds.
            estimated_bytes: The bytes the batch's items would write into the run's history: all of them, estimated
                from the first branch, when the batch is refused; those not yet started, at the rate the started ones
                wrote, when it is stopped.
            estimated_events: The events those same items would add to the run's history, estimated the same way.
            bytes_left: The bytes the run's history had left for those items when the backend decided, after any
                reserve the backend keeps.
            events_left: The events the run's history had left for those items when the backend decided, after its
                reserve.
            max_fitting_item_count: The largest item count of this list the backend estimates would fit in one batch
                of this run, in bytes and in events.
            started_item_count: ``None`` when the batch is refused before any of its items started; the number of items
                already started when the backend stops the batch during its fan-out.
        """
        self.pipe_code = pipe_code
        self.input_list_label = input_list_label
        self.item_count = item_count
        self.estimated_bytes = estimated_bytes
        self.estimated_events = estimated_events
        self.bytes_left = bytes_left
        self.events_left = events_left
        self.max_fitting_item_count = max_fitting_item_count
        self.started_item_count = started_item_count
        super().__init__(self._compose_message())
        self.user_action = UserAction(kind=UserActionKind.CHANGE_INPUT, detail=self._compose_advice())

    @property
    def fits_no_item(self) -> bool:
        """Whether not even one item fits, so that no shorter list would run and only smaller items would."""
        return self.max_fitting_item_count <= 0

    @property
    def is_stopped(self) -> bool:
        """Whether the batch was stopped after some of its items started, rather than refused before the first."""
        return self.started_item_count is not None

    def _compose_message(self) -> str:
        label = self.input_list_label
        footprint = (
            f"about {self.estimated_bytes:,} bytes and {self.estimated_events:,} events into the run's history, "
            f"which has {self.bytes_left:,} bytes and {self.events_left:,} events left for them"
        )
        if self.started_item_count is None:
            outcome = (
                f"PipeBatch '{self.pipe_code}' was refused before any of its {self.item_count:,} items of '{label}' started: "
                f"they would write {footprint}."
            )
        else:
            items_left = self.item_count - self.started_item_count
            outcome = (
                f"PipeBatch '{self.pipe_code}' was stopped after {self.started_item_count:,} of its {self.item_count:,} items "
                f"of '{label}' started: the {items_left:,} items left would write {footprint}."
            )
        if self.fits_no_item:
            return f"{outcome} Not even one item fits, so make each item, and what the branch pipe reads besides it, smaller."
        return f"{outcome} At most {self.max_fitting_item_count:,} items fit, so batch over a shorter list."

    def _compose_advice(self) -> str:
        if self.fits_no_item:
            return f"Make each item of the list '{self.input_list_label}', and what the branch pipe reads besides it, smaller."
        return (
            f"Split the list '{self.input_list_label}' into lists of at most {self.max_fitting_item_count:,} items, "
            "each batched by a run of its own, or batch over fewer items."
        )

    @override
    def problem_params(self) -> dict[str, Any]:
        if self.fits_no_item:
            # No item count fits, so there is no count a shorter list could stay under: the problem withholds `limit`, and
            # the code's sentence for a withheld limit says the input is past what the step accepts.
            return {"input": self.input_list_label, "size": self.item_count}
        return {"input": self.input_list_label, "limit": self.max_fitting_item_count, "size": self.item_count}

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_list_label)


class BatchedItemFailureError(PipeControllerError):
    """The failure of a batched item that a pipe run for that item had tolerated, raised again so that it fails the batch.

    A batched pipe declared ``X?`` may contain a step declared ``X??``, whose tolerated failure leaves the item's result
    absent. A list cannot show that one of its items failed, so the batch fails with that failure rather than leave the item out
    as it leaves out an ordinary absence.

    It stands for the failure the absence recorded: it carries the recorded problem, and its own class's code is never the one
    reported (``PipelexError.recovered_problem``).
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED

    def __init__(self, message: str, *, problem: PipelexProblem):
        super().__init__(message)
        self.problem = problem

    @override
    def recovered_problem(self) -> PipelexProblem | None:
        return self.problem


class NeededInputsWalkBudgetError(PipeControllerError):
    """Finding what the pipes of a method need would take more steps than the runtime's budget for one method.

    A controller's needed inputs are found by walking the pipes it calls, each walked once for each set of pipes its walk
    stops at (`pipelex.pipe_controllers.controller_walk_memo`). Pipes that call each other back in many ways are walked for a
    number of such sets that multiplies with each of them, so the walks count their steps against
    `[interpreter.method_limits] max_needed_inputs_walk_steps` and refuse the method past it. The count never depends on a run's
    inputs, and all the walks of one loaded library share it, so a method is refused when its library is validated, before
    any run. A run whose libraries were loaded without a validation, such as a worker's, holds the same bound. It is the
    runtime's limit, so the refusal carries `pipelex.deployment.needed_inputs_walk_budget_exceeded`.

    Attributes:
        budget: The most steps this runtime takes to find what the pipes of one method need.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_NEEDED_INPUTS_WALK_BUDGET_EXCEEDED

    def __init__(self, *, budget: int):
        self.budget = budget
        super().__init__(
            f"Finding the inputs the pipes of this method need would take more than {budget:,} steps, the most this runtime takes for one "
            "method. A loop of pipes multiplies the steps by its length and by the pipes calling back into it: make the loop shorter, or have "
            "fewer pipes call back into it."
        )

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"budget": self.budget}
