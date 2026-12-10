from typing import Any

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.errors.error_code_declaration import InheritsCause
from pipelex.system.pipe_run_mode import PipeRunMode


class PipeOperatorModelAvailabilityError(PipelexError):
    """An operator found no model to run: the model it names is unknown, or no backend serves it.

    It takes its cause's code, the model lookup's own (``model.unknown`` for the method's reference,
    ``model.unavailable`` for this deployment's backends), and falls back to the deployment serving no backend.
    """

    error_code = InheritsCause(fallback=CoreCode.MODEL_UNAVAILABLE)

    def __init__(
        self,
        message: str,
        run_mode: PipeRunMode,
        pipe_type: str,
        pipe_code: str,
        pipe_stack: list[str],
        model_handle: str | None,
        fallback_list: list[str] | None = None,
    ):
        self.run_mode = run_mode
        self.pipe_type = pipe_type
        self.pipe_code = pipe_code
        self.pipe_stack = list(pipe_stack)  # snapshot: the live stack unwinds after this error is raised
        self.model_handle = model_handle
        self.fallback_list = fallback_list
        super().__init__(message)


class PipeOutputFileFormatError(PipelexError):
    """A file an operator produced is in none of the formats its output's `file_formats` list, or of a type still unknown.

    `pipe.output_invalid`, each failing file named in `fields` by the dotted path to its `mime_type`: `mime_type` when the
    output is the file, an item of a list output included, and `report.mime_type` for a file the output holds in its
    `report` field. The type judged is the one reading the file's first bytes decides, its declared `mime_type` only when
    the bytes say nothing (spec: mthds-format.md, "File Formats"). The method's to fix: its output's formats and the step
    that writes the file disagree.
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
