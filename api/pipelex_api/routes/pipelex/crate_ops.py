"""Shared crate-resolution plumbing for the `/resolve`, `/codegen` and `/pipe-io` routes.

They all take a method the same way `/validate` and the run routes do — a tree sent in `files`, with its
`dependencies` and `resources`, XOR an address-form `method_ref` — read it with the same machinery
(`pipelex_api.routes.pipelex.method_selection`), write it out as a run writes it
(`pipelex_api.method_tree_request.written_method`), and resolve it through the same engine core
(`pipelex.pipeline.resolve_bundle.resolve_crate_from_method_dir`). The resolution is static: a package the method
calls by its address loads only when the request shipped it, in `dependencies` or under a fetched package's
`.mthds/methods/`, and one nothing shipped is the invalid verdict, never a lookup among the methods installed on this
server or a fetch. They speak the same verdict vocabulary as
`POST /validate`: a produced verdict is a 200 discriminated on `is_valid`, with the invalid arm carrying the
structured `errors[]` built by pipelex's one shared builder. This module holds the pieces they share so
the envelopes cannot drift.

The invalid arm here is the *crate* verdict: it deliberately omits `/validate`'s runnability facts
(`pending_signatures`, `is_runnable`) — resolution is static (no dry-run sweep, matching
`pipelex resolve`), so runnability is not part of its vocabulary. The per-pipe route (`/pipe-io`)
rides that same static core: it reads the selected pipe's *declared* IO with no dry-run sweep.

Writing the tree, loading it, projecting the crate and tearing the library down are blocking work, so they run in one
worker thread (`project_resolved_method`), never on the event loop: a slow resolution never stalls the server's other
requests, and the current library, a context variable, is bound, read and cleared in that one thread's context. A
request whose client disconnects before its answer is ready has its work abandoned (`pipelex_api.client_disconnect`).
"""

from collections.abc import Callable
from typing import Literal, NamedTuple, TypeVar

from fastapi import Request
from fastapi.responses import JSONResponse
from mthds.package.manifest.schema import MethodsManifest
from mthds.protocol.problem.models import ProblemItem
from mthds.protocol.problem.registry import CoreCode
from pipelex.core.pipes.declared_item_count_scope import scoped_max_declared_item_count
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    get_required_entry_pipe,
)
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.methods.method_ref import looks_like_method_ref
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.method_entry import loaded_entry_candidates, select_entry
from pipelex.pipeline.resolve_bundle import resolve_crate_from_method_dir
from pipelex.system.caller_identity import scoped_caller_identity
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of
from pydantic import BaseModel, Field

from pipelex_api.client_disconnect import abandon_when_client_disconnects
from pipelex_api.exceptions import RunnerRequestError
from pipelex_api.method_tree_request import RequestMethod, WrittenMethod, manifest_of, written_method
from pipelex_api.routes.pipelex.method_selection import select_request_method
from pipelex_api.routes.pipelex.pipeline import get_request_caller_identity
from pipelex_api.schemas.models import MethodTreeRequest

#: What a route makes of a resolved method, in the worker thread that holds it loaded.
ProjectionT = TypeVar("ProjectionT")

# The `reason` of the `request.unsupported` refusing a registry-form `method_ref`, which no registry here resolves.
REGISTRY_FORM_METHOD_REF_REASON = "registry_form_method_ref"


class GeneratedArtifact(BaseModel):
    """One generated file: its path relative to the client's chosen output root, and its full content."""

    path: str = Field(..., description="Artifact path, relative to the output root the client writes into.")
    content: str = Field(..., description="Complete file content, stamp header included — write verbatim.")


class CrateInvalidReport(BaseModel):
    """The 200 **invalid** arm shared by `/resolve`, `/codegen` and `/pipe-io` — the crate-verdict vocabulary.

    Same discipline as `/validate`'s `InvalidReport`: an invalid library is the *successful
    product* of a diagnostic call (the request was well-formed; the library was not), so it rides
    a 200 discriminated on `is_valid`, carrying the same problem items in `errors` that `/validate`
    emits for the identical failure.
    """

    is_valid: Literal[False] = False
    """Discriminant of the invalid arm (mirrors the valid arms' `Literal[True]`)."""

    errors: list[ProblemItem] = Field(
        default_factory=empty_list_factory_of(ProblemItem),
        description=(
            "One problem item per error, each with its own code, its parameters and its location — non-empty on every "
            "invalid verdict. The items of the verdict's problem, as a refusal's `errors` carry them."
        ),
    )
    message: str = Field(default="MTHDS library could not be resolved", description="Human-readable summary of the verdict.")


