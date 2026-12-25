from typing import Any

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.exceptions import ToolError


class MarkdownParserDependencyError(ToolError):
    """Raised when markdown-it-py is installed without linkify-it-py, which Pipelex requires to read Markdown.

    The environment was installed without a dependency Pipelex declares, so whoever installed it fixes it.
    """

    error_code = PipelexErrorCode.CONFIG_DEPENDENCY_MISSING


class MarkdownTooLargeError(ToolError):
    """Raised when converting Markdown outside a template render would pass the allowance it converts under.

    The text, its tables or what they convert into are too large (`MarkdownAllowance` in `markdown_parser.py`). The
    Markdown is a run's data, so it is ``input.too_large``, with the allowance in characters as its ``limit``; the message
    names sizes and the setting, never the text.
    """

    error_code = CoreCode.INPUT_TOO_LARGE

    def __init__(self, message: str, *, limit: int):
        super().__init__(message)
        self.limit = limit

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"limit": self.limit}
