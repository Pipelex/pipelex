from typing import Annotated, Any, Literal, NamedTuple, Union

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pipelex.interpreter_hub import get_own_pipes, get_pipe_library
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.exceptions import MethodEntryError, ValidateBundleError
from pipelex.pipeline.input_form import InputForm, OutputForm
from pipelex.pipeline.pipe_io_contracts import PipeIOContracts
from pipelex.pipeline.validate_bundle import build_pending_signatures
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.system.exceptions import WorkRefusedError
from pydantic import BaseModel, Field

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
    ResolvedMethod,
    SelectedPipe,
    invalid_crate_report_response,
    project_resolved_method,
    select_default_pipe,
    select_requested_pipe,
)
from pipelex_api.schemas.models import MethodTreePipeRequest

router = APIRouter(tags=["pipe-io"], route_class=JsonBodyRoute)


class PipeIORequest(MethodTreePipeRequest):
    """The pipe I/O request: the crate routes' method selector and pipe selector, plus the whole-method and echo opt-ins.

    The hosted catalog selector is replaced by `files` before the request reaches the runner, so this
    request has no field for it. It takes no `views` either, since the valid arm always carries all
    three artifacts.
    """

    # This docstring is published as the schema's description, so it must never name the hosted
    # selector field: the runner's OpenAPI declares no such field, not even in prose, and
    # `test_openapi_contract.py` pins the whole document free of that name.

    all_pipes: bool = Field(
        default=False,
        description=(
            "Describe every pipe the closure loads instead of the selected one. The artifact maps are then keyed by every "
            "pipe, and the route never refuses for want of an entry pipe: `pipe_ref` on the valid arm is the requested ref, "
            "else the method's own entry pipe, else `null`."
        ),
    )
    include_files: bool = Field(
        default=False,
        description=(
            "Echo the method's `.mthds` bundles on the valid arm, as a map of file entries in the request's own `files` shape, "
            "each bundle's tree path to its text: the bundles of the tree sent in `files`, whatever entry carried them, or "
            "those of the fetched package's tree for a `method_ref`. Its other files and its dependencies are not echoed. "
            "Absent from the response unless true."
        ),
    )


class PipeIOValidReport(BaseModel):
    """The 200 **valid** arm: the method's three I/O artifacts, with the selection and the runnability facts beside them.

    The three maps share one key set: the resolved `pipe_ref` alone by default, every pipe the
    closure loads under `all_pipes`. Each map is the standard's artifact under its neutral name, and
    for a closure `/validate` also accepts it equals `/validate`'s same-named field restricted to the
    same keys — both routes call the one builder, and both dump without dropping null members.
    `is_valid: true` means what it means on `/resolve`: the closure parsed, loaded and passed static
    validation. No dry run ran; that verdict stays `/validate`'s.
    """

    is_valid: Literal[True] = True
    pipe_ref: str | None = Field(
        ...,
        description=(
            "The qualified `domain.pipe_code` the selection resolved, read back off the resolved pipe and never echoed from "
            "the request. `null` only under `all_pipes` when no pipe was requested and the method has no entry pipe."
        ),
    )
    pipe_io_contracts: PipeIOContracts = Field(..., description="The standard's pipe I/O contracts, keyed by qualified `pipe_ref`.")
    input_form: InputForm = Field(..., description="The standard's input-form descriptors, keyed by qualified `pipe_ref`.")
    output_form: OutputForm = Field(..., description="The standard's output-form descriptors, keyed by qualified `pipe_ref`.")
    default_pipe_ref: str | None = Field(
        ...,
        description=(
            "The method's own entry pipe, the one a run naming no pipe starts at, by the MTHDS protocol's rule: the `main_pipe` "
            "of the `METHODS.toml` at the tree's root, in a domain exporting it, or, in a method with no manifest, the one "
            "`main_pipe` its bundles declare. A stated `null` when the method has no entry pipe, such as one whose manifest "
            "declares no `main_pipe`."
        ),
    )
    pending_signatures: list[str] = Field(
        ...,
        description="The qualified refs of every pipe of the closure still declared as a signature, exactly as on `/validate`.",
    )
    is_runnable: bool = Field(..., description="`not pending_signatures`, exactly as on `/validate`. No dry run backs it.")
    examples: list[str] = Field(
        default_factory=list,
        description=(
            "The example inputs the method's manifest offers for its entry pipe (`default_pipe_ref`): the `examples` of its "
            "`METHODS.toml`, each the tree path of a JSON file of flat inputs in stuff wire form, in the manifest's order. "
            "Listed only when the described pipe (`pipe_ref`) is that entry pipe, since they fill its inputs and no other "
            "pipe's. Empty when the manifest declares none, when the method has no manifest, when the request names "
            "another pipe, or when a request naming its pipe sends a manifest that cannot be read."
        ),
    )
    # Never serialized from the model: the route attaches the echo itself, and only when asked, so the
    # field is absent — not empty, not null — otherwise. Declared here so the published schema names it.
    files: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "The method's `.mthds` bundles, each tree path to its text, a map of file entries as the request's `files` is. "
            "Present only with `include_files: true`."
        ),
    )


