"""Exceptions for the documentation site tooling (the `pipelex-dev docs-site-…` commands)."""

from mthds.protocol.problem.registry import CoreCode

from pipelex.cli.exceptions import PipelexCLIError


class DocsSiteError(PipelexCLIError):
    """Raised when the published documentation's branch or its live site cannot be read, or cannot be published.

    Dev tooling that never reaches a run, so it takes ``runtime.unexpected``.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED
