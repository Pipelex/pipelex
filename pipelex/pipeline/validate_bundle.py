import ast
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, AbstractContextManager, nullcontext
from pathlib import Path
from typing import Sequence

from mthds.method_tree.discovery import BUNDLE_SUFFIX, MANIFEST_NAME
from mthds.method_tree.models import MethodTree
from mthds.package.exceptions import ManifestValidationError
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel

# TypedDict from typing_extensions, not typing: pydantic rejects typing.TypedDict as a model
# field on Python < 3.12, and ValidatedPipeEntry is a field of PipelexValidationReport.
from typing_extensions import TypedDict

from pipelex import log
from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.exceptions import PipelexBundleBlueprintValidationErrorData
from pipelex.core.method_trees.file_references import BundleFileOrigin
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.graph.graphspec import GraphSpec
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    resolve_library_dirs,
    set_current_library,
)
from pipelex.libraries.bundle_resources import check_submitted_files
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.libraries.method_trees import LibraryBundleFile, library_bundle_files_of, read_tree_bundle_as_listed, read_tree_file_as_listed
from pipelex.libraries.pipe.exceptions import EntryPipeNotFoundError
from pipelex.libraries.pipe.pipe_suggestions import close_pipe_refs_of_names, declared_pipe_refs
from pipelex.methods.fetch_on_miss import fetching_off_the_load
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipeline.blueprint_selection import collect_entry_pipe_refs, select_primary_blueprint
from pipelex.pipeline.bundle_validator import BundleValidator, DryRunOutput, DryRunStatus
from pipelex.pipeline.exceptions import ManifestPresentationError, MethodEntryError, TreePythonSyntaxError, ValidateBundleError
from pipelex.pipeline.manifest_presentation import manifest_presentation_faults
from pipelex.pipeline.method_entry import loaded_entry_candidates, read_method_manifest, select_entry, select_method_entry, tree_method_label
from pipelex.pipeline.validate_bundle_translation import (
    reporting_host_library_faults,
    translate_to_validate_bundle_error,
    withholding_host_library_files_off_the_loop,
)
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.python_parse_work import PythonParseWork
from pipelex.tools.jinja2.jinja2_parsing import sharing_template_parses

PYTHON_SUFFIX = ".py"


class ValidateBundleResult(BaseModel):
    blueprints: list[PipelexBundleBlueprint]
    pipes: list[PipeAbstract]
    dry_run_result: dict[str, DryRunOutput]
    pending_signatures: list[str]
    """Qualified refs of pipes still declared as ``PipeSignature`` in the assembled library.

    These are the unimplemented headers left after the merge: a forward-declared pipe that no
    concrete definition has satisfied yet. Computed library-wide (not just from the triggering
    file's pipes), so a lenient ``--allow-signatures`` success can report exactly what remains to
    be implemented even when validating one file of a multi-file library at a time.
    """
    main_pipe_ref: str | None = None
    """The pipe a run of what was validated starts at when it names none, None when there is none.

    The primary bundle's ``main_pipe``, or a method tree's entry pipe. The sweep validates what it reaches, unless the
    validation dry-ran a selection of pipes it was given (``dry_run_pipe_codes``), or the bundles declare several
    distinct ``main_pipe``, which are validated as a library, every pipe a root.
    """
    graph_spec: GraphSpec | None = None
    """The main pipe's graph, which its dry run in the sweep traced when the caller asked for it (``traces_graph``)."""
    is_graph_traced: bool = False
    """Whether the sweep traced the main pipe's graph, so ``graph_spec`` is its answer about the graph, even None.

    False when the caller did not ask, or when the sweep had no main pipe to start from, such as one excluded as a
    signature or one the validation's selection left out.
    """


class ValidatedPipeEntry(TypedDict):
    """One entry in the ``validated_pipes`` JSON envelope returned by the validate surfaces.

    The ``pipe_ref`` key carries the namespaced ``pipe_ref`` (``domain.code``) — never the bare code.
    ``status`` is a ``DryRunStatus`` (a ``StrEnum``), so it serializes to its plain string value.
    """

    pipe_ref: str
    status: DryRunStatus


def build_validated_pipes(dry_run_result: dict[str, DryRunOutput]) -> list[ValidatedPipeEntry]:
    """Project a dry-run result map into the ``validated_pipes`` JSON list (agent CLI).

    Each entry is built from the real per-pipe outcome, so allowed-to-fail FAILUREs and cross-package
    SKIPPEDs are reported truthfully rather than flattened to SUCCESS. The entry id is the namespaced
    ``pipe_ref`` (``domain.code``) on every surface — one unambiguous identity that cannot collide
    across domains, so the same pipe is never reported under two identifiers by different commands.
    """
    return [ValidatedPipeEntry(pipe_ref=output.pipe_ref, status=output.status) for output in dry_run_result.values()]


def build_pending_signatures(pipes_by_ref: dict[str, PipeAbstract]) -> list[str]:
    """Qualified refs of pipes still declared as ``PipeSignature`` (unsatisfied forward declarations).

    Once a concrete pipe reconciles with a signature, the concrete replaces it in the merged
    library (Part A), so the unsatisfied set is exactly the pipes still typed ``PipeSignature`` —
    no ``{signatures} - {concretes}`` arithmetic needed. Pass the assembled library's pipe map
    (``pipe_library.get_pipes_dict()``, not a single file's pipes) to get the library-wide set.

    Cross-package dependency pipes (keyed ``alias->...`` by the loader) are excluded: another
    package's unimplemented headers are not the caller's to satisfy, so they must not appear in the
    "what remains to implement" nudge.
    """
    return sorted(pipe.pipe_ref for ref_key, pipe in pipes_by_ref.items() if pipe.is_signature and not QualifiedRef.has_cross_package_prefix(ref_key))


def _pipes_to_dry_run(loaded_pipes: list[PipeAbstract], *, dry_run_pipe_codes: list[str] | None) -> list[PipeAbstract]:
    """Select which loaded pipes to dry-run.

    Returns every loaded pipe when ``dry_run_pipe_codes`` is ``None`` (whole-bundle validation).
    Otherwise returns only the pipes whose bare ``code`` or qualified ``pipe_ref`` is requested —
    used by the ``--pipe`` path to validate a single implemented slice of a partially stubbed
    bundle without dry-running unrelated pipes. Filtering here, before ``BundleValidator.validate_pipes``,
    narrows the dry-run sweep to just the selected pipe (signatures are never an error either way — D-B).

    Raises:
        EntryPipeNotFoundError: when ``dry_run_pipe_codes`` names a pipe absent from the loaded
            bundle — so a typo'd ``--pipe`` argument fails loudly instead of passing vacuously. The
            selector is caller-supplied entry-shaped input, not a ref written inside a bundle, so it
            carries the INPUT domain (→ 422) rather than the undomained base class (→ 500). Every
            ``except PipeNotFoundError`` downstream still matches: it is a subclass.
    """
    if dry_run_pipe_codes is None:
        return loaded_pipes
    wanted = set(dry_run_pipe_codes)
    selected = [pipe for pipe in loaded_pipes if pipe.code in wanted or pipe.pipe_ref in wanted]
    matched = {pipe.code for pipe in selected} | {pipe.pipe_ref for pipe in selected}
    missing = wanted - matched
    if missing:
        missing_str = ", ".join(f"'{code}'" for code in sorted(missing))
        msg = f"Pipe(s) {missing_str} not found in the bundle. Check for typos and make sure they are declared in the bundle."
        # The bundle-scoped wording stays the raise site's own, more precise here than the class's library-lookup message.
        loaded_refs = [pipe.pipe_ref for pipe in loaded_pipes]
        suggestions = close_pipe_refs_of_names(names=sorted(missing), pipe_refs=loaded_refs)
        raise EntryPipeNotFoundError(msg).with_params(pipe=", ".join(sorted(missing)), suggestions=suggestions)
    return selected


async def _select_pipes_to_dry_run(*, loaded_pipes: list[PipeAbstract], dry_run_pipe_codes: list[str] | None) -> list[PipeAbstract]:
    """`_pipes_to_dry_run` for the pipes a caller names, made off the event loop: a name that misses is compared with every pipe loaded."""
    if dry_run_pipe_codes is None:
        return loaded_pipes
    return await run_method_derivation(_pipes_to_dry_run, loaded_pipes, dry_run_pipe_codes=dry_run_pipe_codes)


