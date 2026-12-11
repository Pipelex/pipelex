"""A method's I/O contracts as one document: the trio `/v1/pipe-io` answers, derived locally.

`pipelex codegen contracts` writes this document, and a host that embeds Pipelex (a plugin generating a project
from a method, for instance) builds it in process through `generate_method_contracts`, the supported entry point.
Both describe every pipe the closure itself declares, which is what the hosted `POST /v1/pipe-io` route answers
under `all_pipes`: the standard's three artifacts, `pipe_io_contracts`, `input_form` and `output_form`, keyed by
qualified `pipe_ref` and derived by `build_pipe_io_artifacts`, the one builder the route, `/validate` and every
run call, so the maps cannot drift from what the hosted plane serves for the same bundle. Beside them sit the
facts a consumer needs to pick a pipe: the method's default pipe, the signatures still pending, whether the
closure is runnable, and whether each pipe is.

The document is rendered deterministically: the pipe maps are ordered by `pipe_ref`, each artifact keeps its
model's field order (an input form keeps its inputs in authored order), and the text follows the projection
corpus's byte discipline (two-space indent, `ensure_ascii` off, one trailing newline). It records the engine
version and the crate fingerprint that produced it, so the same bundle under the same engine version always
renders the same bytes, and a lone file still says where it came from. It is JSON, which carries no comment, so
it is not stamped or locked like the files `codegen types` writes, and `codegen check` does not cover it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from mthds.method_tree.discovery import MANIFEST_NAME, find_manifest_directory
from mthds.method_tree.exceptions import TreeSourceError
from mthds.package.discovery import read_package_manifest_at
from mthds.package.exceptions import ManifestError
from mthds.package.manifest.schema import MTHDS_STANDARD_VERSION
from mthds.protocol.input_form import InputForm
from mthds.protocol.output_form import OutputForm
from mthds.protocol.pipe_io_contracts import PipeIOContracts
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict, Field

from pipelex.cli.exceptions import BundleClosureEmptyError
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    get_own_pipes,
    get_pipe_library,
    get_required_entry_pipe,
    set_current_library,
)
from pipelex.libraries.crate_normalization import normalize_crate
from pipelex.libraries.pipe.exceptions import EntryPipeAmbiguousError, PipeNotFoundError
from pipelex.libraries.pipe.pipe_suggestions import MAIN_PIPE_DECLARATION, close_pipe_refs
from pipelex.methods.package_reason import MethodPackageReason
from pipelex.pipe_signature.signature_walk import collect_signature_refs
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.exceptions import MethodEntryError
from pipelex.pipeline.execution_seams import load_libraries_and_activate
from pipelex.pipeline.method_entry import manifest_refusal_reason
from pipelex.pipeline.validate_bundle import build_pending_signatures
from pipelex.tools.misc.package_utils import get_package_version

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from mthds.package.manifest.schema import MethodsManifest

    from pipelex.libraries.library_crate import LibraryCrate

#: The file name `pipelex codegen contracts` writes when no `--output` is given.
DEFAULT_CONTRACTS_FILE_NAME = "contracts.json"


class MethodContracts(BaseModel):
    """A method's I/O contracts: the standard's three artifacts keyed by `pipe_ref`, with the facts that select a pipe.

    The three artifact maps and `is_runnable_by_pipe` share one key set, every pipe the closure declares, its
    dependency packages' pipes left out. `default_pipe_ref`, `pending_signatures` and `is_runnable` mean what they
    mean on the `/v1/pipe-io` route's valid arm, the method's `METHODS.toml` being the one `find_method_manifest` reads.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    engine_version: str = Field(..., description="The `pipelex` version that derived the document.")
    crate_fingerprint: str = Field(..., description="The semantic hash of the normalized crate the document was derived from.")
    default_pipe_ref: str | None = Field(
        ...,
        description=(
            "The method's own entry pipe, qualified: the `main_pipe` of the method's `METHODS.toml` when it declares one, "
            "else the closure's single declared `main_pipe`. `null` without a manifest `main_pipe` when the closure "
            "declares none, declares several, or declares one that selects no pipe."
        ),
    )
    pending_signatures: list[str] = Field(
        ...,
        description="The qualified refs of every pipe of the closure still declared as a signature, sorted, as on `/validate`.",
    )
    is_runnable: bool = Field(..., description="`not pending_signatures`, as on `/validate`: the closure as a whole can run.")
    is_runnable_by_pipe: dict[str, bool] = Field(
        ...,
        description=(
            "Whether each pipe can run: `false` when the pipe is a signature or reaches one through the pipes it calls, "
            "a dependency package's signature included."
        ),
    )
    pipe_io_contracts: PipeIOContracts = Field(..., description="The standard's pipe I/O contracts, keyed by qualified `pipe_ref`.")
    input_form: InputForm = Field(..., description="The standard's input-form descriptors, keyed by qualified `pipe_ref`.")
    output_form: OutputForm = Field(..., description="The standard's output-form descriptors, keyed by qualified `pipe_ref`.")

    def render(self) -> str:
        """The document as JSON text, byte-stable for a given bundle and engine version.

        Dumped as the `/v1/pipe-io` route dumps its valid arm, never with `exclude_none`, which would strip a
        contract's `item_count: null`, and written with the projection corpus's byte discipline.
        """
        payload = self.model_dump(mode="json", serialize_as_any=True, by_alias=True)
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def build_method_contracts(*, crate: LibraryCrate, manifest: MethodsManifest | None) -> MethodContracts:
    """Derive the contracts document of the library that is loaded and current, whose normalized crate is `crate`.

    Must run inside that library's window, before its teardown: the artifact builders render bundle-defined
    structure classes through the live library. `generate_method_contracts` opens and closes the window itself;
    a caller already holding a loaded library (the `pipelex codegen contracts` command) calls this directly.
    `manifest` is the method's `METHODS.toml`, as `find_method_manifest` reads it, or `None` when it has none: its
    `main_pipe`, when it declares one, is the method's default pipe.

    Raises:
        MethodEntryError: The manifest's `main_pipe` selects no pipe of the closure (`method.pipe_unresolved`), or
            matches pipes in several of its domains (`method.ref_ambiguous`).
        PipeIOContractError: A pipe's input or output JSON Schema cannot be rendered.
    """
    # Derived over the pipes in load order, as `/v1/pipe-io` derives them: the form builders share one
    # description budget across the pipes, so past it the order decides which members read `unknown`.
    # Only the maps are sorted by `pipe_ref`, once derived.
    own_pipes = get_own_pipes()
    artifacts = build_pipe_io_artifacts(own_pipes)
    described_pipes = sorted(own_pipes, key=lambda pipe: pipe.pipe_ref)
    pending_signatures = build_pending_signatures(get_pipe_library().get_pipes_dict())
    return MethodContracts(
        engine_version=get_package_version(),
        crate_fingerprint=crate.fingerprint,
        default_pipe_ref=_default_pipe_ref(crate=crate, manifest=manifest),
        pending_signatures=pending_signatures,
        is_runnable=not pending_signatures,
        is_runnable_by_pipe={pipe.pipe_ref: not collect_signature_refs(pipe=pipe) for pipe in described_pipes},
        pipe_io_contracts={pipe_ref: artifacts.pipe_io_contracts[pipe_ref] for pipe_ref in sorted(artifacts.pipe_io_contracts)},
        input_form={pipe_ref: artifacts.input_form[pipe_ref] for pipe_ref in sorted(artifacts.input_form)},
        output_form={pipe_ref: artifacts.output_form[pipe_ref] for pipe_ref in sorted(artifacts.output_form)},
    )


