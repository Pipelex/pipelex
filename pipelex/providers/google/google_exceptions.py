from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.exceptions import CogtError


class GoogleLLMWorkerError(CogtError):
    """A Gemini structured answer that cannot be returned: not of the schema's type, or given to a request that did not describe its mappings."""

    error_code = CoreCode.MODEL_OUTPUT_SCHEMA_MISMATCH
