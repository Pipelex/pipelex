"""What a controller makes of a value a pipe returned in another multiplicity than the pipe declares, or is asked for.

No check before the run holds every pipe to the multiplicity it declares: a `PipeFunc` may return another value than its
annotation says. A batch, which joins its branches' results as their pipe declares them, and a controller declaring a list over
a pipe giving one value (`one_item_list`) both refuse such a value, so the reading of the value and the refusal live here once.

Nor does one hold a pipe to the multiplicity it is asked for, by a step's `nb_output` or `multiple_output` or by the run's own
`output_multiplicity`. A `PipeLLM` honours the request, and a pipe that cannot choose how many outputs it gives ignores it, while
what reads the step's result was checked against the request (`SubPipe.result_spec`). So the step asking for it and the controller
passing it on both compare what came back with the request (`refuse_unhonoured_request`).
"""

from typing import TYPE_CHECKING, NoReturn

from mthds.protocol.problem.registry import CoreCode

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.exceptions import PIPE_OUTPUT_NAME, PipeRunError
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity, is_multiple_multiplicity
from pipelex.core.stuffs.list_content import ListContent
from pipelex.pipe_run.exceptions import PipeRouterError
from pipelex.system.registries.class_registry_access import get_class_registry

if TYPE_CHECKING:
    from pipelex.core.memory.working_memory import WorkingMemory
    from pipelex.core.stuffs.stuff import Stuff
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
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


def raise_undeclared_multiplicity(
    *, message: str, returning_pipe_code: str, is_list_declared: bool, pipe_run_params: "PipeRunParams", is_returning_pipe_running: bool = False
) -> NoReturn:
    """Refuse a value returned in another multiplicity than its pipe declares.

    Args:
        message: What the pipe declares, what it returned and what to change.
        returning_pipe_code: The pipe whose declaration its result contradicts.
        is_list_declared: Whether that pipe declares a list, or is asked for one, in which case it returned one value, and the
            reverse otherwise.
        pipe_run_params: The run params of the controller that ran the pipe, still running.
        is_returning_pipe_running: Whether the pipe at fault is that controller itself.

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
    # The controller is still running, so its own code ends the stack, as it did when the returning pipe ran under it.
    pipe_stack = list(pipe_run_params.pipe_stack)
    if not is_returning_pipe_running:
        pipe_stack.append(returning_pipe_code)
    raise PipeRouterError.make_located(
        failure=failure,
        run_mode=pipe_run_params.run_mode,
        pipe_code=returning_pipe_code,
        output_name=None,
        pipe_stack=pipe_stack,
    ) from failure


def refuse_unhonoured_request(
    *,
    asked_multiplicity: VariableMultiplicity | None,
    asked_pipe: "PipeAbstract",
    giving_pipe: "PipeAbstract | None",
    working_memory: "WorkingMemory",
    pipe_run_params: "PipeRunParams",
) -> None:
    """Refuse a list where one value is asked for, or one value where several are.

    Only a list and one value are told apart, never a number of items: a model may give fewer or more than it is asked for, and a
    skipped pipe asked for several gives an empty list. An absent result gives nothing to compare, and one `Anything` or `Dynamic`
    may be a list, so a pipe declaring one and asked for a single output may return either.

    Args:
        asked_multiplicity: What is asked for, None when nothing is, the result then being held to no request.
        asked_pipe: The pipe the request is made of.
        giving_pipe: The pipe the request reached, which gives the result and is named by the refusal: `asked_pipe` itself seen
            from the step running it, or the pipe a controller passed its own request on to. None when `asked_pipe` is the
            controller comparing its own result and passed the request on to no pipe.
        working_memory: The memory the run left, its result the main stuff.
        pipe_run_params: The run params of the controller comparing, still running.

    Raises:
        PipeRouterError: The refusal, coded `pipe.output_multiplicity`.
    """
    if asked_multiplicity is None:
        return
    is_list_asked = is_multiple_multiplicity(multiplicity=asked_multiplicity)
    asked_output = asked_pipe.output
    if not is_list_asked and not asked_output.is_multiple() and asked_output.concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}:
        return
    given_stuff = working_memory.get_optional_main_stuff()
    if given_stuff is None or is_list_of_values(stuff=given_stuff) == is_list_asked:
        return
    raise_unhonoured_request(asked_multiplicity=asked_multiplicity, asked_pipe=asked_pipe, giving_pipe=giving_pipe, pipe_run_params=pipe_run_params)


def raise_unhonoured_request(
    *,
    asked_multiplicity: VariableMultiplicity,
    asked_pipe: "PipeAbstract",
    giving_pipe: "PipeAbstract | None",
    pipe_run_params: "PipeRunParams",
) -> NoReturn:
    """Refuse a result whose multiplicity is not the one asked for, the arguments being those of `refuse_unhonoured_request`."""
    is_list_asked = is_multiple_multiplicity(multiplicity=asked_multiplicity)
    asked_label: str
    if not is_list_asked:
        asked_label = "a single output"
    elif isinstance(asked_multiplicity, bool):
        asked_label = "several outputs"
    else:
        asked_label = f"{asked_multiplicity} outputs"
    given_label = "a single value" if is_list_asked else "a list"
    finding: str
    if giving_pipe is None:
        finding = f"Pipe '{asked_pipe.code}' is asked for {asked_label}, but its last step does not take the request, and gave {given_label}."
    elif giving_pipe.pipe_ref == asked_pipe.pipe_ref:
        finding = f"Pipe '{giving_pipe.code}' is asked for {asked_label}, but gave {given_label}."
    else:
        finding = f"Pipe '{giving_pipe.code}', which gives the result of '{asked_pipe.code}', is asked for {asked_label}, but gave {given_label}."
    msg = (
        f"{finding} Remove `nb_output` or `multiple_output` from the step asking for it, or `output_multiplicity` from the run, "
        "or have the result given by a pipe that honours it, such as a PipeLLM."
    )
    raise_undeclared_multiplicity(
        message=msg,
        returning_pipe_code=giving_pipe.code if giving_pipe is not None else asked_pipe.code,
        is_list_declared=is_list_asked,
        pipe_run_params=pipe_run_params,
        is_returning_pipe_running=giving_pipe is None,
    )
