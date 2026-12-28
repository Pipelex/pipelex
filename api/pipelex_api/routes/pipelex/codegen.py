from enum import StrEnum
from typing import Annotated, Literal, Self, Union

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pipelex.codegen.emission import build_stamped_projection
from pipelex.codegen.emitters.target import CodegenKind, CodegenTarget
from pipelex.codegen.emitters.types_emitter import emit_types
from pipelex.codegen.lock import CODEGEN_LOCK_FILENAME
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.usage_stats_reporting import CodeGenerationReport, usage_stats_codegen_target
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsCodegenArtifact
from pipelex.tools.misc.package_utils import get_package_version
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of
from pydantic import BaseModel, Field, model_validator

from pipelex_api.disconnect_exceptions import ClientLeftError
from pipelex_api.exceptions import RequestFieldConflictError
from pipelex_api.json_body import JsonBodyRoute
from pipelex_api.openapi_responses import (
    PROBLEM_403_READ_SCOPE,
    PROBLEM_404_METHOD_PACKAGE,
    PROBLEM_429_METHOD_FETCHES,
    PROBLEM_500_HELD_BLOBS,
    PROBLEM_501_RUN_POLICY,
    PROBLEM_503_METHOD_FETCH,
)
from pipelex_api.problem_view import problem_view_of
from pipelex_api.routes.pipelex.crate_ops import (
    CrateInvalidReport,
    GeneratedArtifact,
    ResolvedMethod,
    invalid_crate_report_response,
    project_resolved_method,
)
from pipelex_api.schemas.models import MethodTreeRequest

router = APIRouter(tags=["codegen"], route_class=JsonBodyRoute)


class CodegenRouteKind(StrEnum):
    """The projection kinds this route serves — the `kind` axis of the codegen request.

    Membership follows the **trust chain**: a kind is served here exactly when its artifacts are
    stamped and locked, so a client can write them verbatim and pass the offline `codegen check` —
    the promise this route's valid arm makes by carrying a `lock`. Input templates are user-editable
    scaffolds, never stamped or locked, so they cannot make that promise: a client projects one from
    the input form `POST /pipe-io` serves, and `inputs` is therefore not a kind here. Future per-pipe kinds
    (`docs`, `tools`, `tests`) do emit tracked artifacts, so they join this enum and select their
    pipe via `pipe_ref`. An unknown kind is a request-shape 422 listing the served set.
    """

    TYPES = "types"

    @property
    def engine_kind(self) -> CodegenKind:
        """The engine-side `CodegenKind` this route kind projects."""
        match self:
            case CodegenRouteKind.TYPES:
                return CodegenKind.TYPES


class CodegenRequest(MethodTreeRequest):
    """The codegen request: the crate routes' method selector plus the two explicit projection axes."""

    kind: CodegenRouteKind = Field(..., description="What to project. `types` projects the crate's concept set into typed models.")
    target: CodegenTarget = Field(
        ...,
        description=(
            "For whom: `ts-zod` (zod schemas + inferred types), `python-pydantic` (self-contained BaseModels), or "
            "`python-structures` (runtime StructuredContent classes, for a Pipelex host)."
        ),
    )
    pipe_ref: str | None = Field(
        default=None,
        max_length=512,
        description="Pipe selector for per-pipe projection kinds. Not accepted for `types` (a concept-set-wide projection).",
    )

    @model_validator(mode="after")
    def _pipe_ref_only_for_per_pipe_kinds(self) -> Self:
        # `types` is concept-set-wide: silently ignoring a pipe_ref would mislead the caller into
        # believing the artifacts were narrowed to one pipe. Request-shape error → 422. A future
        # per-pipe kind adds its arm here and accepts the selector. The `return self` is
        # unconditional so a non-raising future arm can never make pydantic take None as the model.
        match self.kind:
            case CodegenRouteKind.TYPES:
                if self.pipe_ref is not None:
                    msg = "pipe_ref is not accepted for kind='types' (a concept-set-wide projection)"
                    raise RequestFieldConflictError(msg, field="pipe_ref")
        return self


class CodegenValidReport(BaseModel):
    """The 200 **valid** arm: the stamped artifact set plus its lock.

    A client that writes each artifact and the lock verbatim reproduces a local
    `pipelex codegen types` run byte-for-byte — the same stamps, the same `codegen.lock` — so the
    offline `codegen check` passes on the written tree exactly as it would locally.
    """

    is_valid: Literal[True] = True
    kind: CodegenRouteKind = Field(..., description="The projected kind (echo of the request).")
    target: CodegenTarget = Field(..., description="The projection target (echo of the request).")
    crate_fingerprint: str = Field(..., description="Fingerprint of the normalized crate the artifacts were generated from.")
    engine_version: str = Field(..., description="The pipelex engine version that generated the artifacts.")
    artifacts: list[GeneratedArtifact] = Field(
        default_factory=empty_list_factory_of(GeneratedArtifact),
        description="The stamped generated files.",
    )
    lock: str = Field(
        ..., description=f"The `{CODEGEN_LOCK_FILENAME}` content (TOML) tracking the artifact set — write verbatim beside the artifacts."
    )
    lock_filename: str = Field(default=CODEGEN_LOCK_FILENAME, description="Filename the lock content must be written as.")
    message: str = Field(default="Codegen artifacts generated successfully", description="Status message")


