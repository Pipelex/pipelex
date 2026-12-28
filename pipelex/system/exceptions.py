from typing import Any, ClassVar

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError, PipelexUnexpectedError
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode


class ToolError(PipelexError):
    """The base of the errors raised by Pipelex's own tools; never raised directly."""

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class JobMetadataError(PipelexUnexpectedError):
    """A worker was called without the job metadata every call carries: a fault of ours."""

    error_code = CoreCode.RUNTIME_UNEXPECTED


class InvocationPathError(PipelexUnexpectedError):
    """Raised when an invocation's path cannot be derived: a controller dispatched a pipe without naming its segment.

    Every controller names the place of each pipe it runs before it runs it, so this is a fault of the runtime, never
    of the method.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class NestedKeyConflictError(ToolError):
    """Raised when attempting to create nested keys under a non-dict value.

    Reached when a method's extra prompt parameters name a dotted key under a value that cannot hold one, so the
    method's prompt cannot be rendered.
    """

    error_code = CoreCode.PIPE_TEMPLATE_RENDER_FAILED


class EnvVarNotFoundError(ToolError):
    """A required environment variable is not set: fixed by an operator setting it, not by the caller."""

    error_code = PipelexErrorCode.CONFIG_VARIABLE_MISSING


class MissingDependencyError(PipelexError):
    """Raised when a required dependency is not installed: an optional extra the operator installs."""

    error_code = PipelexErrorCode.CONFIG_DEPENDENCY_MISSING

    def __init__(self, dependency_name: str, extra_name: str, message: str | None = None):
        self.dependency_name = dependency_name
        self.extra_name = extra_name
        error_msg = f"Required dependency '{dependency_name}' is not installed."
        if message:
            error_msg += f" {message}"
        error_msg += f" Please install it with 'uv pip install \"pipelex[{extra_name}]\"'."
        super().__init__(error_msg)


class CredentialsError(PipelexError):
    """The base of the errors about a missing or refused credential; never raised directly."""

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class ConfigValidationError(PipelexError):
    """A configuration value this process refuses: the operator's configuration.

    It logs nothing when it is created: whoever handles it reports it, once. A load that recovers from it, by carrying a
    stale file forward through the migration ledger, has nothing to report but the warning it parks.
    """

    error_code = PipelexErrorCode.CONFIG_INVALID


class RunParameterError(PipelexError, ValueError):
    """A run parameter a host passes is not one the runtime accepts: a request id, run extras, a storage or read scope.

    Also a ``ValueError``: the same checks run inside pydantic validators, which turn only a ``ValueError`` into a
    validation error, and as plain calls at a host's entry point.
    """

    error_code = CoreCode.REQUEST_INVALID


class WorkRefusedError(PipelexError):
    """The work policy a plugin installed refused a piece of work before it was done (`pipelex.system.work_policy`).

    Raised by `check_work` in the place that asked, which lets it through: nothing was spent, and asking again for the
    same work meets the same answer. Also raised for work whose process passed the memory a plugin allows it
    (`pipelex.system.process_memory`), which ended it.

    Attributes:
        place: The place that asked, a `WorkPlace` value, or the work of the process, a `ProcessPlace` value.
        reason: Which limit the work met, in the policy's words, written for the caller.
        advice: What to change so that the work passes, in the policy's words, written for the caller.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_WORK_REFUSED

    def __init__(self, message: str, *, place: str, reason: str, advice: str):
        self.place = place
        self.reason = reason
        self.advice = advice
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"place": self.place, "reason": self.reason, "advice": self.advice}


class ProcessOutOfMemoryError(PipelexError):
    """Memory ran out for a process started for one piece of work (`pipelex.system.child_process`), which is gone.

    The process that started it goes on. Other work may have taken the memory, so the same work may pass at another time.

    Attributes:
        place: The work the process was started for, a `ProcessPlace` value.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_WORK_OUT_OF_MEMORY

    def __init__(self, message: str, *, place: str):
        self.place = place
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"place": self.place}