async def validate_bundle(
    mthds_file_path: Path | None = None,
    *,
    mthds_contents: list[str] | None = None,
    mthds_sources: Sequence[str | None] | None = None,
    library_dirs: Sequence[Path] | None = None,
    allow_signatures: bool = False,
    dry_run_pipe_codes: list[str] | None = None,
    caller_identity: CallerIdentity | None = None,
    library_dirs_are_callers: bool = False,
    collect_dry_run_warnings: bool = False,
    submitted_files: Mapping[str, bytes] | None = None,
    method_dir: Path | None = None,
    methods_dirs: Sequence[Path] | None = None,
    tree_listing: MethodTreeListing | None = None,
    traces_graph: bool = False,
    read_scope: str | None = None,
) -> ValidateBundleResult:
    """Load one bundle, or one method's tree, into a fresh library and dry-run its pipes.

    The dry runs validate what the main pipe reaches (``BundleValidator.sweep_pipes``): the primary bundle's
    ``main_pipe``, or the method tree's entry pipe, which the result names as its ``main_pipe_ref``, and, for a method
    tree, every pipe its ``METHODS.toml`` exports, each one the main pipe does not reach dry-run as its own root. A pipe
    none of them runs is not dry-run, and is reported unused. With no main pipe, or with ``dry_run_pipe_codes``, every selected pipe is
    dry-run. With ``traces_graph``, the main pipe's dry run traces its graph, which the result carries as its
    ``graph_spec`` (see ``ValidateBundleResult.is_graph_traced``).

    Exactly one of ``mthds_file_path``, ``mthds_contents`` and ``method_dir`` names what is validated.
    ``method_dir`` is the directory of a method's tree, the caller's own, such as the tree a host wrote out for a
    request: every bundle of the tree is loaded as a member of it, and the pipes the tree's entry pipe reaches are dry-run
    (every pipe of it when the tree decides no entry), every refusal is the caller's verdict and
    names the tree's files as the tree does, and ``methods_dirs``, laid out like ``.mthds/methods/``, hold the packages
    the caller ships with it, searched first for an address-based reference. No host's library directory loads beside
    it: only ``library_dirs`` that ``library_dirs_are_callers`` says are the caller's own, as on a command run over the
    caller's own disk, which load with the tree for its bundles to use while only the tree's own pipes are judged.

    ``submitted_files`` are the files submitted with ``mthds_contents`` that their steps read, such as a
    ``PipeDocGen`` step's ``template_file``, keyed by canonical bundle-relative path (see
    ``canonical_submitted_files``). A file none of the submitted steps names is refused with a
    ``BundleResourceNotNamedError``, not a verdict. A bundle file reads the files of its method tree and takes none.

    ``caller_identity`` is who asked for the validation, when the host knows it; the dry-run
    sweep is attributed to that caller (see ``BundleValidator.validate_pipes``). ``None``
    inherits the caller already in scope, and with none the sweep belongs to nobody.

    ``library_dirs_are_callers`` says whose library directories are loaded beside submitted
    ``mthds_contents``, as it does on the run path (``acquire_library``). By default they are a
    host's, so the verdict names none of their files (``withholding_host_library_files``); a
    caller validating content against its own directories passes True and keeps every path. A
    bundle file is validated on the caller's own disk, among the caller's own directories, and
    keeps every path whatever this says.

    ``collect_dry_run_warnings`` is for a caller that puts what the dry runs find without failing in a
    verdict of its own, as the validate surfaces do (see ``BundleValidator.validate_pipes``); any other
    caller, a fix loop or a builder, leaves it ``False`` and the dry runs log what they find.

    ``read_scope`` is the read scope the host gave the validation, ``None`` when it gave none, which the dry runs' jobs
    carry.

    **Every load runs in a worker thread of the method-load pool, never on the event loop** (``run_method_load``), the
    reading and parsing of the bundles it loads included. A load is blocking work that can take long: it lists and
    hashes the method's files, judges a ``requirements.txt`` through the package-offer factory of the deployment's
    PipeFunc sandbox, which may resolve the requirements, and resolves a package the bundles call by its address as a
    run does, among the packages shipped in ``methods_dirs``, then the methods installed on this host, then by a fetch
    on a miss when fetch-on-miss is on. Such a fetch runs off the method-load thread (``fetching_off_the_load``): the load
    stops before it fetches, the packages are fetched in the fetch pool and the validation runs again in a fresh library.
    The library is opened and made current here, in the caller's context, and each
    load reads that binding from the worker thread's copy of it; the dry runs stay on the loop.

    ``tree_listing`` is the listing the caller already listed the method's trees through, such as the folder a command
    resolved before validating it (``pipelex.libraries.method_tree_listing``): every load of the validation takes its
    trees from it, so each tree is listed once. None lists them for this validation.
    """
    provided_params = sum(
        [
            mthds_contents is not None,
            mthds_file_path is not None,
            method_dir is not None,
        ]
    )
    if provided_params == 0:
        # Programmer error: a caller (the HTTP request layer, a builder op) must wire exactly one
        # input. It is not a content verdict the end user can fix → PipelexUnexpectedError (→ 500,
        # runtime.unexpected), matching the mthds_sources-mismatch guard below — never a
        # ValidateBundleError, which would 200/422 a host-wiring bug as if the bundle were invalid.
        msg = "One of mthds_contents, mthds_file_path or method_dir must be provided to validate_bundle"
        raise PipelexUnexpectedError(msg)
    if provided_params > 1:
        msg = "Only one of mthds_contents, mthds_file_path or method_dir can be provided to validate_bundle"
        raise PipelexUnexpectedError(msg)
    if method_dir is not None and library_dirs is not None and not library_dirs_are_callers:
        msg = "A method's tree validates beside no host's library directory: only the caller's own directories load beside method_dir"
        raise PipelexUnexpectedError(msg)
    if methods_dirs is not None and method_dir is None:
        msg = "methods_dirs accompany method_dir, the method whose packages they hold"
        raise PipelexUnexpectedError(msg)
    if mthds_contents is not None and not mthds_contents:
        # An EMPTY list is not None, so it passes the provided-params check above — without this
        # guard it would yield a blueprint-less result that downstream consumers (the canonical
        # report's primary-blueprint selection) cannot represent.
        msg = "mthds_contents must not be empty: provide at least one MTHDS content to validate"
        raise ValidateBundleError(message=msg).with_error_code(CoreCode.REQUEST_INVALID)
    if mthds_sources is not None and (mthds_contents is None or len(mthds_sources) != len(mthds_contents)):
        # ``mthds_sources`` is a per-content source list (the host — e.g. an HTTP API —
        # threads each bundle's source onto the in-memory load path so its diagnostics carry a
        # real ``source``). It is never supplied by the end caller, so a missing-alongside /
        # length-mismatch is a host wiring bug, not bad user input: raise an internal error
        # (→ 500, runtime.unexpected) rather than ``ValidateBundleError`` (→ 422). Contrast the
        # empty-``mthds_contents`` guard above, which can legitimately reflect an end user
        # submitting no bundles and so stays the caller's input error.
        msg = "mthds_sources, when provided, must be a per-item source list matching mthds_contents in length"
        raise PipelexUnexpectedError(msg)

    if submitted_files and mthds_contents is None:
        msg = "submitted_files accompany mthds_contents: a bundle file reads the files of its method tree"
        raise PipelexUnexpectedError(msg)

    listing = tree_listing if tree_listing is not None else MethodTreeListing()
    # A package the bundles call by address that this host must fetch is fetched off the method-load thread: the
    # validation stops before fetching, its library is torn down, the packages are fetched, and it runs again.
    with scoped_caller_identity(caller_identity=caller_identity):
        return await fetching_off_the_load(
            load=lambda: _validate_in_a_fresh_library(
                mthds_file_path=mthds_file_path,
                mthds_contents=mthds_contents,
                mthds_sources=mthds_sources,
                library_dirs=library_dirs,
                allow_signatures=allow_signatures,
                dry_run_pipe_codes=dry_run_pipe_codes,
                caller_identity=caller_identity,
                library_dirs_are_callers=library_dirs_are_callers,
                collect_dry_run_warnings=collect_dry_run_warnings,
                submitted_files=submitted_files,
                method_dir=method_dir,
                methods_dirs=methods_dirs,
                listing=listing,
                traces_graph=traces_graph,
                read_scope=read_scope,
            )
        )


