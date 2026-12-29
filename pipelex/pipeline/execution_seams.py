"""Reusable execution seams factored out of ``pipeline_run_setup`` (D2).

Two pure-ish building blocks composed by both the single-run wrapper
(``pipeline_run_setup``) and the batch validation service
(``BundleValidator``, Phase 2):

- :func:`acquire_library` — set the current library, open it, and load
  directories + blueprints into it. Owns its own load-failure teardown (open,
  then load under a ``try``; on failure restore the caller's outer
  current-library and tear the just-opened library down). A refusal of the
  bundle while it loads is the ``ValidateBundleError`` verdict, as on the
  validate path. Returns the ``library_id`` plus the bundle's qualified
  ``main_pipe`` (when an ``mthds_contents`` bundle declares one), leaving pipe
  resolution to the caller. :func:`acquire_library_async` is its twin for
  asynchronous code, which loads in a worker thread, never on the event loop.
- :func:`prepare_pipe_job` — build a :class:`PipeJob` against an already-open
  library: working memory (user inputs, mock inputs, file-input preparation),
  run params, job metadata, and the library crate. **Pure**: no pipeline-manager
  registration, no report-registry open, no telemetry, no graph-tracer open, no
  library mutation.
"""

from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from mthds.protocol.pipeline_inputs import PipelineInputs

from pipelex import log
from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.concepts.file_format_sites import FileFormatReceiver, input_file_format_sites
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.method_trees.file_references import BundleFileOrigin
from pipelex.core.pipes.dry_run_mock_threads import run_dry_run_mock_build
from pipelex.core.pipes.pattern_search_budgets import run_input_pattern_searches
from pipelex.core.pipes.run_input_threads import run_input_work
from pipelex.interpreter_hub import (
    clear_current_library,
    get_concept_library,
    get_current_library_id_or_none,
    get_library_manager,
    resolve_library_dirs,
    set_current_library,
)
from pipelex.kernel.memory_ops import shape_inputs
from pipelex.libraries.bundle_resources import check_submitted_files
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.libraries.method_trees import ensure_bundle_text_as_listed
from pipelex.libraries.pipe.pipe_suggestions import declared_pipe_refs
from pipelex.methods.fetch_on_miss import fetching_off_the_load
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.dry_run_read_stand_ins import make_read_stand_ins
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_params import VariableMultiplicity
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipeline.blueprint_selection import select_primary_blueprint
from pipelex.pipeline.doc_gen_template_bindings import check_doc_gen_template_bindings
from pipelex.pipeline.doc_gen_template_inputs import check_doc_gen_template_inputs
from pipelex.pipeline.file_input_consumers import FileInputConsumer, check_file_inputs_against_consumers, walk_file_inputs
from pipelex.pipeline.input_normalizer import collect_file_inputs, holds_file_inputs, prepare_run_file_inputs
from pipelex.pipeline.validate_bundle_translation import (
    reporting_host_library_faults,
    translate_to_validate_bundle_error,
    withholding_host_library_files,
)
from pipelex.runtime_hub import get_optional_document_converter, resolve_effective_run_mode
from pipelex.system.configuration.configs import PipelineExecutionConfig
from pipelex.system.job_metadata import JobMetadata, OtelContext, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.read_stand_ins import ReadStandIns, get_read_stand_ins
from pipelex.system.run_extras import validate_run_extras
from pipelex.system.storage_scope import validate_read_scope, validate_storage_scope, validate_storage_scope_within_read_scope
from pipelex.system.template_bindings import TemplateBinding, validate_template_bindings
from pipelex.tools.misc.file_utils import reject_bare_str_or_path

if TYPE_CHECKING:
    from pipelex.core.method_trees.tree_bundle import TreeBundle
    from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
    from pipelex.system.entry_file_reads import EntryFileRead
    from pipelex.system.trace_context import TraceContext


def _resolved_bundle_uris(*, bundle_uris: Sequence[str]) -> list[Path]:
    """Each bundle URI as a path on this host: resolved, or as written when it cannot be resolved."""
    resolved_uris: list[Path] = []
    for uri in bundle_uris:
        try:
            resolved_uris.append(Path(uri).resolve())
        except (OSError, RuntimeError):
            resolved_uris.append(Path(uri))
    return resolved_uris


