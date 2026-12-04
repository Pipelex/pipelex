"""The errors of a recording's conversion, each carrying a code the error-handling contract already has.

The conversion adds no code to the MTHDS registry, as the Office conversion adds none: a recording the converter could
not read is ``input.file_unreadable``, one too large, or too slow to convert, ``input.too_large``, a converter busy or
unreachable ``runtime.unavailable``, and a backend named but unusable ``runtime.misconfigured``. The converter does not
know which input the recording came from; the step that converts names it with :meth:`AudioConversionError.with_input`.
Speech a model wrote is no input, so its conversion's refusals blame none: :class:`SpeechUnconvertibleError` is the
provider's answer that could not be used, or the runtime's own limit.
"""

from typing import Any, ClassVar, Self

from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit, ProviderResponseInvalidDefect
from typing_extensions import override

from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.problem import ProblemLocation, make_location
from pipelex.system.exceptions import ToolError
from pipelex.tools.document_conversion.exceptions import CONVERSION_FAILED_REASON, ConversionLimitKind

# The `component` a misconfigured converter names, read by whoever runs the runtime: the configuration's table.
AUDIO_CONVERSION_COMPONENT = "runtime.audio_conversion"
# The `dependency` an unavailable converter names, read by whoever runs the runtime.
AUDIO_CONVERTER_DEPENDENCY = "audio_converter"
# The `file_type` a refusal names for a recording of unknown format.
UNKNOWN_AUDIO_FORMAT = "audio"


class AudioConversionError(ToolError):
    """The base of the errors a conversion refuses a recording with, which name the input the step gives them."""

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR

    def __init__(self, message: str, *, format_key: str | None):
        super().__init__(message)
        # The format of the recording the converter was given, such as `m4a`, None when it is unknown.
        self.format_key = format_key
        # The input the recording came from, as a caller writes it, which the step that converts gives.
        self.input_name: str | None = None

    def with_input(self, *, input_name: str) -> Self:
        """Name, where it is caught, the input whose recording could not be converted.

        Returns:
            This error, so that the catch site can re-raise it.
        """
        self.input_name = input_name
        return self

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_name)


class AudioUnreadableByConverterError(AudioConversionError):
    """The converter could not read the recording as audio: damaged, not audio at all, or holding no sound."""

    error_code = CoreCode.INPUT_FILE_UNREADABLE

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "file_type": self.format_key or UNKNOWN_AUDIO_FORMAT, "reason": CONVERSION_FAILED_REASON}


class AudioTooLargeToConvertError(AudioConversionError):
    """The recording is past what the converter takes, in bytes, or took longer to convert than the converter allows.

    As for an Office file (`DocumentTooLargeToConvertError`), the problem carries `limit` and `size` only when they are
    a size of the file the runtime knows, in bytes; a conversion out of time withholds them, since its seconds are of
    processing, not of the recording's length, which the code's `seconds` counts.
    """

    error_code = CoreCode.INPUT_TOO_LARGE

    def __init__(self, message: str, *, format_key: str | None, limit_kind: ConversionLimitKind, limit: int | None, size: int):
        super().__init__(message, format_key=format_key)
        self.limit_kind = limit_kind
        # The bound the recording passed, in bytes or in seconds as `limit_kind` says, or None when the converter did not say it.
        self.limit = limit
        # How far the recording went, in the same unit: its size, or how long the conversion ran before it was stopped.
        self.size = size

    @override
    def problem_params(self) -> dict[str, Any]:
        match self.limit_kind:
            case ConversionLimitKind.BYTES:
                return {"input": self.input_name, "limit": self.limit, "size": self.size, "unit": InputTooLargeUnit.BYTES}
            case ConversionLimitKind.SECONDS:
                return {"input": self.input_name}


class SpeechUnconvertibleError(ToolError):
    """The speech a model wrote could not be converted into the format its step delivers.

    The speech is the model's answer, not a caller's input, so no input is blamed. Speech the converter cannot read is
    ``provider.response_invalid`` (the default): the speech model answered something the runtime cannot use. Speech past
    the converter's size, or too slow to convert, is ``runtime.unexpected``, which its raise site chooses: the runtime's
    own limits refused what its model answered. The leaf that converts does not know the speech model's provider; the
    step that delivers the speech names it with :meth:`with_provider`.
    """

    error_code = ErrorCodeSet(default=CoreCode.PROVIDER_RESPONSE_INVALID, others=(CoreCode.RUNTIME_UNEXPECTED,))

    def __init__(self, message: str, *, format_key: str | None):
        super().__init__(message)
        # The format the model wrote the speech in, such as `wav`, None when it is unknown.
        self.format_key = format_key
        # The provider of the model that wrote the speech, which the step that delivers it gives.
        self.provider: str | None = None

    def with_provider(self, *, provider: str) -> Self:
        """Name, where it is caught, the provider of the model whose speech could not be converted.

        Returns:
            This error, so that the catch site can re-raise it.
        """
        self.provider = provider
        return self

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"provider": self.provider, "defect": ProviderResponseInvalidDefect.MALFORMED}


class AudioConverterUnavailableError(ToolError):
    """The converter is busy or cannot be reached, after the backend's own short retries.

    It is not the input's fault, so the orchestrator may retry the step as it retries this code.
    """

    error_code = CoreCode.RUNTIME_UNAVAILABLE

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"dependency": AUDIO_CONVERTER_DEPENDENCY}


class AudioConverterAnswerError(ToolError):
    """The converter answered something other than what it was asked, or could not write its output: a fault of the converter or its machine.

    Such as a converter answering a recording in another target than the one asked, or the `ffmpeg` backend stopped by
    a full disk. Never the recording's fault, so it blames no input.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class KeptAudioConflictError(ToolError):
    """The key a run keeps a converted recording under holds an object that is not that conversion.

    Nothing but the runtime writes there, and conversions are written create-only, so it cannot be replaced: a fault of
    the deployment's storage, not of the input.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class AudioConverterMisconfiguredError(ToolError):
    """The configured audio conversion backend cannot be used: an FFmpeg binary not found, or a backend no plugin registers.

    Raised at boot, so the operator learns it when the runtime starts rather than at the first recording. Also raised
    by a step that asks for a conversion where no converter is configured, or whose content generator cannot convert,
    and by the `ffmpeg` backend when its build lacks the encoder a target needs, which only a conversion reveals.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"component": AUDIO_CONVERSION_COMPONENT}