async def _validate_in_a_fresh_library(
    *,
    mthds_file_path: Path | None,
    mthds_contents: list[str] | None,
    mthds_sources: Sequence[str | None] | None,
    library_dirs: Sequence[Path] | None,
    allow_signatures: bool,
    dry_run_pipe_codes: list[str] | None,
    caller_identity: CallerIdentity | None,
    library_dirs_are_callers: bool,
    collect_dry_run_warnings: bool,
    submitted_files: Mapping[str, bytes] | None,
    method_dir: Path | None,
    methods_dirs: Sequence[Path] | None,
    listing: MethodTreeListing,
    traces_graph: bool,
    read_scope: str | None,
) -> ValidateBundleResult:
    """One attempt of :func:`validate_bundle`, its arguments checked: open a fresh library, load into it and dry-run.

    The library is torn down when the attempt fails, as when a load stops to have its packages fetched off its thread.
    """
    library_manager = get_library_manager()
    library_id, library = library_manager.open_library()
    success = False
    prev_library_id = get_current_library_id_or_none()
    try:
        set_current_library(library_id=library_id)

        if method_dir is not None:
            # Each template is parsed once for the whole validation, its loads and its dry runs alike (a scope the caller
            # opened around it is the one shared).
            with sharing_template_parses():
                result = await _validate_method_dir(
                    method_dir=method_dir,
                    methods_dirs=methods_dirs,
                    library_dirs=library_dirs,
                    library_id=library_id,
                    allow_signatures=allow_signatures,
                    dry_run_pipe_codes=dry_run_pipe_codes,
                    caller_identity=caller_identity,
                    collect_dry_run_warnings=collect_dry_run_warnings,
                    tree_listing=listing,
                    traces_graph=traces_graph,
                    read_scope=read_scope,
                )
            success = True
            return result

        # Load libraries from resolved directories before loading the bundle
        effective_dirs, source_label = resolve_library_dirs(library_dirs)

        # Beside submitted content, a host's library directories are withheld from the verdict: their files are paths
        # on the host. The caller's own directories, and every directory of a bundle file, keep their paths.
        host_library_withholding: AbstractAsyncContextManager[None]
        # A host's library directories whose trees cannot be listed, or whose methods refuse to load, are the host's
        # fault, never the caller's verdict.
        host_library_tree_faults: AbstractContextManager[None]
        if mthds_contents is not None and not library_dirs_are_callers:
            host_library_withholding = withholding_host_library_files_off_the_loop(
                library_dirs=effective_dirs,
                caller_sources=[source for source in mthds_sources or [] if source is not None],
                caller_contents=mthds_contents,
            )
            host_library_tree_faults = reporting_host_library_faults()
        else:
            host_library_withholding = nullcontext()
            host_library_tree_faults = nullcontext()
        # Every load below, the reading and parsing of the bundles it loads included, runs in a worker thread, off the
        # event loop (see `validate_bundle`), its refusals translated here, while the library is still open and current.
        # Each template is parsed once for the whole validation, its loads and its dry runs alike (a scope the caller
        # opened around it is the one shared).
        async with host_library_withholding:
            with translate_to_validate_bundle_error(), sharing_template_parses():
                if effective_dirs:
                    log.verbose(f"Loading libraries from {len(effective_dirs)} directory(ies) ({source_label}) for validation")
                    with host_library_tree_faults:
                        await run_method_load(
                            library_manager.load_libraries, library_id=library_id, library_dirs=effective_dirs, tree_listing=listing
                        )
                else:
                    log.verbose(f"No library directories to load ({source_label})")
                if mthds_contents is not None:
                    loaded_blueprints, loaded_pipes = await run_method_load(
                        _load_contents,
                        library_id=library_id,
                        mthds_contents=mthds_contents,
                        mthds_sources=mthds_sources,
                        submitted_files=submitted_files,
                        library_dirs_are_callers=library_dirs_are_callers,
                        tree_listing=listing,
                    )
                    main_pipe_ref = select_primary_blueprint(loaded_blueprints).main_pipe_ref
                    sweep = await BundleValidator().sweep_pipes(
                        await _select_pipes_to_dry_run(loaded_pipes=loaded_pipes, dry_run_pipe_codes=dry_run_pipe_codes),
                        library_id=library_id,
                        allow_signatures=allow_signatures,
                        caller_identity=caller_identity,
                        # Submitted content beside a host's library directories: only its own pipes name their file,
                        # never a pipe of the host's directories, which would put a path on the host into the
                        # caller's verdict. Beside the caller's own directories, every failure names its file.
                        source_pipe_refs=None if library_dirs_are_callers else frozenset(pipe.pipe_ref for pipe in loaded_pipes),
                        collect_dry_run_warnings=collect_dry_run_warnings,
                        main_pipe_ref=_sweep_main_pipe_ref(blueprints=loaded_blueprints) if dry_run_pipe_codes is None else None,
                        traces_main_pipe_graph=traces_graph,
                        read_scope=read_scope,
                    )
                    result = ValidateBundleResult(
                        blueprints=loaded_blueprints,
                        pipes=loaded_pipes,
                        dry_run_result=sweep.results,
                        pending_signatures=build_pending_signatures(library.pipe_library.get_pipes_dict()),
                        main_pipe_ref=main_pipe_ref,
                        graph_spec=sweep.graph_spec,
                        is_graph_traced=sweep.is_graph_traced,
                    )

                else:
                    assert mthds_file_path is not None
                    blueprint, loaded_pipes = await run_method_load(
                        _load_bundle_file, library_id=library_id, mthds_file_path=mthds_file_path, tree_listing=listing
                    )
                    loaded_blueprints = [blueprint]

                    main_pipe_ref = select_primary_blueprint(loaded_blueprints).main_pipe_ref
                    sweep_main_pipe_ref = _sweep_main_pipe_ref(blueprints=loaded_blueprints) if dry_run_pipe_codes is None else None
                    # The file is a member of its method tree: the pipes that tree's manifest exports are entry points of the
                    # file as much as of the folder. A pipe another bundle of the tree may call is one too, since the file's
                    # own validation does not load those bundles to see what they reach.
                    file_exported_pipe_refs = (
                        await run_method_load(
                            _file_exported_pipe_refs,
                            tree_listing=listing,
                            mthds_file_path=mthds_file_path,
                            file_pipe_refs=frozenset(pipe.pipe_ref for pipe in loaded_pipes),
                        )
                        if sweep_main_pipe_ref is not None
                        else frozenset[str]()
                    )
                    if file_exported_pipe_refs is None:
                        # A manifest that cannot be read leaves the exports unknown: every pipe of the file is a root.
                        sweep_main_pipe_ref = None
                    sweep = await BundleValidator().sweep_pipes(
                        await _select_pipes_to_dry_run(loaded_pipes=loaded_pipes, dry_run_pipe_codes=dry_run_pipe_codes),
                        library_id=library_id,
                        allow_signatures=allow_signatures,
                        caller_identity=caller_identity,
                        # A file on the caller's own disk: every failure names its file, a sibling file of the
                        # same method included, since the library directories are the caller's own too.
                        source_pipe_refs=None,
                        collect_dry_run_warnings=collect_dry_run_warnings,
                        main_pipe_ref=sweep_main_pipe_ref,
                        exported_pipe_refs=file_exported_pipe_refs,
                        traces_main_pipe_graph=traces_graph,
                        read_scope=read_scope,
                    )
                    result = ValidateBundleResult(
                        blueprints=loaded_blueprints,
                        pipes=loaded_pipes,
                        dry_run_result=sweep.results,
                        pending_signatures=build_pending_signatures(library.pipe_library.get_pipes_dict()),
                        main_pipe_ref=main_pipe_ref,
                        graph_spec=sweep.graph_spec,
                        is_graph_traced=sweep.is_graph_traced,
                    )
        success = True
        return result
    finally:
        if not success:
            # Restore the caller's outer current-library FIRST so the safety
            # guarantee holds even when ``library_manager.teardown`` raises
            # (e.g. ``LibraryError`` on a double-teardown race) — otherwise the
            # outer scope is left holding the just-torn-down ``library_id``.
            # ``set_current_library`` cannot accept ``None``, so route the
            # "no outer was set" case through ``clear_current_library``.
            if prev_library_id is not None:
                set_current_library(library_id=prev_library_id)
            else:
                clear_current_library()
            library_manager.teardown(library_id=library_id)