def acquire_library(
    library_id: str,
    *,
    library_dirs: list[str] | None = None,
    mthds_contents: list[str] | None = None,
    bundle_uris: list[str] | None = None,
    library_dirs_are_callers: bool = False,
    methods_dirs: list[Path] | None = None,
    submitted_files: Mapping[str, bytes] | None = None,
    tree_listing: MethodTreeListing | None = None,
) -> tuple[str, str | None]:
    """Set the current library, open it, and load dirs + blueprints into it.

    Owns its own load-failure teardown: open then load under a ``try``; on any
    failure (including ``BaseException`` such as ``asyncio.CancelledError``),
    restore the caller's outer current-library and tear the just-opened library
    down before re-raising — so a failed load never leaks a ``Library``. On
    success the library is left open and current for the caller to use.

    **A refusal of the bundle is the validation verdict.** The parse of ``mthds_contents`` and their
    load run inside ``translate_to_validate_bundle_error``, the one translation the validate path
    uses, so a run on an invalid bundle is refused before any pipe runs with the ``ValidateBundleError``
    and the same located ``validation_errors`` validating that bundle gives, instead of the raw class
    of whichever check refused it. What the translation leaves raw stays raw: a fault of the tool or
    its environment, a security refusal, and a ``PipeNotFoundError``. No source is threaded onto the
    contents here, so their items carry none: a hosted run request names no file, and giving a
    blueprint a source also changes where its address-based dependencies are searched for. A package
    the bundle depends on by address still loads from its install directory inside this translation,
    exactly as on the in-memory validate path, and its refusals name its bundles by the package's
    address and their path inside it, never by that directory. Beside a host's library directories,
    the verdict names none of their files either (``withholding_host_library_files``).

    ``library_dirs_are_callers`` says whose ``library_dirs`` are. On a local run they are the
    caller's own (a CLI's ``-L``, the directory of the bundle being run), so a refusal while loading
    them is the caller's invalid bundle too, reported as ``validate`` reports it. On a host they are
    the host's (installed libraries, a temporary directory of shipped Python): a fault there is not
    the caller's to fix and its paths are not the caller's to read, so by default they load untranslated.

    ``methods_dirs`` are directories laid out like ``.mthds/methods/`` holding the packages the caller ships with the
    ``mthds_contents`` or with the method of its own ``library_dirs`` (on a host, the dependency trees a request carries
    beside its method's tree). An address-based reference of those bundles is looked up there first, before the
    installed stores and fetch-on-miss, and a package found there is never installed; the bundles of a package are
    named by its address, never by these directories.

    ``bundle_uris``, parallel to ``mthds_contents``, name the files on this host the caller read them from, such as the
    bundle file a CLI runs. A bundle already loaded from the library directories under that path is skipped, and one
    whose file exists is loaded as read from it: its steps read beside it, such as a ``PipeDocGen`` step's
    ``template_file``, and an address-based reference is searched for in a ``.mthds/methods/`` directory above it, as
    when its directory loads. They are the host's own paths, never a label a remote caller sends: a server passes none.
    Every other content belongs to no method tree and reads only the files submitted with it, so a step naming a file
    none of them could be keyed by, such as one through a ``..`` segment, is refused when its blueprint validates.

    ``submitted_files`` are the files submitted with the ``mthds_contents`` that their steps read, such as a
    ``PipeDocGen`` step's ``template_file``, keyed by canonical bundle-relative path. The library holds them before the
    contents load, as files of the tree the contents sit at the root of, and the run's crate names that tree by its
    digest. A file none of the contents' steps names is refused with a ``BundleResourceNotNamedError``.

    ``tree_listing`` is the run's listing of the method trees it reads, made by a caller that listed them first, such as
    a CLI that resolved the folder or the bundle file it runs, or a server that checked the requirements of the method it
    holds: the directories and the bundle files load from the trees it holds, listing through it only what nobody listed
    yet, so the run lists each tree once and the tree whose digest it records is the tree it loaded. ``None`` makes one
    listing for this load, which the directories and the contents share.

    Returns the ``library_id`` and the bundle's qualified ``main_pipe`` ref
    (``domain.pipe_code``) when an ``mthds_contents`` bundle declares one, else
    ``None``. Pipe resolution is the caller's responsibility.

    The load runs on the calling thread, so asynchronous code calls :func:`acquire_library_async` instead.
    """
    _ensure_submitted_files_accompany_contents(mthds_contents=mthds_contents, submitted_files=submitted_files)
    with _acquiring_library(library_id=library_id) as acquired_id:
        qualified_main_pipe = _load_acquired_library(
            library_id=acquired_id,
            library_dirs=library_dirs,
            mthds_contents=mthds_contents,
            bundle_uris=bundle_uris,
            library_dirs_are_callers=library_dirs_are_callers,
            methods_dirs=methods_dirs,
            submitted_files=submitted_files,
            tree_listing=tree_listing,
        )
    return acquired_id, qualified_main_pipe


