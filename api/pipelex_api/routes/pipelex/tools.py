from __future__ import annotations

from typing import Any, Literal

import pipelex_tools
from fastapi import APIRouter
from mthds.protocol.problem.registry import CoreCode
from pipelex.tools.misc.async_utils import WorkerThreads
from pydantic import BaseModel, Field, field_validator

from pipelex_api.exceptions import RunnerRequestError
from pipelex_api.json_body import JsonBodyRoute
from pipelex_api.limits import MAX_FORMAT_INDENT_CHARS, MAX_FORMATTED_MTHDS_BYTES, MAX_MTHDS_FILE_BYTES, MAX_MTHDS_TOOL_BODY_BYTES

#: How many lint and format calls run at once in a process.
MTHDS_TOOL_MAX_THREADS = 4

# The native linter and formatter are blocking calls, which release the GIL while they work: they run in this pool, so a
# slow one never holds up the event loop, and the pool's bound keeps a burst of them from taking every thread.
MTHDS_TOOL_THREADS = WorkerThreads(name="pipelex-api-mthds-tools", max_workers=MTHDS_TOOL_MAX_THREADS)

#: The formatter option naming the string written once per indentation level.
INDENT_STRING_OPTION = "indent_string"
_INDENT_CHARS = frozenset(" \t")


class MthdsToolRoute(JsonBodyRoute):
    """A tooling route, whose body carries one .mthds file and is bounded to fit one (`MAX_MTHDS_TOOL_BODY_BYTES`)."""

    max_body_bytes = MAX_MTHDS_TOOL_BODY_BYTES


router = APIRouter(tags=["tools"], route_class=MthdsToolRoute)


class MthdsToolRequest(BaseModel):
    """Shared single-file request body for lightweight MTHDS editor tooling."""

    content: str = Field(..., description="Single .mthds file content to lint or format.")

    @field_validator("content")
    @classmethod
    def _bound_content(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_MTHDS_FILE_BYTES:
            msg = f"MTHDS file exceeds {MAX_MTHDS_FILE_BYTES // 1024} KiB limit"
            raise ValueError(msg)
        return value


class LintRequest(MthdsToolRequest):
    """Body of `POST /lint`."""

    source: str | None = Field(
        default=None,
        description=(
            "Optional logical filename for the content. Accepted for parity with `pipelex_tools.lint_mthds`; "
            "current diagnostics do not yet include the filename."
        ),
    )


class FormatRequest(MthdsToolRequest):
    """Body of `POST /format`."""

    options: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional formatter options passed through to `pipelex_tools.format_mthds`, such as "
            f"`column_width`. `indent_string` holds at most {MAX_FORMAT_INDENT_CHARS} spaces or tabs. "
            "Malformed option values return a 422 problem response."
        ),
    )

    @field_validator("options")
    @classmethod
    def _bound_indent_string(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Refuse an `indent_string` other than a short run of spaces or tabs, which the formatter writes once per level."""
        if value is None or INDENT_STRING_OPTION not in value:
            return value
        indent = value[INDENT_STRING_OPTION]
        if not isinstance(indent, str) or len(indent) > MAX_FORMAT_INDENT_CHARS or not set(indent) <= _INDENT_CHARS:
            msg = f"{INDENT_STRING_OPTION} must be at most {MAX_FORMAT_INDENT_CHARS} spaces or tabs"
            raise ValueError(msg)
        return value


class Range(BaseModel):
    """Byte offsets plus 1-based line/column coordinates from `pipelex-tools-py`."""

    start_offset: int
    end_offset: int
    start_line: int
    start_col: int
    end_line: int
    end_col: int


class Diagnostic(BaseModel):
    """Structured lint/format diagnostic returned by `pipelex-tools-py`."""

    kind: Literal["syntax", "semantic", "schema"]
    severity: str
    message: str
    location: str | None
    range: Range | None


class LintResponse(BaseModel):
    """Response body of `POST /lint`."""

    diagnostics: list[Diagnostic]


class FormatResponse(BaseModel):
    """Response body of `POST /format`."""

    formatted: str
    changed: bool
    diagnostics: list[Diagnostic]


@router.post("/lint", response_model=LintResponse)
async def lint_mthds(request_data: LintRequest) -> LintResponse:
    """Lint one .mthds file with the embedded MTHDS schema.

    Malformed .mthds content is a produced diagnostic verdict and returns 200.
    Request-shape problems remain RFC 7807 422 responses through the global handlers.
    """
    result = await MTHDS_TOOL_THREADS.run(pipelex_tools.lint_mthds, request_data.content, source=request_data.source)
    return LintResponse.model_validate(result)


@router.post("/format", response_model=FormatResponse)
async def format_mthds(request_data: FormatRequest) -> FormatResponse:
    """Format one .mthds file with the canonical MTHDS formatter.

    Syntax errors return 200 with diagnostics and unchanged content. Malformed
    formatter options are caller input errors and return a 422 `request.invalid`
    naming `options`. A formatted file past `MAX_FORMATTED_MTHDS_BYTES` is a 413
    `request.too_large` naming `content`.
    """
    try:
        result = await MTHDS_TOOL_THREADS.run(pipelex_tools.format_mthds, request_data.content, options=request_data.options)
    except ValueError as exc:
        raise RunnerRequestError(str(exc), field="options") from exc
    formatted_bytes = len(result["formatted"].encode("utf-8"))
    if formatted_bytes > MAX_FORMATTED_MTHDS_BYTES:
        msg = f"The formatted file reaches {formatted_bytes} bytes, past the {MAX_FORMATTED_MTHDS_BYTES}-byte limit"
        raise (
            RunnerRequestError(msg, field="content")
            .with_error_code(CoreCode.REQUEST_TOO_LARGE)
            .with_params(limit=MAX_FORMATTED_MTHDS_BYTES, size=formatted_bytes)
        )
    return FormatResponse.model_validate(result)