def _ensure_tree_python_parses(*, tree: MethodTree) -> None:
    """Refuse a method tree holding a Python file that does not parse, naming each such file by its tree path.

    Validation covers the whole tree, its Python included, by syntax alone: no module is imported, so a file no step
    calls is checked too, and a `PipeFunc`'s own module is then held to the static check of its function.

    Raises:
        ValidateBundleError: One item per Python file that is not UTF-8 text or does not parse, located on its line.
        WorkRefusedError: The work policy refuses the Python the tree holds.
    """
    items: list[PipelexBundleBlueprintValidationErrorData] = []
    parse_work = PythonParseWork()
    for tree_path in tree.tree_paths:
        if not tree_path.endswith(PYTHON_SUFFIX):
            continue
        try:
            source = read_tree_file_as_listed(tree=tree, tree_path=tree_path).decode("utf-8")
        except UnicodeDecodeError:
            items.append(
                _tree_python_item(tree_path=tree_path, finding="not UTF-8 text", message=f"The Python file '{tree_path}' is not UTF-8 text.")
            )
            continue
        parse_work.before_parse(source=source)
        try:
            ast.parse(source, filename=tree_path)
        except SyntaxError as exc:
            items.append(_tree_python_item(tree_path=tree_path, finding=f"{exc.msg} (line {exc.lineno})", line=exc.lineno, column=exc.offset))
        except ValueError as exc:
            # Python 3.11 refuses a source holding a NUL byte with a ValueError where later versions raise a SyntaxError.
            items.append(_tree_python_item(tree_path=tree_path, finding=str(exc)))
        except (RecursionError, MemoryError):
            # Nesting deep enough to exhaust the parser, which Python's own import refuses the same way.
            items.append(_tree_python_item(tree_path=tree_path, finding="it nests too deeply"))
    if items:
        message = " ".join(item.message for item in items)
        # Each item takes the code of the verdict's cause, `method.syntax`, with its own finding.
        first_finding = (items[0].params or {}).get("finding")
        raise ValidateBundleError(message=message, pipelex_bundle_blueprint_validation_errors=items) from TreePythonSyntaxError(message).with_params(
            finding=first_finding
        )


def _tree_python_item(
    *, tree_path: str, finding: str, message: str | None = None, line: int | None = None, column: int | None = None
) -> PipelexBundleBlueprintValidationErrorData:
    """The item of a Python file of a method's tree that does not parse, located on the file and, when known, its line.

    Its ``finding`` is what the parser found, the ``method.syntax`` parameter; its message says so, naming the file.
    """
    return PipelexBundleBlueprintValidationErrorData(
        source=tree_path,
        message=message or f"The Python file '{tree_path}' does not parse: {finding}.",
        line=line,
        column=column,
        params={"finding": finding},
    )


def _is_member_blueprint(*, blueprint: PipelexBundleBlueprint, tree: MethodTree) -> bool:
    """Whether a loaded bundle is a file of the method's own tree, by the tree its loader listed it in.

    The tree it was listed in is the method's when it is rooted at the same directory, which tells the method's bundles
    from those of a package nested in it, of a dependency shipped with it, or of a directory loaded beside it, even when
    one of them holds a bundle at the same tree path, as the trees a host writes out name their bundles.
    """
    tree_bundle = blueprint.tree_bundle
    if tree_bundle is None or tree_bundle.tree_path is None or tree_bundle.tree_path not in tree.members:
        return False
    listed_in = tree_bundle.tree.directory
    if listed_in is None or tree.directory is None:
        return False
    return listed_in.resolve() == tree.directory.resolve()


def dirs_beside_method(*, method_dir: Path, library_dirs: Sequence[Path] | None) -> list[Path]:
    """The caller's library directories that load beside a method's folder, the folder itself left out.

    The directories are compared resolved, so `.`, a trailing slash or a symlink naming the folder never loads it twice.
    Each is kept as the caller gave it, so the files it holds are spelled as the caller spelled the directory.
    """
    resolved_method_dir = method_dir.resolve()
    return [library_dir for library_dir in library_dirs or [] if library_dir.resolve() != resolved_method_dir]