async def acquire_library_async(
    library_id: str,
    *,
    library_dirs: list[str] | None = None,
    mthds_contents: list[str] | None = None,
    bundle_uris: list[str] | None = None,
    library_dirs_are_callers: bool = False,
    methods_dirs: list[Path] | None = None,
    submitted_files: Mapping[str, bytes] | None = None,
    tree_listing: MethodTreeListing | None = None,
) -> tuple[str, str | None]:
    """:func:`acquire_library` for asynchronous code: the same library, loaded in a worker thread, off the event loop.

    A load is blocking work that can take long: it reads and hashes the method's files, judges its ``requirements.txt``
    through the package-offer factory of the deployment's PipeFunc sandbox, which may resolve the requirements, and
    reads the methods installed on this host or fetches a package the bundles call by address. On the event loop, it
    would hold up every other request or activity it serves for as long as it takes.

    The library is opened and made current here, in the caller's context, where it stays current on success, and the
    loads run in the worker thread, which reads that binding from its copy of the context. Their refusals are translated
    there, while the library is still open and current, as :func:`acquire_library` translates them. On a failure, a
    cancellation included, the caller's outer current library is restored and the library torn down, once the worker
    thread has ended.

    A package the bundles call by address that this host must fetch is fetched off the method-load thread
    (`fetching_off_the_load`): the load stops before fetching, its library is torn down, the packages are fetched in the
    fetch pool, and the library is acquired again, finding them installed.
    """
    _ensure_submitted_files_accompany_contents(mthds_contents=mthds_contents, submitted_files=submitted_files)

    async def acquire_once() -> tuple[str, str | None]:
        with _acquiring_library(library_id=library_id) as acquired_id:
            qualified_main_pipe = await run_method_load(
                _load_acquired_library,
                library_id=acquired_id,
                library_dirs=library_dirs,
                mthds_contents=mthds_contents,
                bundle_uris=bundle_uris,
                library_dirs_are_callers=library_dirs_are_callers,
                methods_dirs=methods_dirs,
                submitted_files=submitted_files,
                tree_listing=tree_listing,
            )
        return acquired_id, qualified_main_pipe

    return await fetching_off_the_load(load=acquire_once)


def _ensure_submitted_files_accompany_contents(*, mthds_contents: list[str] | None, submitted_files: Mapping[str, bytes] | None) -> None:
    if submitted_files and not mthds_contents:
        msg = "submitted_files accompany mthds_contents: a bundle loaded from a directory reads the files of its method tree"
        raise PipelexUnexpectedError(msg)


@contextmanager
def _acquiring_library(*, library_id: str) -> Generator[str, None, None]:
    """Open the library and make it current for the block, which loads it; on any failure, restore and tear it down.

    Yields the id the library was opened under. A failure of the block, ``BaseException`` such as
    ``asyncio.CancelledError`` included, restores the caller's outer current library and tears the library down before
    it propagates, so a failed load never leaks a ``Library``. On success the library is left open and current.
    """
    library_manager = get_library_manager()
    prev_library_id = get_current_library_id_or_none()
    # Adopt the canonical id open_library keyed the Library under: when given a falsy library_id it
    # generates a fresh uuid. Returning/tearing down the passed-in id instead would, for library_id="",
    # route teardown("") past LibraryManager.teardown's `if library_id:` guard and tear down ALL libraries.
    library_id, _ = library_manager.open_library(library_id=library_id)
    success = False
    try:
        set_current_library(library_id=library_id)
        yield library_id
        success = True
    finally:
        if not success:
            # Restore the caller's outer current-library FIRST so the safety guarantee holds even when
            # teardown raises; route the "no outer was set" case through clear_current_library.
            if prev_library_id is not None:
                set_current_library(library_id=prev_library_id)
            else:
                clear_current_library()
            library_manager.teardown(library_id=library_id)


