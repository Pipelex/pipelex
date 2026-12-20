"""What a controller makes of a value a pipe returned in another multiplicity than the pipe declares.

No check before the run holds every pipe to the multiplicity it declares: a `PipeFunc` may return another value than its
annotation says. A batch, which joins its branches' results as their pipe declares them, and a controller declaring a list over
a pipe giving one value (`one_item_list`) both refuse such a value, so the reading of the value and the refusal live here once.
"""

from typing import TYPE_CHECKING, NoReturn

from mthds.protocol.problem.registry import CoreCode

from pipelex.core.pipes.exceptions import PIPE_OUTPUT_NAME, PipeRunError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.pipe_run.exceptions import PipeRouterError
from pipelex.system.registries.class_registry_access import get_class_registry

if TYPE_CHECKING:
    from pipelex.core.stuffs.stuff import Stuff
    from pipelex.pipe_run.pipe_run_params import PipeRunParams


def is_list_of_values(*, stuff: "Stuff") -> bool:
    """Whether a stuff holds a list of values of its concept, rather than one value.

    A concept's Python class may itself be a list, `structure = "Basket"` naming a `ListContent` subclass: an instance of it is
    one value, whatever it holds, and a list of them is a plain `ListContent`. The class read is that of the concept the stuff
    carries, which a pipe may give in place of an equivalent one it declares.
    """
    if not stuff.is_list:
        return False
    structure_class = get_class_registry().get_class(name=stuff.concept.structure_class_name)
    return structure_class is None or not issubclass(structure_class, ListContent) or not isinstance(stuff.content, structure_class)


def raise_undeclared_multiplicity(*, message: str, returning_pipe_code: str, is_list_declared: bool, pipe_run_params: "PipeRunParams") -> NoReturn:
    """Refuse a value returned in another multiplicity than its pipe declares.

    Args:
        message: What the pipe declares, what it returned and what to change.
        returning_pipe_code: The pipe whose declaration its result contradicts.
        is_list_declared: Whether that pipe declares a list, in which case it returned one value, and the reverse otherwise.
        pipe_run_params: The run params of the controller that ran the pipe, still running.

    Raises:
        PipeRouterError: The refusal, a `PipeRunError` coded `pipe.output_multiplicity`, located at the returning pipe. That pipe's
            own run has ended by now, so no router below the controller's is left to locate it there, and the controller's would
            name the controller, whose declaration is not at fault.
    """
    failure = (
        PipeRunError(message=message, run_mode=pipe_run_params.run_mode, pipe_code=returning_pipe_code)
        .with_error_code(CoreCode.PIPE_OUTPUT_MULTIPLICITY)
        .with_params(
            output=PIPE_OUTPUT_NAME,
            declared="list" if is_list_declared else "single",
            produced="single" if is_list_declared else "list",
        )
    )
    raise PipeRouterError.make_located(
        failure=failure,
        run_mode=pipe_run_params.run_mode,
        pipe_code=returning_pipe_code,
        output_name=None,
        # The controller is still running, so its own code ends the stack, as it did when the returning pipe ran under it.
        pipe_stack=[*pipe_run_params.pipe_stack, returning_pipe_code],
    ) from failure
