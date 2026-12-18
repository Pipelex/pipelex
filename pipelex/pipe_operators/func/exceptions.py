from typing import Any

from mthds.protocol.problem.models import ProblemLocation
from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.errors.error_code_declaration import ErrorCodeSet, InheritsCause
from pipelex.errors.problem import make_location


class PipeFuncTransportError(PipelexError):
    """A PipeFunc could not be packaged for, or rebound from, out-of-process execution.

    Raised while building the transport request (e.g. no crate is available for the current library,
    so the customer sources cannot travel) or while rehydrating the transported response: the library was not
    loaded the way out-of-process execution needs, which is the deployment's to fix.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED


class PipeFuncExecutionError(PipelexError):
    """A transported PipeFunc failed to run to a usable result out-of-process.

    Raised by the ``direct`` executor's transported run (the code a sandbox box runs internally) when
    rehydration yields no working memory or the function exceeds its (plan-dependent) timeout — as
    opposed to the customer function itself raising, which propagates untouched. It takes its cause's code,
    else ``runtime.unexpected``; the timeout's raise site chooses ``pipe.function_timed_out``.
    """

    error_code = InheritsCause(fallback=CoreCode.RUNTIME_UNEXPECTED, others=(CoreCode.PIPE_FUNCTION_TIMED_OUT,))


class PipeFuncRaisedError(PipelexError):
    """The function a PipeFunc step calls raised.

    Raised by the in-process executor from whatever the function's own code raised, so that the step tells a failure
    of its function from a failure of the seam that runs it: it is ``pipe.function_raised`` whatever the function
    raised, a coded Pipelex error included, which rides as its cause. Its message names the class of the function's
    exception and never its text, which is the function's own and can quote the run's inputs or whatever the process
    holds: a message reaches the operator's diagnostics and the logs, and the code declares no parameter for it.
    """

    error_code = CoreCode.PIPE_FUNCTION_RAISED


class PipeFuncFunctionError(PipelexError):
    """A `PipeFunc`'s `function_name` names no function the step may call.

    Raised when the module the import path names is not found, when the function is not a top-level `def` or
    `async def` of that module carrying the `@pipe_func()` marker, or, once the module is imported, when the function
    does not follow the calling convention. The message names the step and the function, and describes the
    caller's own method.
    """

    error_code = CoreCode.METHOD_FUNCTION_INVALID


class PipeFuncInputFileError(PipelexError):
    """A file of the inputs a `PipeFunc` step declares could not be handed to its function.

    Every file of the declared inputs is read before the function runs, so this fails the call before it, and before a
    sandbox is provisioned for it: ``input.file_unreadable`` by default, ``input.reference_not_found`` for a file that does
    not exist, ``input.url_unreachable`` for a URL that did not answer, which a retry may get past, and ``input.too_large``
    for a file past the most bytes one file may hold, or one that takes the files of the call past what they may hold
    together. A URL the run may not read keeps its own security error.

    It names the step's input, and the path down to the file as its location's field, such as ``cases[0].attachment``. The
    message names that path and never the URL, the file's path on the host or the file's content.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.INPUT_FILE_UNREADABLE,
        others=(CoreCode.INPUT_REFERENCE_NOT_FOUND, CoreCode.INPUT_URL_UNREACHABLE, CoreCode.INPUT_TOO_LARGE),
    )

    def __init__(
        self,
        message: str,
        *,
        input_name: str,
        field: str,
        file_type: str,
        reason: str | None = None,
        host: str | None = None,
        limit: int | None = None,
        size: int | None = None,
    ):
        super().__init__(message)
        # The step's input holding the file, and the path from it down to the file, the input included.
        self.input_name = input_name
        self.field = field
        # The kind of file the content is: an image, a document or an audio.
        self.file_type = file_type
        # Why the file could not be read, and the host of the URL that did not answer, when the code declares them.
        self.reason = reason
        self.host = host
        # The bytes allowed and the bytes reached, for a file or a call past its limit.
        self.limit = limit
        self.size = size

    @override
    def problem_params(self) -> dict[str, Any]:
        facts: dict[str, Any] = {
            "input": self.input_name,
            "file_type": self.file_type,
            "reason": self.reason,
            "host": self.host,
            "limit": self.limit,
            "size": self.size,
        }
        params = {name: value for name, value in facts.items() if value is not None}
        if self.limit is not None:
            params["unit"] = InputTooLargeUnit.BYTES
        return params

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_name, field=self.field)


class PipeFuncReturnedFileError(PipelexError):
    """A file a `PipeFunc`'s function returned was refused, so the step produced no output.

    `pipe.output_invalid`: the function returned a document, an image or an audio whose address is neither the unchanged
    address of a file the step received in its declared inputs, nor a file the function wrote where its working memory said
    (`WorkingMemory.new_file_path`), nor a web address; or a file it wrote is too large, is of no type a function may
    return, holds macros, carries a name holding a path, or has a name whose extension disagrees with its bytes. `fields`
    names each refused field of the output by its dotted path, `url` when the output is the file and `report.url` for a
    file the output holds in its `report` field. The message names those paths, the sizes and the limits, and never an
    address or a path of the host.
    """

    error_code = CoreCode.PIPE_OUTPUT_INVALID

    def __init__(self, message: str, *, pipe_code: str, output_concept: str, fields: list[str]):
        self.pipe_code = pipe_code
        self.output_concept = output_concept
        self.fields = fields
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code, "output_concept": self.output_concept, "fields": self.fields}


class ReturnedFileTypeError(PipelexError):
    """The bytes of a returned file are in no format a function may return, or hold macros: `reason` says which.

    Internal to the judgment of a returned file's type: its one caller turns it into a `PipeFuncReturnedFileError`, which
    names the field holding the file, so it reaches no reader unless that translation is missing, a bug of ours.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)