def _load_acquired_library(
    *,
    library_id: str,
    library_dirs: list[str] | None,
    mthds_contents: list[str] | None,
    bundle_uris: list[str] | None,
    library_dirs_are_callers: bool,
    methods_dirs: list[Path] | None,
    submitted_files: Mapping[str, bytes] | None,
    tree_listing: MethodTreeListing | None,
) -> str | None:
    """Load the directories and the contents into the library :func:`acquire_library` opened and made current.

    Blocking work, run on the calling thread by :func:`acquire_library` and in a worker thread by
    :func:`acquire_library_async`. Returns the bundle's qualified ``main_pipe``, or ``None``.
    """
    library_manager = get_library_manager()
    # One listing for the whole load: the directories' trees and a bundle file's own tree are each listed once.
    listing = tree_listing if tree_listing is not None else MethodTreeListing()
    effective_dirs, source_label = resolve_library_dirs(library_dirs)
    if effective_dirs:
        effective_dirs_desc = ", ".join(str(dir_path) for dir_path in effective_dirs)
        log.verbose(f"Loading libraries from {len(effective_dirs)} directory(ies) ({source_label}): {effective_dirs_desc}")
        # The caller's directories refuse as their invalid bundle; a host's report a tree it cannot list, or a method
        # that refuses to load, as its own fault.
        library_dirs_translation: AbstractContextManager[None] = (
            translate_to_validate_bundle_error() if library_dirs_are_callers else reporting_host_library_faults()
        )
        with library_dirs_translation:
            library_manager.load_libraries(library_id=library_id, library_dirs=effective_dirs, methods_dirs=methods_dirs, tree_listing=listing)
    else:
        log.verbose(f"No library directories to load ({source_label})")

    qualified_main_pipe: str | None = None
    if mthds_contents:
        # Beside a host's library directories, the verdict names none of their files, which are paths on the host.
        host_library_withholding: AbstractContextManager[None] = (
            nullcontext() if library_dirs_are_callers else withholding_host_library_files(library_dirs=effective_dirs, caller_contents=mthds_contents)
        )
        with host_library_withholding, translate_to_validate_bundle_error(), listing.loading():
            # The file on this host each content was read from, where the caller names one that exists: that bundle
            # is the file's, whose steps find the files they name in its method tree. Every other content belongs to
            # no tree, and its steps read only the files submitted with it, so its blueprint validates under that rule.
            resolved_uris = _resolved_bundle_uris(bundle_uris=bundle_uris or [])
            host_bundle_files: list[Path | None] = [uri if uri.is_file() else None for uri in resolved_uris] or [None] * len(mthds_contents)
            all_blueprints = [
                MthdsParser.make_pipelex_bundle_blueprint(
                    mthds_content=content,
                    file_origin=BundleFileOrigin.SUBMITTED_FILES if host_bundle_file is None else BundleFileOrigin.METHOD_TREE,
                )
                for content, host_bundle_file in zip(mthds_contents, host_bundle_files, strict=True)
            ]
            if submitted_files:
                check_submitted_files(blueprints=all_blueprints, submitted_files=submitted_files)
                library_manager.add_submitted_files(library_id=library_id, submitted_files=submitted_files)
            if not library_dirs_are_callers:
                # A refusal the caller reads offers the pipes of the bundles it sent, never the host's.
                library_manager.get_library(library_id=library_id).pipe_library.set_caller_pipe_refs(
                    pipe_refs=declared_pipe_refs(blueprints=all_blueprints)
                )

            # Filter out blueprints whose URIs are already loaded (e.g. via PIPELEXPATH), and record the file on this
            # host each of the others was read from, so its steps read beside it as when its directory loads.
            blueprints_to_load: list[PipelexBundleBlueprint] = list(all_blueprints)
            if bundle_uris:
                current_library = library_manager.get_library(library_id=library_id)
                blueprints_to_load = []
                for blueprint, content, uri, resolved_uri, host_bundle_file in zip(
                    all_blueprints, mthds_contents, bundle_uris, resolved_uris, host_bundle_files, strict=True
                ):
                    # A content read from a file on this host was read before this load, at a moment of its reader's:
                    # it is the bundle the run loads only when it is the text of the file the run's listing hashed, the
                    # file a library directory's load read when that load read it.
                    if resolved_uri in current_library.loaded_mthds_paths:
                        loaded_tree_bundle = _loaded_tree_bundle(library_id=library_id, bundle_file=resolved_uri)
                        if host_bundle_file is not None and loaded_tree_bundle is not None:
                            ensure_bundle_text_as_listed(tree_bundle=loaded_tree_bundle, mthds_content=content)
                        log.verbose(f"Bundle '{uri}' was skipped, already loaded from library directories")
                    else:
                        if host_bundle_file is not None:
                            tree_bundle = listing.lone_file_bundle(bundle_file=host_bundle_file)
                            ensure_bundle_text_as_listed(tree_bundle=tree_bundle, mthds_content=content)
                            blueprint.mark_read_from_host_file(bundle_file=host_bundle_file)
                            blueprint.place_in_tree(tree_bundle=tree_bundle)
                        blueprints_to_load.append(blueprint)

            if blueprints_to_load:
                library_manager.load_from_blueprints(
                    library_id=library_id, blueprints=blueprints_to_load, methods_dirs=methods_dirs, tree_listing=listing
                )

        # Qualify main_pipe with domain to avoid ambiguity when multiple domains define pipes with
        # the same code — via the one shared selection rule (first declaring main_pipe, else first).
        qualified_main_pipe = select_primary_blueprint(all_blueprints).main_pipe_ref
    return qualified_main_pipe


