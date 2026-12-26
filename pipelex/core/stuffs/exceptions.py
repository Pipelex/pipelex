from typing import Any, ClassVar, Literal, Self

from mthds.protocol.problem.models import ProblemLocation
from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.problem import make_location
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.tools.uri.exceptions import StoredTextUnreadableReason


class StuffError(PipelexError):
    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class StuffFactoryError(StuffError):
    """A stuff that cannot be built from what it is given.

    The default ``input.invalid`` is an input of a malformed shape; a raise site chooses ``input.wrong_concept`` for
    an input whose concept is not the one declared, and ``pipe.output_invalid`` or ``pipe.output_multiplicity`` for
    a pipe's output that does not hold what it combines.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.INPUT_INVALID,
        others=(CoreCode.INPUT_WRONG_CONCEPT, CoreCode.PIPE_OUTPUT_INVALID, CoreCode.PIPE_OUTPUT_MULTIPLICITY),
    )


class StuffContentFactoryError(StuffError):
    """A content that cannot be built from a value, such as a date that is not ISO; ``runtime.unexpected`` for a class that is no content."""

    error_code = ErrorCodeSet(default=CoreCode.INPUT_INVALID, others=(CoreCode.RUNTIME_UNEXPECTED,))


class StuffContentTypeError(StuffError):
    """A typed accessor read a content of another type than the one the method expects."""

    error_code = CoreCode.METHOD_WIRING_INVALID

    def __init__(self, message: str, expected_type: str, actual_type: str):
        self.expected_type = expected_type
        self.actual_type = actual_type
        super().__init__(message)


class DateContentError(StuffError):
    """Raised when a DateContent operation needs a time of day the value does not carry.

    The only such operation today is ``to_datetime()`` on a date-only value: converting it
    would invent a time, which the Date concept refuses to do (no silent midnight). It is reached only from a
    PipeFunc's own code, so its reader sees the function's failure.
    """

    error_code = CoreCode.PIPE_FUNCTION_RAISED


class StuffContentValidationError(StuffError):
    """Raised when content validation fails during type conversion."""

    error_code = CoreCode.METHOD_WIRING_INVALID

    def __init__(self, original_type: str, target_type: str, validation_error: str):
        self.original_type = original_type
        self.target_type = target_type
        self.validation_error = validation_error
        super().__init__(f"Failed to validate content from {original_type} to {target_type}: {validation_error}")


class StoredValueNotLoadedError(StuffError):
    """A text, HTML or JSON value held in storage was read before it was loaded.

    A content past the inline threshold carries a URL to its value instead of the value. The code that reads it must
    load it first, with ``load_stored_value``, which only code allowed to perform IO can do; a synchronous render that meets a
    reference never loaded raises this rather than printing nothing. It is always the runtime's own fault: a reader
    that forgot to load.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class StoredValueUnreadableError(StuffError):
    """The stored value of a content could be read but is not a value of its kind, such as a JSON value that is not an object.

    The runtime stores only values it holds, which are always of their kind, so a stored value that is not is a URL a
    caller or a method pointed at the wrong file: ``input.file_unreadable``, naming the kind the value was read as and
    why it failed, and the input whose value it is once the reader that knows it names it (`with_input`).
    """

    error_code = CoreCode.INPUT_FILE_UNREADABLE

    def __init__(self, message: str, *, file_type: str, reason: StoredTextUnreadableReason):
        super().__init__(message)
        # The kind of value it was read as, the `file_type` of `input.file_unreadable`: "json".
        self.file_type = file_type
        self.reason = reason
        self.input_name: str | None = None

    def with_input(self, *, input_name: str | None) -> Self:
        """Name, where it is caught, the input whose stored value could not be read; ``None`` names nothing.

        Returns:
            This error, so that the catch site can re-raise it.
        """
        if input_name is not None:
            self.input_name = input_name
        return self

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "file_type": self.file_type, "reason": self.reason}

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_name, field=None)


StoredValuesBudgetUnit = Literal["bytes", "values"]


class StoredValuesBudgetError(StuffError):
    """The stored values of a call hold more together than the budget its caller gave the loader.

    The caller of `load_stored_values` may bound what it loads in bytes of text and in JSON values
    (`pipelex.core.stuffs.stored_value_loader.StoredValuesBudget`), as a host does for the memory it hands to a sandbox.
    It is ``input.too_large``, naming the input holding the value that passed the budget.

    Attributes:
        unit: Which bound was passed: "bytes" of stored text, or JSON "values".
        limit: That bound.
        size: What the values hold together, counted up to the one that passed it: at least this much.
        input_name: The stuff holding the value that passed it.
    """

    error_code = CoreCode.INPUT_TOO_LARGE
    user_action = UserAction(kind=UserActionKind.CHANGE_INPUT, detail="Give the step fewer or smaller texts and JSON values.")

    def __init__(self, message: str, *, unit: StoredValuesBudgetUnit, limit: int, size: int, input_name: str | None):
        super().__init__(message)
        self.unit: StoredValuesBudgetUnit = unit
        self.limit = limit
        self.size = size
        self.input_name = input_name

    @override
    def problem_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {"input": self.input_name, "limit": self.limit, "size": self.size}
        # A count of JSON values is in none of the units the registry lists, so the problem's sentence gives it without one.
        if self.unit == "bytes":
            params["unit"] = InputTooLargeUnit.BYTES
        return params

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_name, field=None)


class NestedImagePathLimitError(StuffError):
    """A structure holds more image fields, at any depth, than the runtime analyzes for a template reading it.

    Each place a nested structure is held counts its image fields again, so a structure whose every level holds the level
    below more than once holds a number of paths that doubles with each level. A template reading such a structure is
    refused when its pipe is built, past `[interpreter.method_limits] max_nested_image_paths`. The method is valid MTHDS:
    the bound is the runtime's, so the refusal carries `pipelex.deployment.image_paths_over_limit`.

    Attributes:
        structure_name: The name of the structure class holding too many image paths.
        limit: The most image paths this runtime analyzes for one structure.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_IMAGE_PATHS_OVER_LIMIT

    def __init__(self, message: str, *, structure_name: str, limit: int):
        self.structure_name = structure_name
        self.limit = limit
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"structure": self.structure_name, "limit": self.limit}


RepeatedValuesUnit = Literal["values", "characters"]


class RepeatedValuesOverLimitError(StuffError):
    """Writing a value out would repeat more of the parts it shares than this runtime writes out.

    A value may hold one part in several places, such as a `PipeCompose` field written `{ from = "x" }`, which holds the
    very value `x` names. Writing the value out repeats that part wherever it is reached, so a chain of steps each
    copying the last value into two fields doubles what is written at every step. `pipelex.core.stuffs.repeated_values`
    counts what writing would repeat beyond the distinct parts held, and refuses past `[interpreter.method_limits]`
    `max_repeated_values` or `max_repeated_characters`, as `pipelex.deployment.repeated_values_over_limit`.

    Attributes:
        slot: The value refused, as a caller reads it, such as "the output of the pipe 'combine'".
        unit: Which limit it passed, "values" or "characters".
        limit: That limit.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_REPEATED_VALUES_OVER_LIMIT

    def __init__(self, message: str, *, slot: str, unit: RepeatedValuesUnit, limit: int):
        super().__init__(message)
        self.slot = slot
        self.unit: RepeatedValuesUnit = unit
        self.limit = limit

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"slot": self.slot, "unit": self.unit, "limit": self.limit}