def _load_contents(
    *,
    library_id: str,
    mthds_contents: list[str],
    mthds_sources: Sequence[str | None] | None,
    submitted_files: Mapping[str, bytes] | None,
    library_dirs_are_callers: bool,
    tree_listing: MethodTreeListing,
) -> tuple[list[PipelexBundleBlueprint], list[PipeAbstract]]:
    """Parse submitted contents and load them, with the files submitted beside them, into the library.

    Blocking work, run in the method-load pool by ``validate_bundle``.

    Returns:
        The blueprint of each content, and the pipes the load built.
    """
    library_manager = get_library_manager()
    content_sources: list[str | None] = list(mthds_sources) if mthds_sources is not None else [None] * len(mthds_contents)
    # Contents belong to no method tree: their steps read only the files submitted with them.
    blueprints = [
        MthdsParser.make_pipelex_bundle_blueprint(mthds_content=content, mthds_source=source, file_origin=BundleFileOrigin.SUBMITTED_FILES)
        for content, source in zip(mthds_contents, content_sources, strict=True)
    ]
    if submitted_files:
        check_submitted_files(blueprints=blueprints, submitted_files=submitted_files)
        library_manager.add_submitted_files(library_id=library_id, submitted_files=submitted_files)
    if not library_dirs_are_callers:
        # A refusal the caller reads offers the pipes of the bundles it sent, never the host's.
        library_manager.get_library(library_id=library_id).pipe_library.set_caller_pipe_refs(pipe_refs=declared_pipe_refs(blueprints=blueprints))
    loaded_pipes = library_manager.load_from_blueprints(library_id=library_id, blueprints=blueprints, tree_listing=tree_listing)
    return blueprints, loaded_pipes


def _load_bundle_file(
    *, library_id: str, mthds_file_path: Path, tree_listing: MethodTreeListing
) -> tuple[PipelexBundleBlueprint, list[PipeAbstract]]:
    """Read and parse a bundle file, and load it unless its library directories already did.

    Blocking work, run in the method-load pool by ``validate_bundle``.

    Returns:
        The bundle's blueprint, and its pipes, whichever load built them.
    """
    library_manager = get_library_manager()
    library = library_manager.get_library(library_id=library_id)
    with tree_listing.loading():
        # A bundle file this machine will not let the command read is the file's refusal (`OSError`), given before its
        # tree is listed, whose listing would refuse the tree instead.
        with mthds_file_path.open("rb"):
            pass
        # The bundle is parsed from the bytes its tree's listing hashed, the tree the load reads it in.
        tree_bundle = tree_listing.lone_file_bundle(bundle_file=mthds_file_path)
        bundle_data = read_tree_bundle_as_listed(tree_bundle=tree_bundle)
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(bundle_path=mthds_file_path, bundle_data=bundle_data)
        blueprint.place_in_tree(tree_bundle=tree_bundle)
        if mthds_file_path.resolve() not in library.loaded_mthds_paths:
            # File not yet loaded - load it from the blueprint
            return blueprint, library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint], tree_listing=tree_listing)
    # File already loaded - get existing pipes from library by their refs. A bundle's `[pipe.<code>]` keys are bare and
    # belong to the bundle's own domain, so they are qualified here rather than searched for: the library is keyed by
    # qualified ref.
    pipe_codes = list(blueprint.pipe.keys()) if blueprint.pipe else []
    return blueprint, [library.pipe_library.get_required_pipe(pipe_code=f"{blueprint.domain}.{code}") for code in pipe_codes]


def _load_method_dir(
    *,
    method_dir: Path,
    methods_dirs: Sequence[Path] | None,
    library_dirs: Sequence[Path] | None,
    library_id: str,
    tree_listing: MethodTreeListing,
) -> tuple[MethodTree, list[PipeAbstract]]:
    """List the method's tree, check its Python parses, and load it with the caller's directories beside it.

    Blocking work, run in a worker thread by ``_validate_method_dir``. The tree's packages called by address resolve as
    a run resolves them: the packages shipped in ``methods_dirs`` first, then the methods installed on this host and a
    fetch on a miss, so the verdict is the one the run of the same method meets. The tree is listed through
    ``tree_listing``, which the load takes it from, so it is listed once.

    Returns:
        The method's tree, and the pipes the load built, those of the directories beside it included.
    """
    # One load from the listing to the pipes: a tree listed before it is read again once, as the load takes it.
    with tree_listing.loading():
        tree = tree_listing.method_tree(handed_over=method_dir)
        _ensure_tree_python_parses(tree=tree)
        loaded_pipes = get_library_manager().load_libraries(
            library_id=library_id,
            library_dirs=[method_dir, *dirs_beside_method(method_dir=method_dir, library_dirs=library_dirs)],
            methods_dirs=list(methods_dirs) if methods_dirs is not None else None,
            tree_listing=tree_listing,
        )
    return tree, loaded_pipes


