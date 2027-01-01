import math
from typing import Any

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexConfigError, PipelexError
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.errors.error_code_declaration import ErrorCodeSet
from pipelex.errors.problem import PipelexProblem
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode


class PromptContentError(PipelexError):
    """A prompt's image or document reference could not be resolved out of working memory.

    ``runtime.unexpected`` when the reference names nothing the context holds, which load-time validation and the
    entry checks guarantee against, and, chosen by its raise site, ``method.wiring_invalid`` when the wired value is
    not the content type the prompt reads and ``method.template_private_name`` when the reference reads a private field.
    """

    error_code = ErrorCodeSet(default=CoreCode.RUNTIME_UNEXPECTED, others=(CoreCode.METHOD_WIRING_INVALID, CoreCode.METHOD_TEMPLATE_PRIVATE_NAME))


class UnsendablePromptDocumentError(PipelexError):
    """A prompt prints, in a loop, a document that cannot be sent: it has no address or one too long, or it could not be converted.

    A loop may skip items, so what is wrong with one of their documents is kept until a template prints that document,
    and raised then. The error stands for the failure that was kept: it carries its problem, and its own class's code is
    never the one reported (``PipelexError.recovered_problem``).
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED

    def __init__(self, message: str, *, problem: PipelexProblem):
        super().__init__(message)
        self.problem = problem

    @override
    def recovered_problem(self) -> PipelexProblem | None:
        return self.problem


class UndeclaredPromptFileError(PipelexError):
    """A prompt would print, as text, an image or a document that an input declared `Dynamic` holds in this run.

    ``method.input_concept_mismatch``, the method's to fix: a file reaches a model as a file only through an input
    declared as one, and `Dynamic` declares nothing, so the model would read the file's URL and answer about it. Raised
    while the prompt is rendered, before any model is called. ``expected`` is the concept the input is to be declared
    as, left out when the run does not tell which one, or when none would send the file. The message quotes the names
    the method gives its inputs and fields, never the file's URL.
    """

    error_code = CoreCode.METHOD_INPUT_CONCEPT_MISMATCH

    def __init__(self, message: str, *, input_name: str, expected: str | None):
        self.input_name = input_name
        self.expected = expected
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {"input": self.input_name, "declared": NativeConceptCode.DYNAMIC.concept_ref}
        if self.expected is not None:
            params["expected"] = [self.expected]
        return params


class JudgmentOutputFieldsError(PipelexError):
    """A judgment asking several questions was handed an output class whose fields are not exactly its questions' names.

    Each question's verdict fills the field of its name, so a question with no field would be answered for
    nothing and a field no question answers could never be filled. A `PipeJudge` has its output checked
    against its questions when its method loads, so this is a programmatic caller's contract broken, and
    it is raised before the judging model is called.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class TraceContextRunModeError(PipelexError):
    """A kernel run was handed a trace context stating a run mode other than the one the run takes.

    Every trace event of a run states the mode its steps run in, and the usage events of a kernel run state the mode
    of the trace context its caller supplied. The caller opened that trace, and may share it with writers the kernel
    never sees, so the kernel cannot correct it: it refuses the context before any step runs, rather than let the run
    write events that say live while its steps run dry, as a keyless boot forces them to. The mode a run takes is the
    one `resolve_effective_run_mode` returns, which is what the caller states on the context. Our own host
    integration is that caller, so the refusal is an invariant of ours.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class FuncOutputTypeError(PipelexError):
    """A registered function returned a value that is neither a stuff content, a list nor a string.

    The function is the method's, so the step's output is what failed, not the runtime.
    """

    error_code = CoreCode.PIPE_OUTPUT_INVALID


class AudioModelCapabilityError(PipelexError):
    """A transcription or a speech generation asks its model for what the model's spec says it cannot do.

    ``model.capability_unsupported``, the method's to fix: speakers from a model that does not tell them apart, a
    vocabulary longer than the model takes or one it takes none of, a voice outside the model's list, a file format the
    model does not write. Raised when the method loads, for a model this runtime serves, and again before the model is
    called. The message names only the step, the model and what it cannot do.
    """

    error_code = CoreCode.MODEL_CAPABILITY_UNSUPPORTED

    def __init__(self, *, pipe_code: str | None, model_handle: str, capability: str, detail: str):
        self.pipe_code = pipe_code
        self.model_handle = model_handle
        self.capability = capability
        step = f"Pipe '{pipe_code}'" if pipe_code else "This step"
        message = f"{step} asks the model '{model_handle}' for {capability}, which it does not support: {detail}"
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"model": self.model_handle, "capability": self.capability}


class SpeechGenDeckVoiceError(PipelexConfigError):
    """A voice the model deck chose for a speech generation, which the model the deck pairs it with does not speak.

    ``pipelex.config.invalid``, the deployment's to fix: a preset, or the deck's default, combines a model with a voice,
    and a step that sets no voice of its own speaks with the deck's. The method can change nothing about that pairing,
    so the refusal names the deck's setting rather than the step. Raised when the method loads, for a model this
    runtime serves, and again before the model is called.
    """

    error_code = PipelexErrorCode.CONFIG_INVALID

    def __init__(self, *, deck_setting: str, model_handle: str, voice: str, voices: tuple[str, ...]):
        self.model_handle = model_handle
        self.voice = voice
        message = (
            f"The model deck's setting {deck_setting} chooses the voice '{voice}', which its model '{model_handle}' does not speak with: "
            f"it speaks with {', '.join(voices)}."
        )
        super().__init__(message, surface="inference", setting=deck_setting)


class RecordingFormatUnsupportedError(PipelexError):
    """A recording whose file format the transcription model does not read, refused before the model is called.

    ``input.file_type_unsupported``: the model is fixed by the method, and the recording changes from run to run. A
    runtime with an audio converter refuses only a recording it cannot convert into a format the model reads; one with
    none says when a converter would have helped.
    """

    error_code = CoreCode.INPUT_FILE_TYPE_UNSUPPORTED

    def __init__(self, *, input_name: str, audio_format: str, model_handle: str, readable_formats: list[str], converter_would_help: bool = False):
        self.input_name = input_name
        self.audio_format = audio_format
        self.model_handle = model_handle
        message = (
            f"The recording of the input '{input_name}' is {audio_format}, which the transcription model '{model_handle}' does not read: "
            f"it reads {', '.join(readable_formats)}."
        )
        if converter_would_help:
            message += " An audio converter, [runtime.audio_conversion], would convert it into a format the model reads."
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "format": self.audio_format, "model": self.model_handle}


class RecordingTooLongError(PipelexError):
    """A recording longer than the transcription model takes, refused before the model is called.

    ``input.too_large`` counted in seconds: `size` is the recording's length rounded up to a whole second, so that a
    recording a fraction of a second past the limit reaches more than the limit, and `limit` the model's bound.
    """

    error_code = CoreCode.INPUT_TOO_LARGE

    def __init__(self, *, input_name: str, duration_seconds: float, limit_seconds: float, model_handle: str):
        self.input_name = input_name
        self.size = math.ceil(duration_seconds)
        self.limit = math.floor(limit_seconds)
        self.model_handle = model_handle
        message = (
            f"The recording of the input '{input_name}' lasts {duration_seconds:g} seconds, and the transcription model "
            f"'{model_handle}' takes up to {limit_seconds:g} seconds."
        )
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "size": self.size, "limit": self.limit, "unit": "seconds"}


class SpeechTextEmptyError(PipelexError):
    """The text a speech generation step renders holds nothing to speak, refused before the model is called."""

    error_code = CoreCode.PIPE_PROMPT_EMPTY

    def __init__(self, *, pipe_code: str | None):
        self.pipe_code = pipe_code
        step = f"pipe '{pipe_code}'" if pipe_code else "this speech generation"
        message = f"The text of {step} rendered empty from these inputs, so there is nothing to speak."
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code, "part": "speech_text"}


class SpeechTextTooLongError(PipelexError):
    """The text a speech generation step renders is longer than its model speaks in one request, refused before the call.

    ``pipe.prompt_too_long`` with the part ``speech_text``: the limit bounds the whole rendered text, its literal words
    included, so it names the pipe. Both counts are characters, Unicode code points, as the model's limit is stated.
    """

    error_code = CoreCode.PIPE_PROMPT_TOO_LONG

    def __init__(self, *, pipe_code: str | None, size: int, limit: int, model_handle: str):
        self.pipe_code = pipe_code
        self.size = size
        self.limit = limit
        self.model_handle = model_handle
        step = f"pipe '{pipe_code}'" if pipe_code else "this speech generation"
        message = f"The text of {step} has {size} characters, and the speech generation model '{model_handle}' takes up to {limit}."
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code, "part": "speech_text", "size": self.size, "limit": self.limit}