async def invalid_crate_report_response(validate_error: ValidateBundleError, *, view: ProblemView) -> JSONResponse:
    """Render a produced "could not resolve" verdict as a 200 `CrateInvalidReport`, in a thread of the method-derivation pool.

    The items are those of the error's problem in the view of the request's reader (`ValidateBundleError.problem_items`,
    one per item of pipelex's one shared builder), and the message is its `detail`, the sentence its code renders, which
    reads the same in every view. `exclude_none` drops each item's unset members, as the standard writes a problem item.
    A verdict of many items takes long to build, the close matches of each missing name among them, so the event loop
    never does, and no slow load holds it up.
    """
    return await run_method_derivation(_invalid_crate_report_response, validate_error=validate_error, view=view)


def _invalid_crate_report_response(*, validate_error: ValidateBundleError, view: ProblemView) -> JSONResponse:
    problem = validate_error.to_problem(view=view)
    invalid_report = CrateInvalidReport(errors=list(problem.errors or []), message=problem.detail)
    return JSONResponse(content=invalid_report.model_dump(mode="json", serialize_as_any=True, by_alias=True, exclude_none=True))


class ResolvedMethod(NamedTuple):
    """A method resolved to its crate: the normalized crate, and the method's trees as the request named them."""

    crate: LibraryCrate
    """The normalized library crate the method's tree resolved to."""

    request_method: RequestMethod
    """The method's tree and its dependency trees, read in full, so a route echoes its bundles without reading it again."""

    method_label: str
    """How the entry rule's messages name the method: as sent in the request, or by the fetched package's address."""

    def read_manifest(self) -> MethodsManifest | None:
        """The `METHODS.toml` at the method tree's root, or None without one.

        A fetched package's manifest and a manifest sent in `files` alike, since both sit at the root of the tree.

        Raises:
            MethodEntryError: The manifest is not UTF-8 text, or not a valid manifest (a 422 `method.package_invalid`).
        """
        return manifest_of(tree=self.request_method.tree, label=f"the method {self.method_label}", root="")


def _resolve_written_method(*, written: WrittenMethod) -> LibraryCrate | ValidateBundleError:
    """The crate of a method written out, or the invalid verdict when it does not resolve."""
    try:
        return resolve_crate_from_method_dir(method_dir=written.method_dir, methods_dirs=written.methods_dirs)
    except ValidateBundleError as validate_error:
        # The produced negative verdict: the core already tore its library down.
        return validate_error


def _project_written_method(
    *,
    request_method: RequestMethod,
    method_label: str,
    project: Callable[[ResolvedMethod], ProjectionT],
) -> ProjectionT | ValidateBundleError:
    """Write the method out, resolve it, hand it to `project` while it is loaded, and release everything: blocking work.

    Runs whole in one worker thread, so the library the core binds as current in this thread's context is the one
    `project` reads and the one torn down here, however `project` exits.
    """
    with written_method(request_method=request_method) as written:
        resolution = _resolve_written_method(written=written)
        if isinstance(resolution, ValidateBundleError):
            return resolution
        try:
            return project(ResolvedMethod(crate=resolution, request_method=request_method, method_label=method_label))
        except ValidateBundleError as validate_error:
            # What `project` finds invalid of the method, such as artifacts the work policy refuses, is its verdict too.
            return validate_error
        finally:
            teardown_current_library()


async def project_resolved_method(
    *,
    request: Request,
    request_data: MethodTreeRequest,
    project: Callable[[ResolvedMethod], ProjectionT],
) -> ProjectionT | ValidateBundleError:
    """Resolve the method the request names into its normalized crate, and return what `project` makes of it.

    The method is read as `/validate` reads it (`select_request_method`), then written out as a run writes it and loaded
    alone as the caller's own library directory, its dependency trees as the packages it ships, in a worker thread of the
    method-load pool (`run_method_load`). `project` runs in that thread with the freshly opened library loaded and
    current, so it can read live pipes, and the written tree held; both are released when it returns or raises. A
    method that does not resolve returns its invalid verdict instead, the `ValidateBundleError` carrying the structured
    validation items, with `project` never called and nothing left loaded.

    Raises (as problem documents): a 422 `request.unsupported` for a registry-form `method_ref`; the refusals of
    `select_request_method`; the address-form fetch and location failures (`MethodRefError` subclasses); and whatever
    `project` raises, such as a selection refusal; and `ClientLeftError` when the client disconnects before the answer
    is ready, the work then abandoned (`pipelex_api.client_disconnect`).
    """
    if request_data.method_ref is not None and not looks_like_method_ref(request_data.method_ref):
        msg = (
            "Registry-form method_ref resolution is not available on this server: no method registry is wired. "
            "Use an address-form reference (a `github.com/...` address, e.g. `github.com/Pipelex/methods/documents@v0.1.0`) "
            "or send the method's tree in `files`."
        )
        raise (
            RunnerRequestError(msg, field="method_ref")
            .with_error_code(CoreCode.REQUEST_UNSUPPORTED)
            .with_params(reason=REGISTRY_FORM_METHOD_REF_REASON)
        )
    # A caller that leaves before the answer is ready takes its work with it: a load still waiting for a thread of the
    # method-load pool is withdrawn, so a burst of requests whose callers gave up leaves no backlog behind it.
    return await abandon_when_client_disconnects(
        request=request, work=_select_and_project(request=request, request_data=request_data, project=project)
    )