async def _validate_method_dir(
    *,
    method_dir: Path,
    methods_dirs: Sequence[Path] | None,
    library_dirs: Sequence[Path] | None,
    library_id: str,
    allow_signatures: bool,
    dry_run_pipe_codes: list[str] | None,
    caller_identity: CallerIdentity | None,
    collect_dry_run_warnings: bool,
    tree_listing: MethodTreeListing,
    traces_graph: bool,
    read_scope: str | None,
) -> ValidateBundleResult:
    """Load the tree of a caller's method into the open library and dry-run its pipes (see ``validate_bundle``).

    The caller's own `library_dirs` load in the same pass as the tree, so the method's bundles and theirs can name one
    another as a run of the folder loads them, but only the pipes of the tree's own bundles are judged.
    """
    library_manager = get_library_manager()
    library = library_manager.get_library(library_id=library_id)
    with translate_to_validate_bundle_error():
        # Listing the tree, reading its Python and loading it are blocking work, which a fetch on a miss, or the
        # package-offer factory of the deployment's PipeFunc sandbox, can make long: it runs in a worker thread, off the
        # event loop, its refusals translated here, while the library is still open and current.
        tree, loaded_pipes = await run_method_load(
            _load_method_dir,
            method_dir=method_dir,
            methods_dirs=methods_dirs,
            library_dirs=library_dirs,
            library_id=library_id,
            tree_listing=tree_listing,
        )
        blueprints = library_manager.get_accumulated_blueprints(library_id)
        # Only the tree's own bundles are the method. The directories beside it, and the packages nested in it that the
        # load reads as their own trees, hold what its bundles use: their pipes load, so the method's can call them, but
        # are not judged, so loading a directory beside the method never changes which of its pipes the verdict covers.
        blueprints = [blueprint for blueprint in blueprints if _is_member_blueprint(blueprint=blueprint, tree=tree)]
        member_pipe_refs = {f"{blueprint.domain}.{pipe_code}" for blueprint in blueprints for pipe_code in blueprint.pipe or {}}
        loaded_pipes = [pipe for pipe in loaded_pipes if pipe.pipe_ref in member_pipe_refs]
        if not blueprints:
            msg = "The method holds no .mthds bundle, so it has nothing to validate."
            raise ValidateBundleError(message=msg)
        # The manifest's example files, the tree's entry pipe and the pipes its manifest exports are read from its files on this host's disk:
        # blocking work, done in a worker thread.
        await run_method_load(_check_manifest_presentation, tree=tree, member_blueprints=blueprints, member_pipes=loaded_pipes)
        main_pipe_ref = await run_method_load(_method_entry_ref, tree=tree)
        exported_pipe_refs = (
            await run_method_load(_method_exported_pipe_refs, tree=tree) | _bundle_main_pipe_refs(blueprints=blueprints)
            if main_pipe_ref is not None
            else frozenset[str]()
        )
        sweep = await BundleValidator().sweep_pipes(
            await _select_pipes_to_dry_run(loaded_pipes=loaded_pipes, dry_run_pipe_codes=dry_run_pipe_codes),
            library_id=library_id,
            allow_signatures=allow_signatures,
            caller_identity=caller_identity,
            # The caller's own method: every failure names its file, by its path in the tree.
            source_pipe_refs=None,
            collect_dry_run_warnings=collect_dry_run_warnings,
            main_pipe_ref=main_pipe_ref if dry_run_pipe_codes is None else None,
            exported_pipe_refs=exported_pipe_refs,
            traces_main_pipe_graph=traces_graph,
            read_scope=read_scope,
        )
    return ValidateBundleResult(
        blueprints=blueprints,
        pipes=loaded_pipes,
        dry_run_result=sweep.results,
        pending_signatures=build_pending_signatures(library.pipe_library.get_pipes_dict()),
        main_pipe_ref=main_pipe_ref,
        graph_spec=sweep.graph_spec,
        is_graph_traced=sweep.is_graph_traced,
    )


def _sweep_main_pipe_ref(*, blueprints: list[PipelexBundleBlueprint]) -> str | None:
    """The main pipe the sweep validates the bundles from, None when they declare no single one.

    Bundles declaring several distinct ``main_pipe`` are several methods: validating from the first one alone would
    leave the others undry-run as unused, and make the verdict depend on the order the bundles were given in. Like a
    method tree with no decidable entry, they are validated as a library, every pipe a root. The primary bundle's
    ``main_pipe`` stays the graph's target (``ValidateBundleResult.main_pipe_ref``).
    """
    entry_pipe_refs = set(collect_entry_pipe_refs(blueprints))
    if len(entry_pipe_refs) != 1:
        return None
    return next(iter(entry_pipe_refs))


def _method_entry_ref(*, tree: MethodTree) -> str | None:
    """The pipe a run of the method tree starts at when it names none, by the MTHDS protocol's rule, None when it has none.

    A tree with no entry pipe, which a run naming no pipe refuses, is validated as a library: every pipe of it is dry-run.
    A `WorkRefusedError` is that same refusal, the work policy refusing only the close names it would have suggested.
    """
    try:
        return select_method_entry(tree=tree).pipe_ref
    except (MethodEntryError, WorkRefusedError):
        return None


def _method_exported_pipe_refs(*, tree: MethodTree) -> frozenset[str]:
    """The refs of the pipes the `[exports]` of the tree's `METHODS.toml` lists, empty when the tree holds no manifest.

    They are the method's public surface, which other methods run, so the sweep validates them as entry points beside its
    entry pipe. Read only once the tree has an entry pipe, which reading its manifest already succeeded for.
    """
    manifest = read_method_manifest(tree=tree)
    if manifest is None:
        return frozenset()
    return frozenset(f"{domain}.{pipe_code}" for domain, domain_exports in manifest.exports.items() for pipe_code in domain_exports.pipes)


def _bundle_main_pipe_refs(*, blueprints: list[PipelexBundleBlueprint]) -> frozenset[str]:
    """The refs of the `main_pipe` of every bundle of the method, which MTHDS makes public whatever its `[exports]` list.

    A dependent package can call any of them (`library_manager._public_dependency_pipe_refs`), so the sweep validates each
    as an entry point beside the tree's entry pipe and its exports, never as an unused pipe.
    """
    return frozenset(f"{blueprint.domain}.{blueprint.main_pipe}" for blueprint in blueprints if blueprint.main_pipe)


def _file_exported_pipe_refs(*, tree_listing: MethodTreeListing, mthds_file_path: Path, file_pipe_refs: frozenset[str]) -> frozenset[str] | None:
    """The entry points of a bundle file's sweep beside its main pipe, None when its tree's manifest cannot be read.

    They are the pipes the manifest of the file's method tree exports and, when that tree holds another bundle, every
    pipe of the file (``file_pipe_refs``): a sibling bundle may call any of them, and the file's validation does not load
    the siblings to see which, so none is judged unused. The folder's validation, which loads them all, tells.

    Blocking work, run in the method-load pool. The validation of a file never refused it for its tree's manifest, so a
    manifest that does not read leaves the exports unknown rather than failing the file.
    """
    try:
        tree = tree_listing.method_tree(handed_over=mthds_file_path)
        exported_pipe_refs = _method_exported_pipe_refs(tree=tree)
    except MethodEntryError:
        return None
    if _holds_another_bundle(tree=tree, bundle_file=mthds_file_path):
        return exported_pipe_refs | file_pipe_refs
    return exported_pipe_refs