def generate_method_contracts(*, library_dirs: Sequence[Path]) -> MethodContracts:
    """Load the closure of `library_dirs`, derive its contracts document, and unload it: the in-process entry point.

    This is the supported Python entry point to what `pipelex codegen contracts` writes, for a host that embeds
    Pipelex and wants the document without a subprocess. Pipelex must already be booted; inference is never needed,
    so `Pipelex.make(needs_inference=False)` boots it with no model credentials. Each entry of `library_dirs` is a
    `.mthds` file or a directory of them, resolved as `pipelex codegen types` resolves its paths. When `library_dirs`
    is a single directory, the method's `METHODS.toml` is read as `find_method_manifest` reads it, and its `main_pipe`
    is the default pipe. The library is opened for this call alone: on return, the caller's current library, if any, is current again and the one
    opened here is torn down. Render the result with `MethodContracts.render()` to get the bytes the command writes.

    Raises:
        LibraryLoadingError: The library is structurally invalid (a negative verdict).
        PipeLibraryError: A pipe conflicts across bundles (a negative verdict).
        FileNotFoundError: The closure could not be assembled (no verdict).
        BundleClosureEmptyError: The closure holds no `.mthds` bundle (no verdict).
        MethodEntryError: The method's `METHODS.toml` cannot be read (`method.package_invalid`), or its `main_pipe`
            selects no single pipe of the closure (see `build_method_contracts`).
        PipeIOContractError: A pipe's input or output JSON Schema cannot be rendered.
    """
    expanded_dirs = [library_dir.expanduser() for library_dir in library_dirs]
    previous_library_id = get_current_library_id_or_none()
    # On a failed load the library is torn down and the caller's current library restored before the error leaves.
    library_id = load_libraries_and_activate(expanded_dirs)
    try:
        crate = get_library_manager().get_crate(library_id)
        if crate is None:
            msg = "no .mthds bundles found in the closure."
            raise BundleClosureEmptyError(msg).with_params(method_ref=", ".join(str(library_dir) for library_dir in expanded_dirs))
        # CrateNormalizationError (an internal invariant) is deliberately not caught — it must surface.
        normalized_crate = normalize_crate(crate, mthds_version=MTHDS_STANDARD_VERSION)
        return build_method_contracts(crate=normalized_crate, manifest=find_method_manifest(library_dirs=expanded_dirs))
    finally:
        # Restore the caller's current library first, so the guarantee holds even when the teardown raises.
        if previous_library_id is not None:
            set_current_library(library_id=previous_library_id)
        else:
            clear_current_library()
        get_library_manager().teardown(library_id=library_id)