async def _select_and_project(
    *,
    request: Request,
    request_data: MethodTreeRequest,
    project: Callable[[ResolvedMethod], ProjectionT],
) -> ProjectionT | ValidateBundleError:
    """Read the method the request names, then resolve and project it in a thread of the method-load pool."""
    selected = await select_request_method(
        request=request, method_ref=request_data.method_ref, resources=request_data.resources, read_scope=request_data.read_scope
    )
    # The load holds every count the method declares to the request's maximum, else the deployment's, as a validation
    # or a run of the same request would: the worker thread reads it from its copy of this context.
    # The caller is read from it too, by the questions the work policy is asked.
    with (
        scoped_caller_identity(caller_identity=get_request_caller_identity(request)),
        scoped_max_declared_item_count(maximum=request_data.max_declared_item_count),
    ):
        return await run_method_load(
            _project_written_method,
            request_method=selected.request_method,
            method_label=selected.method_label,
            project=project,
        )


class SelectedPipe(NamedTuple):
    """The pipe a per-pipe route describes: its resolved qualified ref and the live pipe."""

    ref: str
    """The qualified `domain.pipe_code` actually selected — always qualified, whatever the request spelled."""

    pipe: PipeAbstract
    """The live pipe, read from the library `project_resolved_method` holds loaded + current."""


def select_requested_pipe(*, pipe_ref: str) -> SelectedPipe:
    """The pipe the request names in `pipe_ref`, through the engine's entry lookup, as a run selects its `pipe_code`.

    The returned `ref` is read back off the **resolved pipe**, never echoed from the request: the lookup accepts a
    bare code too (falling back across domains), so a caller that submits `"echo"` must still be told `"smoke.echo"` —
    the valid arms promise a qualified ref, and echoing the request back would quietly break that promise for exactly
    the callers who leaned on the fallback.

    A ref naming no pipe, or a bare code matching pipes in several domains, is an input-domain 422 rather than an
    invalid-crate verdict, since nothing about the *closure* is wrong. It is never the `request.invalid` of a malformed
    request, or a client has no field to tell the two apart: the lookup's own error carries the code the run routes
    answer for the same `pipe_code`, `request.pipe_not_found` or `request.pipe_ambiguous`, with the selector and the
    pipes to choose from as its parameters.

    Must be called from the `project` of `project_resolved_method`, while its library is loaded + current.

    Raises:
        EntryPipeNotFoundError: The ref names no pipe of the closure.
        EntryPipeAmbiguousError: The ref is a bare code matching pipes in several domains.
    """
    the_pipe = get_required_entry_pipe(pipe_code=pipe_ref)
    return SelectedPipe(ref=the_pipe.pipe_ref, pipe=the_pipe)


def select_default_pipe(*, method_label: str, manifest: MethodsManifest | None) -> SelectedPipe:
    """The method's own entry pipe, the one a run of it naming no pipe starts at.

    The rule is the MTHDS protocol's, and the code is the run routes' (`select_entry`, which `select_tree_entry`
    applies for a run): the `main_pipe` of the `METHODS.toml` at the method tree's root, a fetched package's or one sent
    in `files`, in a domain that exports it, and, only in a method with no manifest, the one `main_pipe` its bundles
    declare. It is read here over the bundles the library already holds, so selecting the default parses nothing again.

    A method with no entry raises the run's own refusal, code and parameters included, so a caller is never given the
    signature of a pipe a run would not start at: `request.pipe_unspecified` for a manifest declaring no `main_pipe`, or
    bundles declaring none or several with no manifest, `method.pipe_unresolved` for a manifest `main_pipe` no domain
    exporting it defines, and `method.ref_ambiguous` for one several of them define.

    Must be called from the `project` of `project_resolved_method`, while its library is loaded + current.

    Raises:
        MethodEntryError: The method has no single pipe to start at.
    """
    blueprints = get_library_manager().get_accumulated_blueprints(get_current_library())
    entry = select_entry(candidates=loaded_entry_candidates(blueprints=blueprints), manifest=manifest, method_label=method_label)
    return select_requested_pipe(pipe_ref=entry.pipe_ref)


def teardown_current_library() -> None:
    """Tear down the library the resolution left loaded + current, once its projection is done."""
    library_id = get_current_library_id_or_none()
    clear_current_library()
    if library_id is not None:
        get_library_manager().teardown(library_id=library_id)