def _loaded_tree_bundle(*, library_id: str, bundle_file: Path) -> "TreeBundle | None":
    """The bundle a load of the library read from `bundle_file`, resolved, as a member of its tree, or None when none did."""
    for blueprint in get_library_manager().get_accumulated_blueprints(library_id):
        tree_bundle = blueprint.tree_bundle
        if tree_bundle is None or tree_bundle.tree_path is None:
            continue
        try:
            if tree_bundle.location.resolve() == bundle_file:
                return tree_bundle
        except (OSError, RuntimeError):
            continue
    return None


def load_libraries_and_activate(library_dirs: Sequence[str | Path] | None = None) -> str:
    """Open a fresh library, set it current, resolve + load ``library_dirs``, and leave it loaded.

    The single public entry for the open/set/load ceremony that ``Pipelex.make`` deliberately does
    **not** perform (``make`` only records default dirs). Returns the new ``library_id``; the library
    stays open and current for the caller to query or sweep (e.g. via
    :meth:`BundleValidator.validate_current_library`). Delegates to :func:`acquire_library` for the
    tested open + set-current + load + load-failure teardown, dropping the bundle ``main_pipe`` element
    that directory-loading callers do not need.

    ``library_dirs`` follows the standard 3-tier resolution (see :func:`resolve_library_dirs`): ``None``
    falls back to the instance defaults / ``PIPELEXPATH``; an explicit ``[]`` disables loading. A bare
    ``str``/``Path`` (a single directory) is rejected — wrap it in a list.
    """
    reject_bare_str_or_path(library_dirs, param_name="library_dirs")
    library_id, _ = acquire_library(
        library_id="",
        library_dirs=[str(lib_dir) for lib_dir in library_dirs] if library_dirs is not None else None,
    )
    return library_id


def _declares_an_input_taking_any_file(*, pipe: PipeAbstract) -> bool:
    """Whether the pipe declares an input a run may fill with a file although its mock is none.

    A `native.Anything` input takes any value and a `Dynamic` one keeps whatever it is given, a document or an image
    included, yet their mocks are a text and a dynamic content. A dry run on mock inputs walks for such a pipe as for one
    whose mocks hold a file, so a validation refuses a method past the walk's budget as its first run with files would.
    """
    for named_stuff_spec in pipe.inputs.named_stuff_specs:
        concept = named_stuff_spec.concept
        if NativeConceptCode.is_dynamic_concept(concept_code=concept.code) or not concept.declares_a_structure_class:
            return True
    return False