def find_method_manifest(*, library_dirs: Sequence[Path]) -> MethodsManifest | None:
    """The `METHODS.toml` of the method a closure names, or `None` when it names no single method folder.

    A closure names a method folder when it is exactly one directory. Its method is then rooted, as `pipelex run`
    roots a folder it is handed, at the nearest directory at or above it holding a `METHODS.toml`, the walk stopping
    at a `.git` entry or the file system's root (the standard's manifest discovery), and that manifest is read. A
    closure of one `.mthds` file, of several paths, or of none has no manifest here: a run of a lone file starts at
    its own `main_pipe`, and several roots name no single method.

    Raises:
        MethodEntryError: The manifest found cannot be read (`method.package_invalid`).
    """
    if len(library_dirs) != 1:
        return None
    directory = library_dirs[0].expanduser()
    if not directory.is_dir():
        return None
    try:
        manifest_directory = find_manifest_directory(directory.resolve())
    except TreeSourceError as exc:
        msg = f"Cannot look for the {MANIFEST_NAME} of the method at '{directory}': {exc.message}"
        raise (
            MethodEntryError(msg)
            .with_error_code(CoreCode.METHOD_PACKAGE_INVALID)
            .with_params(reason=MethodPackageReason.MANIFEST_INVALID, path=MANIFEST_NAME)
        ) from exc
    if manifest_directory is None:
        return None
    try:
        return read_package_manifest_at(manifest_directory)
    except ManifestError as exc:
        msg = f"The {MANIFEST_NAME} of the method at '{manifest_directory}' cannot be read: {exc}"
        raise (
            MethodEntryError(msg)
            .with_error_code(CoreCode.METHOD_PACKAGE_INVALID)
            .with_params(reason=manifest_refusal_reason(error=exc), path=MANIFEST_NAME)
        ) from exc


def _default_pipe_ref(*, crate: LibraryCrate, manifest: MethodsManifest | None) -> str | None:
    """The method's own entry pipe, read back qualified off the pipe it selects, or `None`.

    The `/v1/pipe-io` route's selection chain: the manifest's `main_pipe` first, when it declares one, and the chain
    stops there, so one that selects no single pipe is refused rather than falling through to the bundles'
    declarations. Without it, the closure's single declared `main_pipe`, as `pipelex codegen inputs` defaults: a
    closure declaring no `main_pipe`, or several across its domains, has no default, and neither has one whose
    `main_pipe` selects no pipe.

    Raises:
        MethodEntryError: The manifest's `main_pipe` selects no pipe of the closure, or matches pipes in several domains.
    """
    if manifest is not None and manifest.main_pipe:
        return _manifest_main_pipe_ref(main_pipe=manifest.main_pipe)
    candidates = [f"{domain_code}.{domain.main_pipe}" for domain_code, domain in crate.domains.items() if domain.main_pipe]
    if len(candidates) != 1:
        return None
    try:
        return get_required_entry_pipe(pipe_code=candidates[0]).pipe_ref
    except (PipeNotFoundError, EntryPipeAmbiguousError):
        return None


def _manifest_main_pipe_ref(*, main_pipe: str) -> str:
    """The qualified ref of the pipe a manifest's `main_pipe` selects, through the engine's entry lookup, as the route does.

    Raises:
        MethodEntryError: It selects no pipe of the closure, or matches pipes in several of its domains.
    """
    try:
        return get_required_entry_pipe(pipe_code=main_pipe).pipe_ref
    except EntryPipeAmbiguousError as exc:
        candidates = exc.given_params.get("candidates")
        msg = f"The {MANIFEST_NAME} of the method declares the main_pipe '{main_pipe}', which matches pipes in several of its domains: {exc}"
        raise MethodEntryError(msg).with_error_code(CoreCode.METHOD_REF_AMBIGUOUS).with_params(ref=main_pipe, candidates=candidates) from exc
    except PipeNotFoundError as exc:
        own_pipe_refs = sorted(pipe.pipe_ref for pipe in get_own_pipes())
        msg = f"The {MANIFEST_NAME} of the method declares the main_pipe '{main_pipe}', which no pipe of the closure defines."
        raise (
            MethodEntryError(msg)
            .with_error_code(CoreCode.METHOD_PIPE_UNRESOLVED)
            .with_params(pipe=MAIN_PIPE_DECLARATION, missing=main_pipe, candidates=close_pipe_refs(name=main_pipe, pipe_refs=own_pipe_refs))
        ) from exc