def _holds_another_bundle(*, tree: MethodTree, bundle_file: Path) -> bool:
    """Whether a method tree holds a `.mthds` bundle besides ``bundle_file``."""
    if tree.is_one_file or tree.directory is None:
        return False
    resolved_file = bundle_file.resolve()
    return any(tree_path.endswith(BUNDLE_SUFFIX) and tree.file_location(tree_path).resolve() != resolved_file for tree_path in tree.tree_paths)


def _check_manifest_presentation(*, tree: MethodTree, member_blueprints: list[PipelexBundleBlueprint], member_pipes: list[PipeAbstract]) -> None:
    """Refuse a manifest whose `result_line` or `examples` break a rule only the loaded method can judge.

    They are judged against the pipe a run of the method starts at, which the entry rule names (`select_entry`).

    The first fault is raised, and the translation around the validation makes it the verdict's item.

    Raises:
        ManifestPresentationError: The result line does not parse or reads something other than `output`, an example
            names no file of the tree, or an example file is not a set of inputs for the main pipe.
        MethodEntryError: The tree's manifest breaks one of the format's own `result_line` or `examples` rules.
    """
    try:
        manifest = read_method_manifest(tree=tree)
    except MethodEntryError as exc:
        # The load only warns about a manifest that does not parse, so the validation keeps judging such a method by its
        # bundles; a manifest refused for one of its `result_line` or `examples` rules is refused here, under its reason.
        cause = exc.__cause__
        if isinstance(cause, ManifestValidationError) and cause.reason is not None:
            raise
        return
    if manifest is None or (manifest.result_line is None and not manifest.examples):
        return
    try:
        entry = select_entry(
            candidates=loaded_entry_candidates(blueprints=member_blueprints), manifest=manifest, method_label=tree_method_label(tree=tree)
        )
    except (MethodEntryError, WorkRefusedError):
        # A main pipe that names no single pipe is the entry rule's refusal, never this one's: its examples are then not judged.
        # The work policy refuses only the close names that refusal would have suggested.
        main_pipe = None
    else:
        main_pipe = next((pipe for pipe in member_pipes if pipe.pipe_ref == entry.pipe_ref), None)
    faults = manifest_presentation_faults(manifest=manifest, tree=tree, main_pipe=main_pipe)
    if not faults:
        return
    fault = faults[0]
    msg = f"The {MANIFEST_NAME} of the method is refused: {fault.message}."
    raise ManifestPresentationError(msg).with_error_code(fault.code).with_params(**fault.problem_params())


def _list_directory_bundle_files(*, directory: Path, tree_listing: MethodTreeListing) -> list[LibraryBundleFile]:
    """The bundle files a load of the directory reads, listed through the listing the load takes its trees from.

    Blocking work, run in the method-load pool.

    Raises:
        MethodTreeLoadError: A tree could not be listed.
    """
    # Listed for the load that follows, which parses and loads them from this listing.
    with tree_listing.loading():
        library_trees = tree_listing.library_dir_trees(library_dirs=[directory])
    return library_bundle_files_of(library_trees=library_trees)


def _load_directory(
    *, directory: Path, mthds_files: list[LibraryBundleFile], library_id: str, tree_listing: MethodTreeListing
) -> tuple[list[PipelexBundleBlueprint], list[PipeAbstract]]:
    """Parse a directory's bundles and load the directory: blocking work, run in the method-load pool.

    Each bundle is parsed from the bytes its tree's listing hashed, as the load reads it.

    Returns:
        The blueprint of each bundle of the directory, and the pipes the load built.
    """
    blueprints = [
        MthdsParser.make_pipelex_bundle_blueprint(
            bundle_path=mthds_file.path, bundle_data=read_tree_bundle_as_listed(tree_bundle=mthds_file.tree_bundle)
        )
        for mthds_file in mthds_files
    ]
    loaded_pipes = get_library_manager().load_libraries(library_id=library_id, library_dirs=[Path(directory)], tree_listing=tree_listing)
    return blueprints, loaded_pipes


async def validate_bundles_from_directory(directory: Path, *, allow_signatures: bool = False) -> ValidateBundleResult:
    # A directory whose tree cannot be listed is the invalid verdict, as a bundle of it that does not load is, and it is
    # given before any library opens. The listing, like the parsing and the load below, runs off the event loop, and the
    # load takes the trees from it, so each is listed once.
    tree_listing = MethodTreeListing()
    with translate_to_validate_bundle_error():
        mthds_files = await run_method_load(_list_directory_bundle_files, directory=directory, tree_listing=tree_listing)

    library_manager = get_library_manager()
    library_id, library = library_manager.open_library()
    success = False
    prev_library_id = get_current_library_id_or_none()
    try:
        set_current_library(library_id=library_id)
        with translate_to_validate_bundle_error():
            all_blueprints, loaded_pipes = await run_method_load(
                _load_directory, directory=directory, mthds_files=mthds_files, library_id=library_id, tree_listing=tree_listing
            )
            dry_run_results = await BundleValidator().validate_pipes(pipes=loaded_pipes, library_id=library_id, allow_signatures=allow_signatures)
            result = ValidateBundleResult(
                blueprints=all_blueprints,
                pipes=loaded_pipes,
                dry_run_result=dry_run_results,
                pending_signatures=build_pending_signatures(library.pipe_library.get_pipes_dict()),
            )
        success = True
        return result
    finally:
        if not success:
            # See ``validate_bundle``: restore the outer current-library before
            # ``library_manager.teardown`` so the guarantee survives a teardown raise.
            if prev_library_id is not None:
                set_current_library(library_id=prev_library_id)
            else:
                clear_current_library()
            library_manager.teardown(library_id=library_id)