# Discriminated 200 response union: the `/validate` discipline (see `POST /resolve`).
CodegenResponse = Annotated[Union[CodegenValidReport, CrateInvalidReport], Field(discriminator="is_valid")]


@router.post(
    "/codegen",
    response_model=CodegenResponse,
    # On top of the composite router's shared 401/413/422/500: the refusals of the method's tree shared with `/resolve`,
    # a `read_scope` outside the caller's own, the `method_ref` package-not-found 404, a damaged blob a hash entry
    # names, and the Python policy's 501.
    responses={
        403: PROBLEM_403_READ_SCOPE,
        404: PROBLEM_404_METHOD_PACKAGE,
        429: PROBLEM_429_METHOD_FETCHES,
        500: PROBLEM_500_HELD_BLOBS,
        501: PROBLEM_501_RUN_POLICY,
        503: PROBLEM_503_METHOD_FETCH,
    },
    # NOT tagged `x-mthds-protocol` — a Pipelex API extension, like `/resolve`. The MTHDS standard
    # specifies the crate this reads (the Library Crate Format); it specifies no type projection, so
    # every `target` here — `ts-zod` and `python-pydantic` no less than `python-structures` — is ours.
)
async def codegen_mthds(request: Request, request_data: CodegenRequest) -> JSONResponse:
    """Generate typed artifacts from a method (Pipelex API extension).

    Resolves the method to its normalized crate (exactly like `POST /resolve`), then projects it
    through the requested `kind`/`target` axes and returns the **stamped** artifact set plus its
    `codegen.lock` — everything a client needs to materialize a byte-identical local projection
    and run the offline drift check. There is deliberately **no** server-side check route: the
    check is offline by design.

    Response contract (the `/validate` discipline):

    - **Valid verdict (200, `is_valid: true`):** the artifacts + lock on the valid arm.
    - **Invalid verdict (200, `is_valid: false`):** the library could not be parsed, loaded, or
      validated — `errors[]`, one problem item per error; no artifacts exist.
    - **No verdict (non-2xx):** an unknown projection `kind`/`target`, a `pipe_ref` on a
      concept-set-wide kind, or a malformed method selector is a request-shape 422 problem+json; the
      method's tree is refused as `/resolve` refuses it (a 422 `method.package_invalid` or
      `request.blobs_missing`, the Python policy's refusals, the `method_ref` fetch outcomes, a 422
      `request.unsupported` for a registry-form `method_ref`); auth is 401/403; server fault is 5xx.
    """
    with CodeGenerationReport(
        artifact=UsageStatsCodegenArtifact.TYPES, target=usage_stats_codegen_target(target=request_data.target)
    ) as generation_report:
        try:
            return await _generate_codegen_response(request=request, request_data=request_data, generation_report=generation_report)
        except ClientLeftError:
            # A generation nobody received neither succeeded nor failed.
            generation_report.withdraw()
            raise


async def _generate_codegen_response(*, request: Request, request_data: CodegenRequest, generation_report: CodeGenerationReport) -> JSONResponse:
    """The body of `codegen_mthds`, timed by `generation_report`, which an invalid verdict declares failed."""

    def _projection_response(resolution: ResolvedMethod) -> JSONResponse:
        # `types` is concept-set-wide: no pipe is selected, so the method's entry pipe is unused. A future
        # per-pipe kind selects it as `/pipe-io` does, with `select_requested_pipe` and `select_default_pipe`.
        crate = resolution.crate
        generation_report.describe(crate=crate)
        emitted = emit_types(crate, target=request_data.target)
        projection = build_stamped_projection(
            emitted,
            crate_fingerprint=crate.fingerprint,
            engine_version=get_package_version(),
            kind=request_data.kind.engine_kind,
            target=request_data.target,
        )
        report = CodegenValidReport(
            kind=request_data.kind,
            target=request_data.target,
            crate_fingerprint=crate.fingerprint,
            engine_version=get_package_version(),
            artifacts=[GeneratedArtifact(path=stamped.filename, content=stamped.content) for stamped in projection.files],
            lock=projection.lock_content,
        )
        return JSONResponse(content=report.model_dump(mode="json", by_alias=True))

    outcome = await project_resolved_method(request=request, request_data=request_data, project=_projection_response)
    if isinstance(outcome, ValidateBundleError):
        generation_report.declare_failed()
        return await invalid_crate_report_response(outcome, view=problem_view_of(request))
    return outcome
