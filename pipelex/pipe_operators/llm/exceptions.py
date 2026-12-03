from mthds.protocol.problem.registry import CoreCode

from pipelex.base_exceptions import PipelexError
from pipelex.errors.error_code_declaration import ErrorCodeSet


class PipeLLMFactoryError(PipelexError):
    """Raised when a ``PipeLLM``'s prompt or system prompt, its own or its domain's, does not parse, or reads an ``Audio``.

    Raised only while the pipe is built from its blueprint, about that blueprint, so it is the method's to fix and
    bundle validation reports it as an item located on the pipe: a template that does not parse is
    ``method.template_invalid``, and a template variable whose path reaches an ``Audio`` is ``method.schema_violation``,
    its finding pointing to PipeTranscribe. Its messages
    name only the author's own pipe, concepts and template text; like every message, they reach the operator's
    diagnostics alone, the caller reading the sentences the code renders.
    """

    error_code = ErrorCodeSet(default=CoreCode.METHOD_TEMPLATE_INVALID, others=(CoreCode.METHOD_SCHEMA_VIOLATION,))