# Discriminated 200 response union: a consumer pattern-matches the one mandatory `is_valid`
# field to learn the verdict — the same discipline as `POST /validate` and `POST /resolve`.
PipeIOResponse = Annotated[Union[PipeIOValidReport, CrateInvalidReport], Field(discriminator="is_valid")]


@router.post(
    "/pipe-io",
    response_model=PipeIOResponse,
    # On top of the composite router's shared 401/413/422/500: the refusals of the method's tree it shares with
    # `/resolve` and `/codegen`, a `read_scope` outside the caller's own, the `method_ref` package-not-found 404, a
    # damaged blob a hash entry names, and the Python policy's 501.
    responses={
        403: PROBLEM_403_READ_SCOPE,
        404: PROBLEM_404_METHOD_PACKAGE,
        429: PROBLEM_429_METHOD_FETCHES,
        500: PROBLEM_500_HELD_BLOBS,
        501: PROBLEM_501_RUN_POLICY,
        503: PROBLEM_503_METHOD_FETCH,
    },
    # NOT tagged `x-mthds-protocol`: it carries the standard's artifacts under their neutral names,
    # but the route is a Pipelex API extension, and the flag marks the standard's five operations alone.
)
async def pipe_io(request: Request, request_data: PipeIORequest) -> JSONResponse:
    """Return a method's pipe I/O contracts, input form and output form, with no dry run (Pipelex API extension).

    The method is read as `/validate` reads a method tree and resolves through the static core
    `/resolve` rides, a pipe is selected the way the per-pipe routes select one, and the three
    artifacts are derived with `build_pipe_io_artifacts`, the builder `/validate` and every run call —
    so a call costs one load and one derivation where `/validate` dry-runs every pipe.

    Response contract (the `/validate` discipline):

    - **Valid verdict (200, `is_valid: true`):** the three artifact maps keyed by qualified `pipe_ref`,
      beside `pipe_ref`, `default_pipe_ref`, `pending_signatures`, `is_runnable`, and `files` when
      `include_files` is true.
    - **Invalid verdict (200, `is_valid: false`):** the closure could not be parsed, loaded, or
      statically validated — the crate verdict, carrying no artifact, no selection and no files.
    - **No verdict (non-2xx):** a malformed body and neither or both method selectors are
      request-shape 422s (`request.invalid`); a `files` map that is not a method tree is a 422
      `method.package_invalid`, and hash entries this runner does not hold a 422
      `request.blobs_missing`, as on `/validate`; custom Python on a deployment that is not
      sandbox-hosted is a 501 `pipelex.deployment.custom_code_requires_sandbox`, and a Python
      structure class a 422 `pipelex.deployment.python_structures_refused`; a selection refusal is a
      422 named for its failure, `request.pipe_not_found` for a `pipe_ref` naming no pipe and
      `request.pipe_ambiguous` for a bare code matching several; a request for one pipe naming none,
      over a method with no entry pipe, is the 422 a run of it answers, `request.pipe_unspecified`
      when the method names no pipe to start at, `method.pipe_unresolved` or `method.ref_ambiguous`
      when its manifest's `main_pipe` gives none or several; the `method_ref` fetch outcomes are those of `/resolve` (404,
      422); an artifact that cannot be derived (`PipeIOContractError`) is a 500. All
      `application/problem+json` documents with a registry `code`, via the global handlers.
    """
    outcome = await project_resolved_method(
        request=request,
        request_data=request_data,
        project=lambda resolution: _pipe_io_response(resolution=resolution, request_data=request_data),
    )
    if isinstance(outcome, ValidateBundleError):
        return await invalid_crate_report_response(outcome, view=problem_view_of(request))
    return outcome


