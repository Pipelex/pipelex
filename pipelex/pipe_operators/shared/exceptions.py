from typing import Any

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError


class WithImagesFilterError(PipelexError):
    """Raised when | with_images is used on a type without nested images: a template of the method that cannot work."""

    error_code = CoreCode.METHOD_TEMPLATE_INVALID


class TemplateReadsUnspokenFileError(PipelexError):
    """A template of an operator that calls a model reads a file its model is not given through that template.

    No model listens to audio through a template, so a variable whose path reaches an `Audio` is refused in every
    template a `PipeImgGen`, a `PipeSearch`, a `PipeJudge` or a `PipeSpeechGen` renders, as in a `PipeLLM`'s; and a
    `PipeSpeechGen` speaks text only, so its `text` reaching an `Image` or a `Document` is refused too. Raised while the
    pipe is built from its blueprint, so bundle validation reports it located on the pipe, as `method.schema_violation`
    with the key path of the template field and a finding naming the variable. Its message names only the author's own
    pipe, field and variable.
    """

    error_code = CoreCode.METHOD_SCHEMA_VIOLATION

    def __init__(self, *, pipe_code: str, domain_code: str, template_field: str, finding: str):
        self.pipe_code = pipe_code
        self.domain_code = domain_code
        self.template_field = template_field
        self.finding = finding
        self.field_path = f"pipe.{pipe_code}.{template_field}"
        message = f"The {template_field} of pipe '{pipe_code}' in domain '{domain_code}' reads a file it cannot: {finding}."
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"field_path": self.field_path, "finding": self.finding}