async def prepare_pipe_job(
    pipe: PipeAbstract,
    *,
    library_id: str,
    execution_config: PipelineExecutionConfig,
    pipe_run_mode: PipeRunMode,
    pipeline_run_id: str,
    user_id: str,
    storage_scope: str,
    read_scope: str | None,
    extras: dict[str, str] | None = None,
    method_id: str | None = None,
    method_address: str | None = None,
    capture_pipe_codes: bool | None = None,
    max_declared_item_count: int | None = None,
    max_loop_turns: int | None = None,
    template_bindings: list[TemplateBinding] | None = None,
    inputs: PipelineInputs | WorkingMemory | None = None,
    search_scope: str | None = None,
    trace_context: "TraceContext | None" = None,
    otel_context: OtelContext | None = None,
    output_name: str | None = None,
    output_multiplicity: VariableMultiplicity | None = None,
    dynamic_output_concept_ref: str | None = None,
    request_id: str | None = None,
    is_mock_usage: bool = False,
    inputs_base_dir: Path | None = None,
) -> PipeJob:
    """Build a :class:`PipeJob` for ``pipe`` against an already-open library.

    Pure: assembles working memory (user inputs, mock inputs when
    ``execution_config.is_mock_inputs``, file-input identification and optional relocation), run
    params, job metadata, and the library crate. Performs no pipeline-manager
    registration, no report-registry open, no telemetry, no graph-tracer open,
    and no library mutation. ``trace_context`` / ``otel_context`` are created by
    the caller and threaded onto the job metadata. ``is_mock_usage`` is the single-writer
    point onto :attr:`CogtRunParams.is_mock_usage` — the internal DRY sub-flag that makes the
    dry LLM leaves report non-zero synthetic usage so the cost report renders (DRY-only;
    rejected on a LIVE run).

    A keyless boot (``Pipelex.make(needs_inference=False)``) forces the run to DRY (eng review
    D4): the backend still dispatches normally and the cogt leaf mocks, so a keyless Temporal
    submitter exercises the real distribution machinery at zero spend. The flag is resolved by
    ``PipeRunParamsFactory.make_run_params`` (the single writer of ``run_mode``), so it covers
    every entry point that builds run params, not just this one.

    ``read_scope`` bounds what the run may read (see :mod:`pipelex.tools.uri.uri_read_scope`). It is
    required, ``None`` for an unscoped run, and it rides the job metadata to every leaf. Here it also
    gates the two reads the input seam makes itself: a CSV input read while shaping, and a local file
    read or uploaded by the file-input preparation, which on a scoped run is refused instead, naming the input.
    """
    # Validate the scope HERE, before anything composes a storage key from it.
    #
    # `JobMetadata` validates it too, and that is where the invariant is
    # documented — but it is constructed BELOW the data-url normalization, which
    # writes `{storage_scope}/assets/...` to real storage. So an unvalidated
    # scope carrying `..` reached the storage provider and escaped the tenant,
    # and the validator that was supposed to prevent it ran afterwards on a
    # value whose damage was already done. Ordering, not absence, was the defect.
    #
    # This is deliberately not a "second gate": it is the FIRST one on this path.
    storage_scope = validate_storage_scope(value=storage_scope)

    # The read scope too, and its relation to the storage scope, for the same
    # reason: the shaping and the normalization below read on its authority,
    # and `RunMetadata` is only built after them.
    if read_scope is not None:
        read_scope = validate_read_scope(value=read_scope)
    validate_storage_scope_within_read_scope(storage_scope=storage_scope, read_scope=read_scope)

    # And the extras beside it, for the same reason: `RunMetadata` is built at
    # the bottom of this function, below the data-url normalization that writes
    # to real storage, so validating only there refuses a malformed mapping
    # after the run has already put bytes in a bucket. `pipeline_run_setup`
    # validates earlier still — this is the first gate for the callers that
    # reach this seam directly (`bundle_validator`, `dry_run_in_process`).
    extras = validate_run_extras(value=extras or {})
    # And the template bindings, for the same reason: refused before anything is read or written on their account.
    template_bindings = validate_template_bindings(value=template_bindings or [])

    working_memory: WorkingMemory | None = None

    # First, process user-provided inputs. Empty PipelineInputs is falsy and behaves like no inputs.
    if inputs:
        if isinstance(inputs, WorkingMemory):
            working_memory = inputs
        else:
            # Thread the pipe's declared inputs so each value is shaped top-down against the
            # signature (Smart Inputs). `pipe.inputs` is the method-boundary contract — the same
            # source the Optionals pass reads below — not the aggregated `needed_inputs()`. Through
            # the kernel op so the interpreter and a programmatic caller shape inputs identically.
            # Off the event loop, with the pattern searches of the structured inputs' fields charged to one budget for
            # the run's inputs: the caller's values decide how long they take.
            with run_input_pattern_searches():
                working_memory = await run_input_work(
                    shape_inputs,
                    inputs=inputs,
                    concept_provider=get_concept_library(),
                    input_specs=pipe.inputs,
                    search_scope=search_scope,
                    inputs_base_dir=inputs_base_dir,
                    read_scope=read_scope,
                )

    # If mock inputs is enabled, generate mock data for missing required inputs.
    read_stand_ins: ReadStandIns | None = None
    if execution_config.is_mock_inputs:
        # A dry run on mock inputs reads the addresses in the inputs the caller gave, here before the mocks join them, and has
        # stand-ins for the others. A validation opened its own stand-ins around this setup.
        is_dry_run = resolve_effective_run_mode(requested=pipe_run_mode, is_mock_usage=is_mock_usage).is_dry
        if is_dry_run and get_read_stand_ins() is None:
            read_stand_ins = make_read_stand_ins(given_inputs=working_memory)

        needed_inputs_spec = pipe.needed_inputs()
        needed_inputs_for_factory = WorkingMemoryFactory.convert_to_working_memory_format(needed_inputs_spec=needed_inputs_spec)
        # In the order the pipe declares them, which their mocks increase in: a controller's needs come in the order its pipes read them.
        declared_names = pipe.inputs.declared_names
        needed_inputs_for_factory.sort(
            key=lambda spec: declared_names.index(spec.variable_name) if spec.variable_name in declared_names else len(declared_names)
        )

        # Filter out inputs that were already provided by the user.
        if working_memory:
            provided_names = set(working_memory.root.keys())
            missing_inputs = [spec for spec in needed_inputs_for_factory if spec.variable_name not in provided_names]
        else:
            missing_inputs = needed_inputs_for_factory
            working_memory = WorkingMemoryFactory.make_empty()

        if missing_inputs:
            # Off the event loop: a caller's concept structures decide how long the mocks take to build.
            mock_memory = await run_dry_run_mock_build(WorkingMemoryFactory.make_mock_inputs, needed_inputs=missing_inputs)
            for name, stuff in mock_memory.root.items():
                working_memory.add_new_stuff(name=name, stuff=stuff)

    # Optional method inputs (D5): each declared-optional input the caller omitted starts as a
    # recorded not-provided absence instead of a bare missing key. Runs after mock filling so the
    # dry-run sweep stays all-present (D6) — a mocked optional slot gets no record. The marker is
    # read from the pipe's OWN declared inputs — the method-boundary contract — not from
    # ``needed_inputs()``, whose aggregation carries a controller's children markers.
    omitted_optional_specs = [
        named_stuff_spec
        for named_stuff_spec in pipe.inputs.named_stuff_specs
        if named_stuff_spec.presence.is_optional
        and (
            working_memory is None
            or (
                working_memory.get_optional_stuff(named_stuff_spec.variable_name) is None
                # A slot already resolved as a recorded absence was NOT omitted — re-recording
                # would downgrade its provenance to a fresh not-provided.
                and working_memory.get_optional_absence(named_stuff_spec.variable_name) is None
            )
        )
    ]
    if omitted_optional_specs:
        if working_memory is None:
            working_memory = WorkingMemoryFactory.make_empty()
        for named_stuff_spec in omitted_optional_specs:
            working_memory.record_absence(
                AbsenceRecord(
                    variable_name=named_stuff_spec.variable_name,
                    kind=AbsenceKind.NOT_PROVIDED,
                    reason=f"optional input '{named_stuff_spec.variable_name}' was not provided by the caller",
                )
            )

    # Which steps read each file input is found by walking the entry pipe, for both checks below. The walk depends on the
    # method alone, never on the input values, so it runs before anything is stored: a method whose walk passes its
    # budget is refused before any of its inputs is relocated. It is blocking work that grows with the method, done in a
    # worker thread of the method-derivation pool, where the run's library is current. A dry run on mock inputs walks
    # too, though it reads no file: a validation then refuses a method past the budget as its first run with files would.
    consumers_by_slot: dict[str, list[FileInputConsumer]] = {}
    receivers_by_slot: dict[str, list[FileFormatReceiver]] = {}
    if working_memory and (holds_file_inputs(working_memory) or (execution_config.is_mock_inputs and _declares_an_input_taking_any_file(pipe=pipe))):
        file_input_walk = await run_method_derivation(walk_file_inputs, pipe)
        consumers_by_slot = file_input_walk.consumers_by_slot
        receivers_by_slot = file_input_walk.receivers_by_slot

    # Establish the format of every image and document input, which runs whether or not relocation is
    # configured, and relocate them to storage with a public_url when it is. Mock inputs are skipped:
    # they are placeholders, not files.
    # What the setup read of each file the caller gave, which the run's metadata carries to every later judgment of the
    # same file, in whichever process (`pipelex.system.entry_file_reads`); `None` when the setup prepares no file.
    entry_file_reads: list[EntryFileRead] | None = None
    if working_memory and not execution_config.is_mock_inputs:
        prepared_file_inputs = await prepare_run_file_inputs(
            working_memory=working_memory,
            storage_scope=storage_scope,
            read_scope=read_scope,
            is_relocation_enabled=execution_config.is_normalize_data_urls_to_storage,
            is_dry_run=resolve_effective_run_mode(requested=pipe_run_mode, is_mock_usage=is_mock_usage).is_dry,
            # A file read at setup is checked against its slot's file formats: the slot's own list, else its concept's,
            # and for a file a structured input holds, the formats of the field holding it.
            file_format_sites=input_file_format_sites(input_specs=pipe.inputs),
            # And against the slot of each step certain to run that receives it and states formats of its own.
            file_format_receivers=receivers_by_slot,
        )
        working_memory = prepared_file_inputs.working_memory
        entry_file_reads = prepared_file_inputs.entry_file_reads
        file_inputs = collect_file_inputs(working_memory)
        # Refuse the run now, rather than at the step that would fail mid-run, when a file input is
        # certain to reach a pipe whose model cannot read its format.
        # A run given no file has nothing to check, so it waits for no thread.
        foreseen_conversions = (
            await run_method_derivation(
                check_file_inputs_against_consumers,
                consumers_by_slot=consumers_by_slot,
                file_inputs=file_inputs,
                can_convert_documents=get_optional_document_converter() is not None,
            )
            if file_inputs
            else []
        )
        # Setup only says it: each step decides again when it runs, and converts then.
        for foreseen_conversion in foreseen_conversions:
            log.info(
                "A step will read an Office file as its PDF",
                fields={
                    "input_path": foreseen_conversion.input_path,
                    "pipe_code": foreseen_conversion.pipe_code,
                    "format_key": foreseen_conversion.format_key,
                    "reason": foreseen_conversion.reason,
                },
            )
        # The templates the run supplies to its PipeDocGen steps are known now, before any step starts: each is checked
        # against its engine's template checker, and one that does not fit refuses the run as the caller's.
        await check_doc_gen_template_inputs(consumers_by_slot=consumers_by_slot, working_memory=working_memory, read_scope=read_scope)

    # The files the host binds to the template roles of the run's PipeDocGen steps are checked now, before any step starts,
    # against every step naming a bound role: a step prints on its bound file only when this check found it fit.
    template_binding_checks = await check_doc_gen_template_bindings(template_bindings=template_bindings, read_scope=read_scope)

    # Build the library crate from all accumulated blueprints for Temporal dispatch.
    library_crate = get_library_manager().get_crate(library_id=library_id)
    # The run records the method it ran twice over: the digest of the tree its pipe was read from, which changes with
    # any byte of it, and the crate's fingerprint, which changes only with the meaning of its concepts and pipes.
    tree_bundle_ref = library_crate.tree_bundles.get(pipe.pipe_ref) if library_crate is not None else None

    job_metadata = JobMetadata(
        run_metadata=RunMetadata(
            user_id=user_id,
            storage_scope=storage_scope,
            read_scope=read_scope,
            pipeline_run_id=pipeline_run_id,
            request_id=request_id,
            # Already normalized to a mapping and validated at the top of this
            # function; the parameter stays nullable only so every existing call
            # site can keep omitting it.
            extras=extras,
            # The run's method and its pipe-code setting, as the host stated them (`pipeline_run_setup` says what each is).
            method_id=method_id,
            method_address=method_address,
            capture_pipe_codes=capture_pipe_codes,
            # The maximum declared item count the host stated for this run, which every pipe run holds in force.
            max_declared_item_count=max_declared_item_count,
            # The host's template bindings, and this setup's verdict on each bound file for each step naming its role.
            template_bindings=template_bindings,
            template_binding_checks=template_binding_checks,
            entry_file_reads=entry_file_reads,
            method_tree_digest=tree_bundle_ref.tree_digest if tree_bundle_ref is not None else None,
            crate_fingerprint=library_crate.fingerprint if library_crate is not None else None,
        ),
        otel_context=otel_context,
        trace_context=trace_context,
    )

    pipe_run_params = PipeRunParamsFactory.make_run_params(
        output_multiplicity=output_multiplicity,
        dynamic_output_concept_ref=dynamic_output_concept_ref,
        pipe_run_mode=pipe_run_mode,
        is_mock_usage=is_mock_usage,
        # The host's own limit on a loop's turns for this run, None for the deployment's.
        max_loop_turns=max_loop_turns,
    )

    pipe_job = PipeJobFactory.make_pipe_job(
        pipe=pipe,
        pipe_run_params=pipe_run_params,
        job_metadata=job_metadata,
        working_memory=working_memory,
        output_name=output_name,
        library_crate=library_crate,
    )
    if read_stand_ins is not None:
        pipe_job.carry_read_stand_ins(read_stand_ins=read_stand_ins)
    return pipe_job