class _MethodDefault(NamedTuple):
    """What the method itself says of where it starts: its entry pipe, or None, and the example inputs offered for it."""

    pipe: SelectedPipe | None
    examples: list[str]


def _method_default(*, resolution: ResolvedMethod, request_data: PipeIORequest) -> _MethodDefault:
    """The method's own entry pipe, the one a run naming no pipe starts at, with its manifest's examples.

    A method with no entry is refused as that run is only when this request depends on one: when it names no pipe and
    asks for a single one. With `all_pipes`, or beside a named pipe, the answer states no default instead. A manifest
    that cannot be read refuses every request naming no pipe, and only leaves the default unstated beside a named one,
    which is selected without reading it.
    """
    names_pipe = request_data.pipe_ref is not None
    try:
        manifest = resolution.read_manifest()
    except MethodEntryError:
        if not names_pipe:
            raise
        return _MethodDefault(pipe=None, examples=[])
    examples = list(manifest.examples) if manifest is not None else []
    try:
        return _MethodDefault(pipe=select_default_pipe(method_label=resolution.method_label, manifest=manifest), examples=examples)
    except (MethodEntryError, WorkRefusedError):
        # The work policy refuses only the close names a refusal of the entry would have suggested.
        if not names_pipe and not request_data.all_pipes:
            raise
        return _MethodDefault(pipe=None, examples=examples)


def _pipe_io_response(*, resolution: ResolvedMethod, request_data: PipeIORequest) -> JSONResponse:
    """The valid arm for a resolved method, built in the worker thread that holds its library loaded and current."""
    method_default = _method_default(resolution=resolution, request_data=request_data)
    default_pipe_ref = method_default.pipe.ref if method_default.pipe is not None else None
    # A requested ref is always resolved, and refused when it names nothing. No pipe is selected only under `all_pipes`,
    # whose answer needs none, so a method with no single entry pipe is described all the same.
    selected = select_requested_pipe(pipe_ref=request_data.pipe_ref) if request_data.pipe_ref is not None else method_default.pipe
    pipe_ref = selected.ref if selected is not None else None
    # Under `all_pipes`, the closure's own pipes in load order, the order `/validate`'s report walks.
    described_pipes = get_own_pipes() if request_data.all_pipes or selected is None else [selected.pipe]
    # Raises `PipeIOContractError` when a pipe's input or output JSON Schema cannot be rendered;
    # it reaches the global handler as a no-verdict 500, exactly as on `/validate`.
    # Artifacts the work policy refuses are the method's to make smaller, the invalid verdict `/validate` gives.
    try:
        artifacts = build_pipe_io_artifacts(described_pipes)
    except WorkRefusedError:
        with translate_to_validate_bundle_error():
            raise
    pending_signatures = build_pending_signatures(get_pipe_library().get_pipes_dict())
    report = PipeIOValidReport(
        pipe_ref=pipe_ref,
        pipe_io_contracts=artifacts.pipe_io_contracts,
        input_form=artifacts.input_form,
        output_form=artifacts.output_form,
        default_pipe_ref=default_pipe_ref,
        pending_signatures=pending_signatures,
        is_runnable=not pending_signatures,
        # The examples fill the entry pipe's inputs, so they are offered only beside that pipe, as `pipelex-agent inputs` does.
        examples=method_default.examples if pipe_ref is not None and pipe_ref == default_pipe_ref else [],
    )
    # Dumped as `/validate` dumps its valid arm, never with `exclude_none`: that would strip the
    # contracts' `item_count: null` and break the byte equality with `/validate`'s maps.
    content: dict[str, Any] = report.model_dump(mode="json", serialize_as_any=True, by_alias=True, exclude={"files"})
    if request_data.include_files:
        # Decoded strictly: every bundle loaded, so every bundle is UTF-8 text.
        content["files"] = resolution.request_method.tree.bundle_texts
    return JSONResponse(content=content)
